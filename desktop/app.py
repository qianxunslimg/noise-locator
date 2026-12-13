"""Noise Locator · Windows 单路振动记录器"""

import csv
import os
import sys
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from pathlib import Path
from queue import Empty
from tkinter import messagebox, ttk

from recorder import (
    DEFAULT_LIMIT,
    DEFAULT_SWING,
    Monitor,
    read_event,
    recent_files,
)
from view import AMBER, BG, DIM, FONT, INK, LINE, PAPER, TEAL, Plot, button, label


def local_folder():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "振动记录"
    return Path(__file__).resolve().parents[1] / ".local-data" / "振动记录"


def strip(parent, bg=PAPER, **kw):
    f = tk.Frame(parent, bg=bg)
    f.pack(fill="x", **kw)
    return f


class App:
    def __init__(self, root, base):
        self.root, self.base = root, Path(base)
        self.base.mkdir(parents=True, exist_ok=True)
        self.setting = self.base / "阈值.txt"
        try:
            lim = int(self.setting.read_text("ascii"))
            if not 1 <= lim <= 4095:
                raise ValueError
        except (OSError, ValueError):
            lim = DEFAULT_LIMIT
        self.swing_setting = self.base / "振幅阈值.txt"
        try:
            amplitude = int(self.swing_setting.read_text("ascii"))
            if not 0 <= amplitude <= 4095:
                raise ValueError
        except (OSError, ValueError):
            amplitude = DEFAULT_SWING
        self.monitor = Monitor(base, lim, amplitude)
        self.show_swing = True
        self.closing = False
        self.online = False
        self.info = None
        self.replay = None
        self.dialog = None
        self.points = deque(maxlen=1600)
        self.event_paths = {}
        self.top = 0
        self.in_event = False
        self.fault = None
        self.dumping = False
        self.lost = 0
        self.last_draw = 0
        self.changed = True
        root.title("Noise Locator   ·   单路振动记录")
        root.configure(bg=BG)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        width = int(1030 * self.scale)
        height = int(735 * self.scale)
        root.geometry(
            f"{min(width, root.winfo_screenwidth() - 36)}x{min(height, root.winfo_screenheight() - 90)}"
        )
        root.minsize(int(865 * self.scale), int(595 * self.scale))
        root.protocol("WM_DELETE_WINDOW", self.close)
        head = strip(root, INK)
        brand = label(head, "  ∿   Noise Locator", 16, PAPER, True)
        brand.pack(side="left", padx=(12, 14), pady=18)
        label(head, "单路振动记录", 11, "#bcd1de").pack(side="left")
        self.toggle = button(head, "停止记录", self.switch, True)
        self.toggle.pack(side="right", padx=(10, 24))
        button(head, "记录文件夹", lambda: os.startfile(self.base)).pack(side="right", padx=(10, 0))
        self.config_button = button(head, "设备配置", self.config)
        self.config_button.pack(side="right")
        self.panel = tk.Frame(root, bg=BG)
        self.panel.pack(fill="both", expand=True, padx=22, pady=(16, 12))
        row = strip(self.panel, BG)
        self.status = label(row, "●  连接中", 11, TEAL, True)
        self.status.pack(side="left")
        self.conn = label(row, "", 10, DIM)
        self.conn.pack(side="left", padx=14)
        self.last_hit = label(row, "", 10, TEAL, True)
        self.last_hit.pack(side="left", padx=10)
        self.net = label(row, "USB 直连", 10, DIM)
        self.net.pack(side="right")
        footer = strip(self.panel, BG, side="bottom", pady=(10, 0))
        self.hint = label(
            footer, "最小化可继续记录。退出后电脑停止保存，板上保留最近约一小时的摘要。", 9, DIM
        )
        self.hint.pack(side="left")
        self.saved = label(footer, "", 9, DIM)
        self.saved.pack(side="right")
        card = strip(self.panel, pady=(12, 0))

        def metric(title, main=False):
            box = tk.Frame(card, bg=PAPER)
            box.pack(side="left", padx=(16, 15), pady=11)
            label(box, title, 9, DIM).pack(anchor="w")
            val = label(box, "—", 18, TEAL if main else INK, True)
            val.pack(anchor="w")
            return val

        self.vibration = metric("近 1 秒振幅", True)
        self.current = metric("近 1 秒峰值")
        self.maximum = metric("最高峰值")
        group = tk.Frame(card, bg=PAPER)
        group.pack(side="right", padx=18)
        label(group, "振幅 ≥", 10, TEAL).pack(side="left", padx=(0, 6))
        self.swing_level = tk.StringVar(value=str(amplitude))
        amp = tk.Spinbox(
            group,
            from_=0,
            to=4095,
            increment=1,
            textvariable=self.swing_level,
            font=(FONT, 11),
            width=5,
            relief="solid",
            borderwidth=1,
            justify="center",
        )
        amp.pack(side="left", ipady=4)
        amp.bind("<Return>", lambda _: self.apply_limit())
        label(group, "峰值 ≥", 10, INK).pack(side="left", padx=(13, 6))
        self.level = tk.StringVar(value=str(lim))
        sp = tk.Spinbox(
            group,
            from_=1,
            to=4095,
            increment=25,
            textvariable=self.level,
            font=(FONT, 11),
            width=6,
            relief="solid",
            borderwidth=1,
            justify="center",
        )
        sp.pack(side="left", ipady=4)
        sp.bind("<Return>", lambda _: self.apply_limit())
        button(group, "应用", self.apply_limit).pack(side="left", padx=9)
        self.mark = button(group, "手动抓取", self.trigger, True)
        self.mark.pack(side="left")
        history = strip(self.panel, side="bottom", pady=(12, 0))
        row = strip(history, padx=16, pady=(9, 5))
        label(row, "最近事件", 11, INK, True).pack(side="left")
        label(row, "选择一条记录回看曲线", 9, DIM).pack(side="left", padx=12)
        self.export = button(row, "导出板载缓存", self.dump)
        self.export.pack(side="right")
        self.back = button(row, "返回实时", self.live)
        self.back.pack(side="right", padx=10)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            "Treeview",
            background=PAPER,
            fieldbackground=PAPER,
            foreground=INK,
            font=(FONT, 10),
            rowheight=int(26 * self.scale),
            borderwidth=0,
        )
        style.configure(
            "Treeview.Heading", font=(FONT, 9), foreground=DIM, background=BG, relief="flat"
        )
        style.map("Treeview", background=[("selected", "#d9f2ed")], foreground=[("selected", INK)])
        box = strip(history, padx=14, pady=(0, 10))
        cols = ("when", "type", "swing", "peak", "period", "full")
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=4)
        for k, t, w in zip(
            cols,
            ("触发时间", "类型", "振幅", "峰值", "片段长度", "满量程点数"),
            (215, 125, 85, 85, 100, 100),
        ):
            self.tree.heading(k, text=t, anchor="w")
            self.tree.column(k, width=w, minwidth=75, anchor="w")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree["yscrollcommand"] = scroll.set
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="x", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        self.empty = label(
            self.tree, "还没有事件。轻敲传感器旁边的桌面，或点击「手动抓取」。", 10, DIM
        )
        self.empty.place(relx=0.5, rely=0.6, anchor="center")
        chart = tk.Frame(self.panel, bg=PAPER)
        chart.pack(fill="both", expand=True, pady=(12, 0))
        row = strip(chart, padx=16, pady=(10, 0))
        self.caption = label(row, "实时  ·  最近 60 秒", 11, INK, True)
        self.caption.pack(side="left")
        self.mode = button(row, "看峰值", self.change_chart)
        self.mode.config(pady=3, padx=10)
        self.mode.pack(side="left", padx=12)
        self.threshold = label(row, f"┄  阈值 {lim}", 9, AMBER)
        self.threshold.pack(side="right")
        self.legend = label(row, "", 9, LINE)
        self.legend.pack(side="right", padx=14)
        self.plot = Plot(chart)
        self.plot.pack(fill="both", expand=True, padx=8, pady=(4, 7))
        self.plot.bind("<Configure>", lambda _: self.redraw())
        for path in reversed(recent_files(self.base)):
            self.append(path)
        self.state("连接中", "寻找 ESP32-S3")
        self.monitor.start()
        root.after(65, self.tick)

    def state(self, status, detail):
        self.online = status == "正在记录"
        self.status.config(text="●  " + status, fg=TEAL if self.online else AMBER)
        self.conn.config(text=detail)
        for b in (self.mark, self.config_button, self.export):
            b.config(state="normal" if self.online else "disabled")
        if not self.online:
            self.current.config(text="—")
            self.vibration.config(text="—")
            self.net.config(text="USB 直连")
            self.dumping = False
            self.export.config(text="导出板载缓存")

    def switch(self):
        if self.monitor.running():
            self.toggle.config(state="disabled")
            self.monitor.stop()
        else:
            self.live()
            self.fault = None
            self.top = 0
            self.points.clear()
            self.maximum.config(text="—")
            self.toggle.config(text="停止记录")
            self.monitor.start()

    def apply_limit(self):
        try:
            n = int(self.level.get())
            amp = int(self.swing_level.get())
            if not (1 <= n <= 4095 and 0 <= amp <= 4095):
                raise ValueError
            self.setting.write_text(str(n), "ascii")
            self.swing_setting.write_text(str(amp), "ascii")
        except (ValueError, OSError):
            self.level.set(str(self.monitor.limit))
            self.swing_level.set(str(self.monitor.swing_limit))
            messagebox.showerror(
                "无法保存",
                "峰值范围 1 至 4095，振幅范围 0 至 4095。请同时检查目录写入权限。",
                parent=self.root,
            )
            return
        self.monitor.limit = n
        self.monitor.swing_limit = amp
        msg = (
            f"振幅达到 {amp} 或峰值达到 {n} 时保存事件。"
            if amp
            else f"只按峰值 {n} 触发，振幅触发已关闭。"
        )
        self.hint.config(text=msg)
        self.live()

    def trigger(self):
        if self.online:
            self.monitor.manual.set()
            self.hint.config(text="正在抓取。最后一次触发后再保留约 2.5 秒。")

    def dump(self):
        if self.online and not self.dumping:
            self.dumping = True
            self.export.config(state="disabled", text="正在导出…")
            self.monitor.requests.put(b"!NL4H\n")
            self.hint.config(text="正在从板子读取每秒摘要，实时记录会继续。")

    def append(self, path):
        try:
            stamp, pts, _, full, amplitudes, _ = read_event(path, with_swing=True)
        except (OSError, ValueError, IndexError, StopIteration, csv.Error):
            return
        self.empty.place_forget()
        typ = " · ".join(path.stem.split("_")[1:])
        ident = self.tree.insert(
            "",
            0,
            values=(
                stamp,
                typ,
                max((p[1] for p in amplitudes), default="—"),
                max(p[1] for p in pts),
                f"{pts[-1][0] - pts[0][0]:.2f} 秒",
                full,
            ),
        )
        self.event_paths[ident] = path
        items = self.tree.get_children()
        if len(items) > 60:
            self.event_paths.pop(items[-1], None)
            self.tree.delete(items[-1])

    def select(self, event=None):
        ids = self.tree.selection()
        if ids:
            try:
                self.replay = read_event(self.event_paths[ids[0]], with_swing=True)
                self.redraw()
            except (KeyError, OSError, ValueError, IndexError, StopIteration, csv.Error):
                self.hint.config(text="该文件已移动或损坏，请检查记录文件夹。")

    def live(self):
        self.replay = None
        self.tree.selection_remove(*self.tree.selection())
        self.redraw()

    def change_chart(self):
        self.show_swing = not self.show_swing
        self.redraw()

    def redraw(self):
        if self.replay:
            stamp, pts, lim, _, swings, amp_limit = self.replay
            left, end = pts[0][0], pts[-1][0]
            self.back.config(state="normal")
            title = "回看  ·  " + stamp
        else:
            self.back.config(state="disabled")
            lim, amp_limit = self.monitor.limit, self.monitor.swing_limit
            end = self.points[-1].mono if self.points else time.monotonic()
            swings = [
                (r.mono, r.swing, 0)
                for r in self.points
                if r.mono >= end - 15 and r.swing is not None
            ]
            duration = 15 if swings and self.show_swing else 60
            left = end - duration
            pts = [(r.mono, r.peak, r.mean) for r in self.points if r.mono >= left]
            title = ("实时" if self.online else "记录") + f"  ·  最近 {duration} 秒"
        use_swing = self.show_swing and bool(swings)
        self.mode.config(
            text="看峰值" if use_swing else "看振幅", state="normal" if swings else "disabled"
        )
        self.caption.config(text=title)
        if use_swing:
            pts, lim = swings, amp_limit
        self.threshold.config(text=f"┄  阈值 {lim}" if lim else "振幅触发已关闭")
        self.legend.config(
            text=("━  振幅" if self.replay else "━  振幅   ↑ 超出显示范围")
            if use_swing
            else "━  峰值    蓝线  均值"
        )
        self.plot.render(pts, left, end, lim, live=not self.replay, swing=use_swing)

    def config(self):
        if self.dialog is not None and self.dialog.winfo_exists():
            self.dialog.lift()
            return
        from settings import DeviceDialog

        self.dialog = DeviceDialog(self)

    def tick(self):
        try:
            while True:
                msg = self.monitor.queue.get_nowait()
                key = msg[0]
                if key == "point":
                    r = msg[1]
                    self.points.append(r)
                    self.top = max(self.top, r.peak)
                    self.changed = True
                elif key == "status":
                    self.state(msg[1], msg[2])
                    self.changed = True
                elif key == "info":
                    self.info = msg[1]
                    if self.dialog is not None and self.dialog.winfo_exists():
                        self.dialog.refresh()
                elif key == "saved":
                    self.saved.config(
                        text="已保存  " + datetime.fromtimestamp(msg[1]).strftime("%H:%M:%S")
                    )
                elif key == "gap":
                    self.lost += 1
                    self.points.clear()
                    self.hint.config(text=f"收到 {self.lost} 次不连续数据，已分开记录。")
                elif key == "trigger":
                    self.in_event = True
                    self.hit = datetime.fromtimestamp(msg[2]).strftime("%H:%M:%S") + "  " + msg[1]
                    self.last_hit.config(text="●  触发中  " + self.hit, fg=AMBER)
                    self.hint.config(text="正在记录事件。连续触发会并入同一片段。")
                elif key == "event":
                    self.in_event = False
                    self.last_hit.config(text="上次触发  " + self.hit, fg=TEAL)
                    self.append(msg[1])
                    self.hint.config(text="已保存事件  " + msg[1].name)
                elif key in ("exported", "notice"):
                    self.dumping = False
                    self.export.config(
                        text="导出板载缓存", state="normal" if self.online else "disabled"
                    )
                    self.hint.config(
                        text=msg[1]
                        if key == "notice"
                        else f"已导出 {msg[2]} 条摘要到「振动记录 / 板载缓存」。"
                    )
                    if self.dialog is not None and self.dialog.winfo_exists() and key == "notice":
                        self.dialog.notice(msg[1])
                elif key == "fatal":
                    self.fault = msg[1]
                elif key == "ended":
                    self.toggle.config(text="开始记录", state="normal")
                    self.state("已停止", self.fault or "电脑端已停止保存，板子通电时仍在采样")
                    self.redraw()
        except Empty:
            pass
        if self.online and self.info:
            ip = self.info["ip"]
            net = (
                "Wi-Fi 已关闭"
                if not self.info["ssid"]
                else ("Wi-Fi  " + ip if ip else "Wi-Fi 连接中")
            )
            self.net.config(text=net)
        if self.changed and time.monotonic() - self.last_draw > 0.22:
            self.last_draw = time.monotonic()
            if self.points and self.online:
                part = [p for p in self.points if self.points[-1].mono - p.mono <= 1]
                peak = max(p.peak for p in part)
                self.current.config(
                    text=str(peak), fg=AMBER if peak >= self.monitor.limit else TEAL
                )
                self.maximum.config(text=str(self.top))
                value = max((p.swing for p in part if p.swing is not None), default=None)
                active = value is not None and 0 < self.monitor.swing_limit <= value
                self.vibration.config(
                    text="—" if value is None else str(value), fg=AMBER if active else TEAL
                )
            if not self.replay and self.root.state() != "iconic":
                self.redraw()
            self.changed = False
        if self.closing and not self.monitor.running():
            self.root.destroy()
        else:
            self.root.after(75, self.tick)

    def close(self):
        self.closing = True
        self.monitor.stop()


if __name__ == "__main__":
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()
        mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\NoiseLocatorUSB4")
        if ctypes.windll.kernel32.GetLastError() == 183:
            hwnd = ctypes.windll.user32.FindWindowW(None, "Noise Locator   ·   单路振动记录")
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 9)
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            sys.exit(0)
    root = tk.Tk()
    try:
        App(root, local_folder())
        root.mainloop()
    except OSError as exc:
        messagebox.showerror("无法启动", f"请把程序放到可写入的文件夹。\n{exc}")
