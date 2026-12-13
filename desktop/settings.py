"""设备网络设置。仅在用户点击时通过串口下发，不在电脑保存 Wi-Fi 口令。"""

import tkinter as tk
from tkinter import messagebox

from recorder import encode_config
from view import AMBER, DIM, FONT, PAPER, TEAL, button, label


class DeviceDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("设备配置  ·  USB")
        self.configure(bg=PAPER)
        self.transient(app.root)
        self.resizable(False, False)
        self.grab_set()
        wrap = tk.Frame(self, bg=PAPER)
        wrap.pack(padx=24, pady=22, fill="both", expand=True)
        label(wrap, "设备配置", 15, bold=True).pack(anchor="w")
        self.info = label(wrap, "", 10, TEAL, justify="left")
        self.info.pack(anchor="w", pady=(8, 4))
        self.details = label(wrap, "", 9, DIM)
        self.details.pack(anchor="w", pady=(0, 15))
        self.entries = []
        info = app.info
        for i, (field, value) in enumerate(
            [
                ("Wi-Fi 名称", info["ssid"]),
                ("Wi-Fi 密码", ""),
                ("接收端 IP（可选）", info["host"]),
                ("接收端端口", str(info["port"])),
            ]
        ):
            row = tk.Frame(wrap, bg=PAPER)
            row.pack(fill="x", pady=5)
            label(row, field).pack(side="left")
            box = tk.Entry(
                row, width=30, font=(FONT, 10), relief="solid", bd=1, show="*" if i == 1 else ""
            )
            box.insert(0, value)
            box.pack(side="right", ipady=5)
            self.entries.append(box)
        label(
            wrap,
            "使用 2.4 GHz Wi-Fi。接收端留空时只联网，不上传。\n填写 IP 后，板子会通过 HTTP 向局域网服务发送每秒摘要。\n保存会重启板子、清空内存缓存。密码仅存于板上，不回显。",
            9,
            DIM,
            justify="left",
        ).pack(anchor="w", pady=(9, 8))
        self.msg = label(wrap, "只用 USB 时无需设置网络。", 9, TEAL, wraplength=480, justify="left")
        self.msg.pack(anchor="w", pady=(0, 13))
        row = tk.Frame(wrap, bg=PAPER)
        row.pack(fill="x")
        self.clear = button(row, "清除网络", lambda: self.submit(True))
        self.clear.pack(side="left")
        self.save = button(row, "保存到板子", lambda: self.submit(False), True)
        self.save.pack(side="right")
        button(row, "关闭", self.destroy).pack(side="right", padx=9)
        self.busy = False
        self.refresh()
        self.update_idletasks()
        x = max(0, app.root.winfo_rootx() + (app.root.winfo_width() - self.winfo_width()) // 2)
        y = max(0, app.root.winfo_rooty() + (app.root.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{x}+{y}")

    def refresh(self):
        d = self.app.info
        net = (
            "网络关闭"
            if not d["ssid"]
            else ("已连接  " + d["ip"] if d["ip"] else "正在连接，请检查密码与信号")
        )
        self.info.config(text="ESP32-S3   /   GPIO4    ·    " + net)
        detail = f"板上缓存 {min(3600, d['count'])} 秒"
        if d["host"]:
            detail += f"    /    已上传至序号 {d['sent']}    /    失败 {d['failed']} 次"
        self.details.config(text=detail)
        if self.busy and self.boot != d["boot"]:
            self.busy = False
            self.save.config(state="normal")
            self.clear.config(state="normal")
            self.msg.config(text="配置已写入并在重启后读回。请查看上方联网状态。", fg=TEAL)
            for i, v in [(0, d["ssid"]), (2, d["host"]), (3, str(d["port"]))]:
                self.entries[i].delete(0, "end")
                self.entries[i].insert(0, v)

    def notice(self, msg):
        self.msg.config(text=msg, fg=AMBER)
        if "错误" in msg:
            self.busy = False
            self.save.config(state="normal")
            self.clear.config(state="normal")

    def submit(self, clear):
        if not self.app.online or self.busy or self.app.dumping:
            self.msg.config(text="请等设备连接、缓存导出结束后再保存。", fg=AMBER)
            return
        try:
            cmd = b"!NL4-\n" if clear else encode_config(*(e.get() for e in self.entries))
        except ValueError as exc:
            self.msg.config(text=str(exc), fg=AMBER)
            return
        title = "清除 Wi-Fi 并重启" if clear else "保存网络配置并重启"
        if not messagebox.askokcancel(
            title,
            "板子将重新启动。未导出的板载缓存会丢失，电脑上已保存的记录不受影响。",
            parent=self,
        ):
            return
        self.entries[1].delete(0, "end")
        self.busy = True
        self.boot = self.app.info["boot"]
        self.save.config(state="disabled")
        self.clear.config(state="disabled")
        self.msg.config(text="正在等待设备确认…", fg=TEAL)
        self.app.monitor.requests.put(cmd)
        self.after(12000, self.timeout)

    def timeout(self):
        if self.busy:
            self.notice("未收到板子重启确认，请检查连接后重新打开配置。")
            self.busy = False
            self.save.config(state="normal")
            self.clear.config(state="normal")
