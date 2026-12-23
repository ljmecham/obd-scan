"""Live multi-channel strip chart. Samples stay in memory; nothing is plotted with matplotlib."""

from __future__ import annotations

import time
import tkinter as tk
from collections import deque
from typing import Iterable, Optional

from obd.chart import PALETTE, _clock, _num, _padded
from obd.theme import BG, CARD, FONT, GRID, MUTED, TEXT, TRACK

WINDOW_S = 180.0
MAX_POINTS = 720


class LiveHistory:
    """Rolling time series keyed by PID."""

    def __init__(self, window_s: float = WINDOW_S, maxlen: int = MAX_POINTS):
        self.window_s = float(window_s)
        self.maxlen = int(maxlen)
        self.series: dict[str, deque[tuple[float, float]]] = {}
        self.labels: dict[str, str] = {}
        self.started = time.monotonic()

    def clear(self) -> None:
        self.series.clear()
        self.labels.clear()
        self.started = time.monotonic()

    def note(self, pid: str, number: Optional[float], label: str = "", now: Optional[float] = None) -> None:
        if not pid or number is None:
            return
        moment = time.monotonic() if now is None else now
        bucket = self.series.get(pid)
        if bucket is None:
            bucket = deque(maxlen=self.maxlen)
            self.series[pid] = bucket
        bucket.append((moment, float(number)))
        if label:
            self.labels[pid] = label
        cutoff = moment - self.window_s
        while bucket and bucket[0][0] < cutoff:
            bucket.popleft()

    def points(self, pid: str, now: Optional[float] = None) -> list[tuple[float, float]]:
        moment = time.monotonic() if now is None else now
        cutoff = moment - self.window_s
        return [(when, value) for when, value in self.series.get(pid, ()) if when >= cutoff]

    def pids(self) -> list[str]:
        return list(self.series)


DEFAULT_LIVE = ("TFT", "05", "0C", "DT1", "06", "07", "42", "0D")


class LiveChart(tk.Frame):
    """Overlay of recent live channels, each scaled to its own low and high."""

    def __init__(self, master: tk.Widget, history: LiveHistory):
        super().__init__(master, bg=BG)
        self.history = history
        self.selected: list[str] = []
        self.vars: dict[str, tk.BooleanVar] = {}
        tools = tk.Frame(self, bg=BG)
        tools.pack(fill="x", padx=16, pady=(8, 4))
        tk.Label(
            tools,
            text="Live trends for the last three minutes. Each line uses its own scale.",
            bg=BG, fg=MUTED, font=(FONT, 10),
        ).pack(side="left")
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.side = tk.Frame(body, bg=CARD, width=240, highlightbackground=TRACK, highlightthickness=1)
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)
        self.checks = tk.Frame(self.side, bg=CARD)
        self.checks.pack(fill="both", expand=True, padx=8, pady=8)
        self.plot = tk.Canvas(body, bg=CARD, highlightthickness=1, highlightbackground=TRACK)
        self.plot.pack(side="left", fill="both", expand=True, padx=(12, 0))
        self.plot.bind("<Configure>", lambda _e: self.draw())
        self.readout = tk.Label(self, text="", bg=BG, fg=TEXT, font=(FONT, 10), anchor="w", justify="left")
        self.readout.pack(fill="x", padx=16, pady=(0, 8))

    def set_channels(self, pids: Iterable[str], labels: Optional[dict] = None) -> None:
        labels = labels or {}
        wanted = [pid for pid in pids if pid]
        current = set(self.vars)
        if set(wanted) == current and wanted:
            return
        for child in self.checks.winfo_children():
            child.destroy()
        previous = {pid: var.get() for pid, var in self.vars.items()}
        self.vars.clear()
        defaults = [pid for pid in DEFAULT_LIVE if pid in wanted][:6]
        if not defaults:
            defaults = wanted[:4]
        for index, pid in enumerate(wanted):
            checked = previous.get(pid)
            if checked is None:
                checked = pid in defaults
            var = tk.BooleanVar(value=checked)
            self.vars[pid] = var
            color = PALETTE[index % len(PALETTE)]
            name = labels.get(pid) or self.history.labels.get(pid) or pid
            tk.Checkbutton(
                self.checks, text=name, variable=var, command=self.draw,
                bg=CARD, fg=color, selectcolor=BG, activebackground=CARD,
                activeforeground=color, font=(FONT, 10), anchor="w",
            ).pack(fill="x", pady=1)
        self.draw()

    def draw(self) -> None:
        plot = self.plot
        plot.delete("all")
        width = max(plot.winfo_width(), 40)
        height = max(plot.winfo_height(), 40)
        plot.create_rectangle(0, 0, width, height, fill=CARD, outline="")
        selected = [pid for pid, var in self.vars.items() if var.get()]
        now = time.monotonic()
        prepared = []
        for pid in selected:
            raw = self.history.points(pid, now)
            if len(raw) < 2:
                continue
            low = min(item[1] for item in raw)
            high = max(item[1] for item in raw)
            color = PALETTE[list(self.vars).index(pid) % len(PALETTE)]
            prepared.append((pid, raw, low, high, color))
        left, top, right, bottom = 64, 16, max(width - 16, 80), max(height - 36, 40)
        if not prepared:
            plot.create_text(
                width / 2, height / 2,
                text="Connect and wait for a few live samples, then pick channels.",
                fill=MUTED, font=(FONT, 12),
            )
            self.readout.configure(text="")
            return
        t0 = min(item[0][0] for item in (row[1] for row in prepared))
        t1 = max(now, t0 + 1.0)
        for step in range(5):
            fraction = step / 4
            y = bottom - fraction * (bottom - top)
            plot.create_line(left, y, right, y, fill=GRID)
            x = left + fraction * (right - left)
            plot.create_line(x, top, x, bottom, fill=GRID)
            ago = t1 - (t0 + fraction * (t1 - t0))
            stamp = "now" if ago < 0.5 else f"{_clock(ago)} ago"
            plot.create_text(x, bottom + 14, text=stamp, fill=TEXT, font=(FONT, 8))
        plot.create_text((left + right) / 2, bottom + 28, text="Time", fill=MUTED, font=(FONT, 9))
        lines = []
        for pid, raw, low, high, color in prepared:
            span_low, span_high = _padded(low, high)
            coords = []
            for moment, value in raw:
                x = left + (moment - t0) / (t1 - t0) * (right - left)
                fraction = 0.5 if span_high == span_low else (value - span_low) / (span_high - span_low)
                y = bottom - max(0.0, min(1.0, fraction)) * (bottom - top)
                coords.extend((x, y))
            if len(coords) >= 4:
                plot.create_line(*coords, fill=color, width=2, smooth=False)
            name = self.history.labels.get(pid) or pid
            lines.append(f"{name}: {_num(raw[-1][1])}   ({_num(low)} to {_num(high)})")
        self.readout.configure(text="    ".join(lines[:6]))
