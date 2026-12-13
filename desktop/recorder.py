"""GPIO4 单路振动。从 ESP32-S3 读取串口数据，客户端只在本机保存。"""

import csv
import ipaddress
import os
import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from queue import SimpleQueue
from typing import NamedTuple

BLOCK = 1000
DEFAULT_LIMIT = 350
DEFAULT_SWING = 18
PRE, POST = 0.50, 2.50


class Reading(NamedTuple):
    wall: float
    mono: float
    seq: int
    low: int
    mean: int
    peak: int
    zero: int
    clip: int
    swing: int | None = None


def decode_swing(buf):
    if not re.fullmatch(rb"V4,\d{1,10},\d{1,4}", buf.strip()):
        return None
    _, seq, swing = buf.strip().split(b",")
    if int(seq) < 2**32 and int(swing) <= 4095:
        return int(seq), int(swing)
    return None


def decode(buf, wall, mono, extra=None):
    if not re.fullmatch(rb"A4,(?:\d{1,10},){5}\d{1,10}", buf.strip()):
        return None
    seq, low, mean, peak, zero, clip = map(int, buf.strip().split(b",")[1:])
    if not (low <= mean <= peak <= 4095 and zero + clip <= BLOCK and seq < 2**32):
        return None
    # 扩展行可能丢失，或板子仍运行只发送 A4 的早期版本。
    swing = extra[1] if extra and seq == extra[0] and extra[1] <= peak - low else None
    return Reading(wall, mono, seq, low, mean, peak, zero, clip, swing)


def timestamp(t):
    return datetime.fromtimestamp(t).isoformat(sep=" ", timespec="milliseconds")


def board_port():
    from serial.tools import list_ports

    # 不碰蓝牙或其他无关串口。可用环境变量指定其他型号的 USB 转串口。
    wanted = os.environ.get("NOISE_LOCATOR_USB_PORT", "").strip().upper()
    ports = [p for p in list_ports.comports() if p.vid is not None]
    matches = [
        p.device
        for p in ports
        if (p.device.upper() == wanted if wanted else (p.vid, p.pid) == (0x1A86, 0x55D3))
    ]
    if len(matches) > 1:
        raise ValueError("发现多个同型号设备，请指定 NOISE_LOCATOR_USB_PORT")
    return matches[0] if matches else None


def encode_config(ssid, password, host, port):
    name, secret = ssid.encode("utf-8"), password.encode("utf-8")
    if not 1 <= len(name) <= 32 or any(c < 32 or c == 127 for c in name):
        raise ValueError("Wi-Fi 名称应为 1 至 32 个字节")
    if not 8 <= len(secret) <= 63 or any(c < 32 or c == 127 for c in secret):
        raise ValueError("Wi-Fi 密码应为 8 至 63 个字节")
    if host:
        try:
            address = ipaddress.IPv4Address(host)
            if not any(
                address in ipaddress.IPv4Network(net)
                for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            ):
                raise ValueError
        except ValueError:
            raise ValueError("请输入接收端的局域网 IPv4 地址，或留空仅连接 Wi-Fi") from None
    if not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535:
        raise ValueError("端口需要在 1 至 65535 之间")
    return f"!NL4={name.hex()},{secret.hex()},{host},{port}\n".encode("ascii")


def parse_info(raw):
    tag, kind, boot, name, host, port, ip, count, sent, failures, ram = (
        raw.decode("ascii").strip().split(",")
    )
    if tag != "NL4" or kind != "INFO" or not re.fullmatch("[a-f0-9]{8}", boot):
        raise ValueError("设备信息无效")
    return {
        "boot": boot,
        "ssid": bytes.fromhex(name).decode("utf-8", "replace"),
        "host": host,
        "port": int(port) or 8765,
        "ip": ip,
        "count": int(count),
        "sent": int(sent),
        "failed": int(failures),
        "ram": int(ram),
    }


def export_history(base, boot, rows):
    now = datetime.now()
    folder = Path(base) / "板载缓存"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (now.strftime("%Y%m%d-%H%M%S-%f") + "_" + boot + ".csv")
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(["估计本机时间", "开机序号", "均值", "峰值", "满量程点数"])
        out.writerows(rows)
    return path


