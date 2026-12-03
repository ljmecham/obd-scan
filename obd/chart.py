"""Drive-log charts. One channel uses real units. Overlay scales each line to itself."""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, ttk

from obd.logbook import SKIP, decimate, load_csv, series_points

BG = "#10141a"
PANEL = "#181e27"
CARD = "#1e2631"
TEXT = "#eef2f6"
MUTED = "#93a0b0"
GRID = "#2c3644"
PALETTE = ["#7eb6ff", "#3dd68c", "#e8a838", "#ff5c5c", "#c58bff", "#4ad4d4", "#f4f7fb", "#ff8bd2"]


class ChartPage:
    def __init__(self, page: tk.Frame, button):
        self.page = page
        self.path = ""
        self.rows: list[dict[str, str]] = []
        self.names: list[str] = []
        self.vars: dict[str, tk.BooleanVar] = {}
        self.cursor_time: float | None = None

        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=(8, 4))
        button(tools, "Open log", self.open_dialog).pack(side="left")
        self.file_label = tk.Label(tools, text="No log open", bg=BG, fg=MUTED, font=("Segoe UI", 10))
        self.file_label.pack(side="left", padx=10)

        pick = tk.Frame(page, bg=BG)
        pick.pack(fill="x", padx=16, pady=(0, 4))
        tk.Label(pick, text="Chart", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left")
        self.view = tk.StringVar(value="One channel")
        view_box = ttk.Combobox(pick, textvariable=self.view, width=14, state="readonly", values=("One channel", "Overlay"))
        view_box.pack(side="left", padx=(8, 16))
        view_box.bind("<<ComboboxSelected>>", lambda _e: self._apply_view())
        tk.Label(pick, text="Channel", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left")
        self.channel = tk.StringVar()
        self.channel_box = ttk.Combobox(pick, textvariable=self.channel, width=32, state="readonly")
        self.channel_box.pack(side="left", padx=8)
        self.channel_box.bind("<<ComboboxSelected>>", lambda _e: self.draw())

        self.legend = tk.Frame(page, bg=BG)
        self.legend.pack(fill="x", padx=16, pady=(0, 4))

        body = tk.Frame(page, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.side = tk.Frame(body, bg=PANEL, width=280)
        self.side.pack_propagate(False)
        self.checks = tk.Frame(self.side, bg=PANEL)
        canvas = tk.Canvas(self.side, bg=PANEL, highlightthickness=0)
        scroll = tk.Scrollbar(self.side, command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.create_window((0, 0), window=self.checks, anchor="nw")
        self.checks.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))

        self.plot_wrap = tk.Frame(body, bg=BG)
        self.plot_wrap.pack(side="left", fill="both", expand=True)
        self.plot = tk.Canvas(self.plot_wrap, bg=CARD, highlightthickness=0, width=800, height=460)
        self.plot.pack(fill="both", expand=True)
        self.plot.bind("<Configure>", lambda _e: self.draw())
        self.plot.bind("<Motion>", self._hover)
        self.plot.bind("<Leave>", lambda _e: self._set_cursor(None))
        self.readout = tk.Label(self.plot_wrap, text="", bg=BG, fg=TEXT, font=("Consolas", 10), anchor="w", justify="left")
        self.readout.pack(fill="x", pady=(6, 0))

    def open_dialog(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.page.winfo_toplevel(),
            filetypes=[("CSV logs", "*.csv"), ("All files", "*.*")],
            title="Open a drive log",
        )
        if path:
            self.load(path)

    def load(self, path: str) -> None:
        fields, rows = load_csv(path)
        self.path = path
        self.rows = rows
        self.names = [name for name in fields if name not in SKIP]
        self.cursor_time = None
        for child in self.checks.winfo_children():
            child.destroy()
        self.vars.clear()
        for index, name in enumerate(self.names):
            var = tk.BooleanVar(value=index < 4)
            self.vars[name] = var
            color = PALETTE[index % len(PALETTE)]
            tk.Checkbutton(
                self.checks, text=name, variable=var, command=self.draw,
                bg=PANEL, fg=color, selectcolor=CARD, activebackground=PANEL,
                activeforeground=color, font=("Segoe UI", 10), anchor="w",
            ).pack(fill="x", padx=8, pady=1)
        self.channel_box["values"] = self.names
        if self.channel.get() not in self.names:
            preferred = next((name for name in self.names if name.lower().startswith("coolant")), "")
            self.channel.set(preferred or (self.names[0] if self.names else ""))
        minutes = 0.0
        if rows:
            try:
                minutes = float(rows[-1].get("time_s") or 0) / 60.0
            except ValueError:
                minutes = 0.0
        self.file_label.configure(text=f"{os.path.basename(path)}   {len(rows)} samples   {minutes:.1f} min")
        self._apply_view()

    def _apply_view(self) -> None:
        one = self.view.get() != "Overlay"
        self.channel_box.configure(state="readonly" if one else "disabled")
        if one:
            self.side.pack_forget()
            self.plot_wrap.pack_configure(padx=0)
        else:
            self.side.pack(side="left", fill="y")
            self.plot_wrap.pack_forget()
            self.plot_wrap.pack(side="left", fill="both", expand=True, padx=(12, 0))
        self.draw()

    def _selected(self) -> list[str]:
        if self.view.get() != "Overlay":
            name = self.channel.get()
            return [name] if name in self.names else []
        return [name for name in self.names if self.vars.get(name) and self.vars[name].get()]

    def _hover(self, event) -> None:
        width, height = _size(self.plot)
        left, _top, right, _bottom = _margins(width, height)
        span = max(right - left, 1)
        if not self.rows or event.x < left or event.x > right:
            self._set_cursor(None)
            return
        try:
            t0 = float(self.rows[0]["time_s"])
            t1 = float(self.rows[-1]["time_s"])
        except (KeyError, ValueError):
            return
        if t1 <= t0:
            return
        self._set_cursor(t0 + (event.x - left) / span * (t1 - t0))

    def _set_cursor(self, when: float | None) -> None:
        self.cursor_time = when
        self.draw()

    def draw(self) -> None:
        plot = self.plot
        plot.delete("all")
        width, height = _size(plot)
        left, top, right, bottom = _margins(width, height)
        plot.create_rectangle(0, 0, width, height, fill=CARD, outline="")
        selected = self._selected()
        if not self.rows or not selected:
            plot.create_text(width / 2, height / 2, text="Open a drive log, then pick a channel.", fill=MUTED, font=("Segoe UI", 12))
            self.readout.configure(text="")
            self._legend([])
            return
        try:
            t0 = float(self.rows[0]["time_s"])
            t1 = float(self.rows[-1]["time_s"])
        except (KeyError, ValueError):
            return
        if t1 <= t0:
            t1 = t0 + 1
        overlay = self.view.get() == "Overlay"
        prepared = []
        for name in selected:
            raw = series_points(self.rows, name)
            if len(raw) < 2:
                continue
            low = min(point[1] for point in raw)
            high = max(point[1] for point in raw)
            color = PALETTE[self.names.index(name) % len(PALETTE)]
            prepared.append((name, raw, low, high, color))
        if not prepared:
            plot.create_text(width / 2, height / 2, text="That channel does not have enough samples yet.", fill=MUTED, font=("Segoe UI", 12))
            self.readout.configure(text="")
            self._legend([])
            return

        if overlay:
            y_low, y_high = 0.0, 100.0
            y_title = "each channel, own scale"
        else:
            _name, _raw, low, high, _color = prepared[0]
            y_low, y_high = _padded(low, high)
            y_title = _name
        _draw_axes(plot, left, top, right, bottom, t0, t1, y_low, y_high, y_title, percent=overlay)

        legend = []
        readout = [f"at {_clock(self.cursor_time)}" if self.cursor_time is not None else "Move across the chart to read a moment."]
        for name, raw, low, high, color in prepared:
            span = (high - low) or 1.0
            coords = []
            for moment, value in decimate(raw):
                x = left + (moment - t0) / (t1 - t0) * (right - left)
                if overlay:
                    fraction = (value - low) / span
                else:
                    fraction = (value - y_low) / (y_high - y_low or 1.0)
                y = bottom - fraction * (bottom - top)
                coords.extend((x, y))
            if len(coords) >= 4:
                plot.create_line(*coords, fill=color, width=2, smooth=False)
            detail = f"{_num(low)} to {_num(high)}"
            legend.append((color, name, detail))
            if self.cursor_time is not None:
                readout.append(f"{name}: {_num(_value_at(raw, self.cursor_time))}")
            else:
                readout.append(f"{name}: {detail}")
        if self.cursor_time is not None:
            x = left + (self.cursor_time - t0) / (t1 - t0) * (right - left)
            plot.create_line(x, top, x, bottom, fill="#f4f7fb", dash=(3, 3))
        self._legend(legend)
        self.readout.configure(text="\n".join(readout[:8]))

    def _legend(self, items: list[tuple[str, str, str]]) -> None:
        for child in self.legend.winfo_children():
            child.destroy()
        if not items:
            return
        heading = "Overlay" if self.view.get() == "Overlay" else "vs time"
        tk.Label(self.legend, text=heading, bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left")
        for color, name, detail in items:
            swatch = tk.Canvas(self.legend, width=18, height=10, bg=BG, highlightthickness=0)
            swatch.create_line(0, 5, 18, 5, fill=color, width=3)
            swatch.pack(side="left", padx=(12, 4))
            tk.Label(self.legend, text=f"{name}   {detail}", bg=BG, fg=TEXT, font=("Segoe UI", 10)).pack(side="left")


def _size(plot: tk.Canvas) -> tuple[int, int]:
    width = plot.winfo_width()
    height = plot.winfo_height()
    if width < 20:
        width = int(plot.cget("width") or 800)
    if height < 20:
        height = int(plot.cget("height") or 460)
    return width, height


def _margins(width: int, height: int) -> tuple[int, int, int, int]:
    return 78, 16, max(width - 18, 90), max(height - 46, 40)


def _padded(low: float, high: float) -> tuple[float, float]:
    span = high - low
    pad = span * 0.08 if span else 1.0
    return low - pad, high + pad


def _draw_axes(plot, left, top, right, bottom, t0, t1, y_low, y_high, y_title: str, percent: bool) -> None:
    plot.create_text(18, (top + bottom) / 2, text=y_title, angle=90, fill=MUTED, font=("Segoe UI", 8), anchor="center")
    plot.create_text((left + right) / 2, bottom + 32, text="Time", fill=MUTED, font=("Segoe UI", 9))
    for step in range(5):
        fraction = step / 4
        y = bottom - fraction * (bottom - top)
        value = y_low + fraction * (y_high - y_low)
        label = f"{value:.0f}%" if percent else _num(value)
        plot.create_line(left, y, right, y, fill=GRID)
        plot.create_text(left - 8, y, text=label, fill=MUTED, anchor="e", font=("Segoe UI", 8))
        x = left + fraction * (right - left)
        moment = t0 + fraction * (t1 - t0)
        plot.create_line(x, top, x, bottom, fill=GRID)
        plot.create_text(x, bottom + 14, text=_clock(moment), fill=TEXT, font=("Segoe UI", 8))


def _num(value: float) -> str:
    magnitude = abs(value)
    if magnitude >= 100:
        return f"{value:.0f}"
    if magnitude >= 10:
        return f"{value:.1f}"
    return f"{value:.2f}"


def _clock(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _value_at(points: list[tuple[float, float]], moment: float) -> float:
    nearest = min(points, key=lambda item: abs(item[0] - moment))
    return nearest[1]
