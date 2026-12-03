"""Overlay chart for a drive log. Each item is scaled to itself so shapes can be compared."""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog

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
        tools.pack(fill="x", padx=16, pady=8)
        button(tools, "Open log", self.open_dialog).pack(side="left")
        self.file_label = tk.Label(tools, text="No log open", bg=BG, fg=MUTED, font=("Segoe UI", 10))
        self.file_label.pack(side="left", padx=10)
        tk.Label(
            tools,
            text="Each line is stretched to its own high and low, so a temperature can sit on top of throttle.",
            bg=BG, fg=MUTED, font=("Segoe UI", 10),
        ).pack(side="left", padx=8)

        body = tk.Frame(page, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        side = tk.Frame(body, bg=PANEL, width=280)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.checks = tk.Frame(side, bg=PANEL)
        canvas = tk.Canvas(side, bg=PANEL, highlightthickness=0)
        scroll = tk.Scrollbar(side, command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.create_window((0, 0), window=self.checks, anchor="nw")
        self.checks.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))

        plot_wrap = tk.Frame(body, bg=BG)
        plot_wrap.pack(side="left", fill="both", expand=True, padx=(12, 0))
        self.plot = tk.Canvas(plot_wrap, bg=CARD, highlightthickness=0, height=460)
        self.plot.pack(fill="both", expand=True)
        self.plot.bind("<Configure>", lambda _e: self.draw())
        self.plot.bind("<Motion>", self._hover)
        self.plot.bind("<Leave>", lambda _e: self._set_cursor(None))
        self.readout = tk.Label(plot_wrap, text="", bg=BG, fg=TEXT, font=("Consolas", 10), anchor="w", justify="left")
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
        minutes = 0.0
        if rows:
            try:
                minutes = float(rows[-1].get("time_s") or 0) / 60.0
            except ValueError:
                minutes = 0.0
        self.file_label.configure(text=f"{os_name(path)}   {len(rows)} samples   {minutes:.1f} min")
        self.draw()

    def _selected(self) -> list[str]:
        return [name for name in self.names if self.vars.get(name) and self.vars[name].get()]

    def _hover(self, event) -> None:
        left, _top, right, _bottom = _margins(self.plot)
        width = max(right - left, 1)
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
        fraction = (event.x - left) / width
        self._set_cursor(t0 + fraction * (t1 - t0))

    def _set_cursor(self, when: float | None) -> None:
        self.cursor_time = when
        self.draw()

    def draw(self) -> None:
        plot = self.plot
        plot.delete("all")
        width = max(plot.winfo_width(), 10)
        height = max(plot.winfo_height(), 10)
        left, top, right, bottom = _margins(plot)
        plot.create_rectangle(0, 0, width, height, fill=CARD, outline="")
        for step in range(5):
            y = top + (bottom - top) * step / 4
            plot.create_line(left, y, right, y, fill=GRID)
        selected = self._selected()
        if not self.rows or not selected:
            plot.create_text(width / 2, height / 2, text="Open a drive log and check the items to overlay.", fill=MUTED, font=("Segoe UI", 12))
            self.readout.configure(text="")
            return
        try:
            t0 = float(self.rows[0]["time_s"])
            t1 = float(self.rows[-1]["time_s"])
        except (KeyError, ValueError):
            return
        if t1 <= t0:
            t1 = t0 + 1
        plot.create_text(left, bottom + 18, text=_clock(t0), fill=MUTED, anchor="w", font=("Segoe UI", 9))
        plot.create_text(right, bottom + 18, text=_clock(t1), fill=MUTED, anchor="e", font=("Segoe UI", 9))

        readout = [f"at {_clock(self.cursor_time)}" if self.cursor_time is not None else "Move across the chart to read a moment."]
        for index, name in enumerate(selected):
            raw = series_points(self.rows, name)
            if len(raw) < 2:
                continue
            color = PALETTE[self.names.index(name) % len(PALETTE)]
            low = min(point[1] for point in raw)
            high = max(point[1] for point in raw)
            span = high - low or 1.0
            drawn = decimate(raw)
            coords = []
            for moment, value in drawn:
                x = left + (moment - t0) / (t1 - t0) * (right - left)
                y = bottom - (value - low) / span * (bottom - top)
                coords.extend((x, y))
            plot.create_line(*coords, fill=color, width=2, smooth=False)
            if self.cursor_time is not None:
                value = _value_at(raw, self.cursor_time)
                readout.append(f"{name}: {value:.2f}   range {low:.1f} to {high:.1f}")
            else:
                readout.append(f"{name}: {low:.1f} to {high:.1f}")
        if self.cursor_time is not None:
            x = left + (self.cursor_time - t0) / (t1 - t0) * (right - left)
            plot.create_line(x, top, x, bottom, fill="#f4f7fb", dash=(3, 3))
        self.readout.configure(text="\n".join(readout[:8]))


def _margins(plot: tk.Canvas) -> tuple[int, int, int, int]:
    width = max(plot.winfo_width(), 10)
    height = max(plot.winfo_height(), 10)
    return 48, 16, width - 16, height - 36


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


def os_name(path: str) -> str:
    import os
    return os.path.basename(path)