class Writer:
    def __init__(self, base, notify):
        self.base = Path(base)
        self.notify = notify
        self.history = deque(maxlen=32)
        self.pending = []
        self.last = self.file = self.path = None
        self.limit = DEFAULT_LIMIT
        self.swing_limit = DEFAULT_SWING
        self.gap = False

    def second(self):
        if not self.pending:
            return
        r = self.pending
        day = datetime.fromtimestamp(r[0].wall).strftime("%Y-%m-%d")
        folder = self.base / "每秒汇总"
        folder.mkdir(parents=True, exist_ok=True)
        # 旧日表不追加新列，切换固件也能保留原始文件与列名。
        swings = [v.swing for v in r if v.swing is not None]
        path = folder / (day + ("_含振幅" if swings else "") + ".csv")
        fresh = not path.exists() or path.stat().st_size == 0
        with path.open("a", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            if fresh:
                w.writerow(
                    [
                        "本机接收时间",
                        "末组时间",
                        "组数",
                        "最低值",
                        "分组均值的平均",
                        "峰值",
                        "满量程点数",
                        "触发阈值",
                        "此前有中断",
                        *(["最大振幅", "振幅阈值", "振幅组数"] if swings else []),
                    ]
                )
            w.writerow(
                [
                    timestamp(r[0].wall),
                    timestamp(r[-1].wall),
                    len(r),
                    min(v.low for v in r),
                    round(sum(v.mean for v in r) / len(r), 2),
                    max(v.peak for v in r),
                    sum(v.clip for v in r),
                    self.limit,
                    int(self.gap),
                    *([max(swings), self.swing_limit, len(swings)] if swings else []),
                ]
            )
        self.notify(("saved", r[-1].wall))
        self.pending = []
        self.gap = False

    def _detail_row(self, r):
        self.csv.writerow(
            [
                timestamp(r.wall),
                round((r.mono - self.trigger.mono) * 1000),
                r.seq,
                r.low,
                r.mean,
                r.peak,
                r.zero,
                r.clip,
                self.limit,
                r.swing,
                self.swing_limit,
            ]
        )

    def begin(self, r, label):
        self.trigger = r
        when = datetime.fromtimestamp(r.wall)
        folder = self.base / "事件" / when.strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (when.strftime("%H-%M-%S-%f")[:12] + "_" + label + ".csv")
        self.file = path.open("x", encoding="utf-8-sig", newline="")
        self.path = path
        self.csv = csv.writer(self.file)
        self.csv.writerow(
            [
                "本机接收时间",
                "相对首次触发毫秒",
                "组序号",
                "最低值",
                "均值",
                "峰值",
                "零值点数",
                "满量程点数",
                "触发阈值",
                "振幅",
                "振幅阈值",
            ]
        )
        for item in self.history:
            if r.mono - item.mono <= PRE:
                self._detail_row(item)
        self.notify(("trigger", label, r.wall))

    def finish(self, reason="完整"):
        if self.file is None:
            return
        self.file.close()
        self.file = None
        if reason != "完整":
            target = self.path.with_stem(self.path.stem + "_" + reason)
            self.path.rename(target)
            self.path = target
        self.notify(("event", self.path))
        self.path = None

    def add(self, r, limit, manual=False, swing_limit=DEFAULT_SWING):
        if self.last is not None:
            lost = (r.seq - self.last.seq - 1) % (1 << 32)
            dt = r.mono - self.last.mono
            if lost or dt > 0.6 or abs(r.wall - self.last.wall - dt) > 1:
                self.finish("中断")
                self.second()
                self.gap = True
                self.history.clear()
                self.notify(("gap", r.wall))
        if self.pending and (
            int(r.wall) != int(self.pending[0].wall)
            or limit != self.limit
            or swing_limit != self.swing_limit
        ):
            self.second()
        self.limit = limit
        self.swing_limit = swing_limit
        self.pending.append(r)
        self.last = r
        if self.file is not None and r.mono - self.trigger.mono >= 60:
            self.finish("分段")
            self.history.clear()
        strong = r.peak >= limit
        weak = r.swing is not None and 0 < swing_limit <= r.swing
        if manual or strong or weak:
            if self.file is None:
                self.begin(r, "手动" if manual else "超阈值" if strong else "振幅触发")
            self.expiry = r.mono + POST
        if self.file is not None:
            self._detail_row(r)
            self.file.flush()
            if r.mono >= self.expiry:
                self.finish()
        self.history.append(r)
        self.notify(("point", r))

    def close(self):
        try:
            self.finish("中断")
        finally:
            self.second()


def read_event(path, *, with_swing=False):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))[1:]
    if not rows:
        raise ValueError("没有数据")
    pos = next(i for i, row in enumerate(rows) if int(row[1]) >= 0)
    points = [(float(row[1]) / 1000, int(row[5]), int(row[4])) for row in rows]
    data = rows[pos][0], points, int(rows[pos][8]), sum(int(row[7]) for row in rows)
    if not with_swing:
        return data
    swings = [(float(r[1]) / 1000, int(r[9]), 0) for r in rows if len(r) >= 11 and r[9]]
    swing_limit = int(rows[pos][10]) if len(rows[pos]) >= 11 else 0
    return (*data, swings, swing_limit)


def recent_files(base, limit=60):
    folder = Path(base) / "事件"
    if not folder.exists():
        return []
    files = []
    for day in sorted(folder.glob("????-??-??"), reverse=True):
        files.extend(sorted(day.glob("*.csv"), reverse=True)[: limit - len(files)])
        if len(files) >= limit:
            break
    return files


