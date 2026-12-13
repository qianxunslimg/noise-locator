"""Windows USB 记录器的时间轴。纵轴为 ADC 读数，校准前不能换算成分贝。"""

import tkinter as tk

INK = "#192d40"
DIM = "#536c7d"
BG = "#f1f5f8"
PAPER = "#ffffff"
TEAL = "#006c63"
LINE = "#087e7c"
BLUE = "#385fc3"
AMBER = "#aa5118"
GRID = "#dbe5e9"
FONT = "Microsoft YaHei UI"


def label(parent, text="", size=10, fg=INK, bold=False, **kw):
    return tk.Label(
        parent,
        text=text,
        bg=parent["bg"] if "bg" in parent.keys() else PAPER,  # noqa: SIM118  Tk 控件不是字典
        fg=fg,
        bd=0,
        padx=0,
        pady=0,
        font=(FONT, size, "bold" if bold else "normal"),
        **kw,
    )


def button(parent, text, command, primary=False):
    return tk.Button(
        parent,
        text=text,
        command=command,
        font=(FONT, 10, "bold" if primary else "normal"),
        fg=PAPER if primary else INK,
        bg=TEAL if primary else "#e6eef2",
        activebackground="#075853" if primary else "#d3e2e8",
        activeforeground=PAPER if primary else INK,
        disabledforeground="#87999c",
        relief="flat",
        bd=0,
        padx=13,
        pady=7,
        cursor="hand2",
    )


class Plot(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, bg=PAPER, bd=0, highlightthickness=0, height=218)
        self.trace = []
        self.bind("<Motion>", self.inspect)
        self.bind("<Leave>", self.leave)
        self.cursor = None

    def render(self, trace, left, right, limit, live=True, swing=False):
        self.swing = swing
        self.delete("all")
        self.trace = trace
        self.live = live
        w, h = self.winfo_width(), self.winfo_height()
        if w < 100 or h < 65:
            return
        f = (FONT, 9)
        x0, y0, x1, y1 = 53, 13, w - 22, h - 31
        if not trace:
            self.create_text(w / 2, h / 2, text="等待 GPIO4 的振动读数", fill=DIM, font=(FONT, 11))
            return
        highest = max(limit, max(p[1] for p in trace))
        # 实时振幅只放大阈值附近，强冲击不会把随后的小波动压扁。回看保留全量程。
        if swing:
            cap = min(4095, max(40, limit * 2, highest if not live else 0))
        else:
            cap = next(n for n in (500, 1000, 2000, 4095) if n >= highest)

        def x(t):
            return x0 + (x1 - x0) * (t - left) / max(0.001, right - left)

        def y(v):
            return y1 - (y1 - y0) * min(v, cap) / cap

        self.mapping = x, y, x0, x1, y0, y1
        divisions = 2 if y1 - y0 < 95 else 4
        for i in range(divisions + 1):
            n = round(cap * i / divisions)
            self.create_line(x0, y(n), x1, y(n), fill=GRID)
            self.create_text(x0 - 9, y(n), text=str(n), fill=DIM, anchor="e", font=f)
        for i in range(6):
            t = left + (right - left) * i / 5
            text = ("现在" if i == 5 else f"{t - right:.0f} 秒") if live else f"{t:+.1f} 秒"
            self.create_text(
                x(t), y1 + 16, text=text, font=f, fill=DIM, anchor="e" if i == 5 else "center"
            )
        if not live and left <= 0:
            self.create_line(x(0), y0, x(0), y1, fill=INK, dash=(3, 4))
        if limit:
            self.create_line(x0, y(limit), x1, y(limit), fill=AMBER, dash=(6, 4), width=1)
        series = [(1, LINE)] if swing else [(1, LINE), (2, BLUE)]
        for col, color in series:
            group = []
            last = None
            for point in trace:
                if last is not None and (point[0] - last > 0.25 or point[0] < last):
                    if len(group) >= 4:
                        self.create_line(group, fill=color, width=1.6)
                    group = []
                group.extend((x(point[0]), y(point[col])))
                last = point[0]
            if len(group) >= 4:
                self.create_line(group, fill=color, width=1.6)
        best = max(trace, key=lambda p: p[1])
        bx, by = x(best[0]), y(best[1])
        if swing and live:
            active = False
            for t, v, _ in trace:
                hit = (limit and v >= limit) or v > cap
                if hit and not active:
                    cx, cy = x(t), y(v)
                    if v > cap:
                        self.create_polygon(cx - 5, cy + 1, cx + 5, cy + 1, cx, cy - 6, fill=AMBER)
                    else:
                        self.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, fill=AMBER, outline="")
                active = hit
        if (limit and best[1] >= limit) or best[1] > cap:
            self.create_oval(bx - 3, by - 3, bx + 3, by + 3, fill=AMBER, outline="")
            self.create_text(
                min(x1 - 32, max(x0 + 32, bx)),
                by + 15 if by < y0 + 12 else by - 14,
                text=("↑ " if best[1] > cap else "")
                + ("满量程" if best[1] >= 4095 else str(best[1])),
                font=(FONT, 9, "bold"),
                fill=AMBER,
            )
        if self.cursor is not None:
            self.inspect_at(self.cursor)

    def leave(self, event):
        self.cursor = None
        self.delete("tip")

    def inspect(self, event):
        self.cursor = event.x
        self.inspect_at(event.x)

    def inspect_at(self, px):
        self.delete("tip")
        if not self.trace or not hasattr(self, "mapping"):
            return
        x, _, x0, x1, y0, y1 = self.mapping
        if not x0 <= px <= x1:
            return
        pt = min(self.trace, key=lambda p: abs(x(p[0]) - px))
        cx = x(pt[0])
        if abs(cx - px) > 18:
            return
        t = f"{pt[0] - self.trace[-1][0]:.2f} 秒" if self.live else f"{pt[0]:+.2f} 秒"
        self.create_line(cx, y0, cx, y1, fill=INK, tags="tip")
        tx = min(x1 - 225, max(x0, cx + 10 if cx < (x1 + x0) / 2 else cx - 235))
        self.create_rectangle(tx, y0 + 2, tx + 224, y0 + 33, fill=INK, outline="", tags="tip")
        self.create_text(
            tx + 112,
            y0 + 17,
            text=f"{t}    振幅 {pt[1]}" if self.swing else f"{t}    峰值 {pt[1]}    均值 {pt[2]}",
            fill=PAPER,
            font=(FONT, 9),
            tags="tip",
        )