class Monitor:
    def __init__(self, base, limit=DEFAULT_LIMIT, swing_limit=DEFAULT_SWING):
        self.base = Path(base)
        self.limit = limit
        self.swing_limit = swing_limit
        self.done = threading.Event()
        self.manual = threading.Event()
        self.queue = SimpleQueue()
        self.requests = SimpleQueue()
        self.worker = None

    def running(self):
        return self.worker and self.worker.is_alive()

    def start(self):
        if self.running():
            return
        self.done.clear()
        self.manual.clear()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def stop(self):
        self.done.set()

    def _read(self, port):
        import serial

        self.queue.put(("status", "连接中", port + "  ·  检查 GPIO4 固件"))
        line = serial.Serial(None, 115200, timeout=0.25, write_timeout=0.5)
        line.dtr = False
        line.rts = False
        line.port = port
        line.open()
        save = Writer(self.base, self.queue.put)
        try:
            with line:
                line.reset_input_buffer()
                line.write(b"!NL4?\n")
                info = extra = None
                last = asked = time.monotonic()
                streaming = False
                rows = None
                while not self.done.is_set():
                    raw = line.readline(180).strip()
                    now = time.monotonic()
                    if raw.startswith(b"NL4,INFO,"):
                        new_info = parse_info(raw)
                        if info and info["boot"] != new_info["boot"]:
                            self.queue.put(("gap", time.time()))
                            streaming = False
                        info = new_info
                        self.queue.put(("info", info))
                    elif raw.startswith(b"NL4,BEGIN,") and info:
                        _, _, boot, amount = raw.decode("ascii").split(",")
                        if boot != info["boot"] or not 0 <= int(amount) <= 3600:
                            raise ValueError("缓存标识错误")
                        count = int(amount)
                        rows = []
                    elif raw.startswith(b"H4,") and rows is not None:
                        seq, age, mean, peak, full = map(int, raw.split(b",")[1:])
                        if (rows and seq != rows[-1][1] + 1) or len(rows) >= count:
                            raise ValueError("缓存记录不连续，请重新导出")
                        rows.append((timestamp(time.time() - age / 1000), seq, mean, peak, full))
                    elif raw == b"NL4,END" and rows is not None:
                        if len(rows) != count:
                            raise ValueError("导出不完整，请重新导出")
                        self.queue.put(
                            ("exported", export_history(self.base, boot, rows), len(rows))
                        )
                        rows = None
                    elif raw == b"NL4,SAVED":
                        self.queue.put(("notice", "设置已写入，板子正在重启"))
                        self.queue.put(("status", "重启中", "重新读取设备配置"))
                        streaming = False
                        info = None
                        asked = now
                        rows = None
                    elif raw.startswith(b"NL4,ERROR,"):
                        rows = None
                        self.queue.put(
                            (
                                "notice",
                                "设备返回错误  " + raw.split(b",")[-1].decode("ascii", "replace"),
                            )
                        )
                    if raw.startswith(b"V4,"):
                        extra = decode_swing(raw)
                    r = decode(raw, time.time(), now, extra)
                    if raw.startswith(b"A4,"):
                        extra = None
                    if r and info:
                        if not streaming:
                            self.queue.put(("status", "正在记录", port + "  ·  GPIO4"))
                            streaming = True
                        last = now
                        manual = self.manual.is_set()
                        if manual:
                            self.manual.clear()
                        try:
                            save.add(r, self.limit, manual, self.swing_limit)
                        except OSError as exc:
                            raise ValueError("保存失败，请检查可用空间和目录写入权限") from exc
                    if now - last > 5:
                        raise TimeoutError("没有收到单路固件数据")
                    if info and streaming and not self.requests.empty():
                        line.write(self.requests.get())
                    if now - asked > (4 if info else 1):
                        line.write(b"!NL4?\n")
                        asked = now
        finally:
            self.manual.clear()
            while not self.requests.empty():
                self.requests.get()
            try:
                save.close()
            except OSError as exc:
                raise ValueError("保存失败，请检查磁盘和目录权限") from exc

    def _run(self):
        try:
            failures = 0
            while not self.done.is_set():
                port = board_port()
                if not port:
                    self.queue.put(("status", "等待连接", "用数据线连接开发板的 UART 口"))
                    failures = 0
                    self.done.wait(1.5)
                    continue
                try:
                    self._read(port)
                except ValueError:
                    raise
                except OSError as exc:
                    if self.done.is_set():
                        break
                    failures += 1
                    self.queue.put(("status", "连接中断", f"{port}  ·  检查数据线、固件或串口占用"))
                    self.queue.put(("error", type(exc).__name__))
                    self.done.wait(min(8, 1 + failures))
        except Exception as exc:  # noqa: BLE001  线程退出前将异常交给主窗口显示
            self.queue.put(("fatal", str(exc)))
        finally:
            self.queue.put(("ended",))
