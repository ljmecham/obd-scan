"""Drive-log charts. One channel uses real units. Overlay scales each line to itself.

Drag across the plot to zoom in time. The wheel zooms around the cursor, and
shift plus the wheel pans. Dual axis puts two channels on their own units.
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, ttk

from obd.logbook import SKIP, compare_logs, decimate, format_comparison, load_csv, series_points
from obd.theme import ACCENT, BG, CARD, FONT, GRID, MONO, MUTED, PANEL, TEXT, TRACK, WARN

PALETTE = ["#7eb6ff", "#3dd68c", "#e8a838", "#ff5c5c", "#c58bff", "#4ad4d4", "#f4f7fb", "#ff8bd2"]


def event_marks(rows: list[dict]) -> list[tuple[float, str]]:
    marks = []
    for row in rows:
        text = (row.get("Event") or "").strip()
        if not text:
            continue
        try:
            marks.append((float(row["time_s"]), text))
        except (KeyError, TypeError, ValueError):
            continue
    return marks


def clamp_window(t0: float, t1: float, full0: float, full1: float) -> tuple[float, float]:
    span = max(t1 - t0, 1e-6)
    full = max(full1 - full0, 1e-6)
    if span >= full - 1e-9:
        return full0, full1
    if t0 < full0:
        return full0, full0 + span
    if t1 > full1:
        return full1 - span, full1
    return t0, t1


def zoom_window(t0: float, t1: float, anchor: float, factor: float, full0: float, full1: float) -> tuple[float, float]:
    """Zoom around ``anchor``. ``factor`` below 1 zooms in."""
    span = max(t1 - t0, 1e-6)
    full = max(full1 - full0, 1e-6)
    new_span = span * factor
    if new_span >= full:
        return full0, full1
    new_span = max(new_span, full * 0.01, 0.25)
    left_ratio = (anchor - t0) / span if span else 0.5
    left_ratio = min(1.0, max(0.0, left_ratio))
    start = anchor - left_ratio * new_span
    return clamp_window(start, start + new_span, full0, full1)


def pan_window(t0: float, t1: float, fraction: float, full0: float, full1: float) -> tuple[float, float]:
    """Slide the visible window by ``fraction`` of its own width."""
    span = max(t1 - t0, 1e-6)
    return clamp_window(t0 + fraction * span, t1 + fraction * span, full0, full1)


def window_from_pixels(x0: float, x1: float, left: float, right: float, t0: float, t1: float) -> tuple[float, float]:
    span_px = max(right - left, 1.0)
    start = t0 + (min(x0, x1) - left) / span_px * (t1 - t0)
    end = t0 + (max(x0, x1) - left) / span_px * (t1 - t0)
    return start, end


def axis_fraction(value: float, low: float, high: float) -> float:
    span = high - low
    if not span:
        return 0.5
    return (value - low) / span


def window_stats(points: list[tuple[float, float]], t0: float, t1: float) -> dict | None:
    values = [value for moment, value in points if t0 <= moment <= t1]
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        median = ordered[mid]
    else:
        median = (ordered[mid - 1] + ordered[mid]) / 2.0
    return {"min": ordered[0], "median": float(median), "max": ordered[-1], "count": len(ordered)}


class ChartPage:
    def __init__(self, page: tk.Frame, button, on_analyze=None, on_export=None, on_copy=None):
        self.page = page
        self.on_analyze = on_analyze
        self.on_export = on_export
        self.on_copy = on_copy
        self.path = ""
        self.rows: list[dict[str, str]] = []
        self.names: list[str] = []
        self.vars: dict[str, tk.BooleanVar] = {}
        self.cursor_time: float | None = None
        self.window: tuple[float, float] | None = None
        self._drag: tuple[int, int] | None = None
        self._full: tuple[float, float] = (0.0, 1.0)

        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=(8, 4))
        button(tools, "Open log", self.open_dialog).pack(side="left")
        button(tools, "Reset zoom", self.reset_zoom).pack(side="left", padx=(8, 0))
        button(tools, "Analyze log", self.analyze).pack(side="left", padx=(8, 0))
        button(tools, "Export report", self.export).pack(side="left", padx=(8, 0))
        button(tools, "Compare logs", self.compare_dialog).pack(side="left", padx=(8, 0))
        button(tools, "Copy summary", self.copy_summary).pack(side="left", padx=(8, 0))
        self.file_label = tk.Label(tools, text="No log open", bg=BG, fg=MUTED, font=(FONT, 10))
        self.file_label.pack(side="left", padx=10)

        pick = tk.Frame(page, bg=BG)
        pick.pack(fill="x", padx=16, pady=(0, 4))
        tk.Label(pick, text="Chart", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left")
        self.view = tk.StringVar(value="One channel")
        view_box = ttk.Combobox(
            pick, textvariable=self.view, width=14, state="readonly",
            values=("One channel", "Overlay", "Dual axis"),
        )
        view_box.pack(side="left", padx=(8, 16))
        view_box.bind("<<ComboboxSelected>>", lambda _e: self._apply_view())
        self.left_caption = tk.Label(pick, text="Channel", bg=BG, fg=MUTED, font=(FONT, 10))
        self.left_caption.pack(side="left")
        self.channel = tk.StringVar()
        self.channel_box = ttk.Combobox(pick, textvariable=self.channel, width=28, state="readonly")
        self.channel_box.pack(side="left", padx=8)
        self.channel_box.bind("<<ComboboxSelected>>", lambda _e: self.draw())
        self.right_caption = tk.Label(pick, text="Right", bg=BG, fg=MUTED, font=(FONT, 10))
        self.right_channel = tk.StringVar()
        self.right_box = ttk.Combobox(pick, textvariable=self.right_channel, width=28, state="readonly")
        self.right_box.bind("<<ComboboxSelected>>", lambda _e: self.draw())

        self.legend = tk.Frame(page, bg=BG)
        self.legend.pack(fill="x", padx=16, pady=(0, 4))

        body = tk.Frame(page, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.side = tk.Frame(body, bg=PANEL, width=280, highlightbackground=TRACK, highlightthickness=1)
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
        self.plot = tk.Canvas(self.plot_wrap, bg=CARD, highlightthickness=1, highlightbackground=TRACK, width=800, height=460)
        self.plot.pack(fill="both", expand=True)
        self.plot.bind("<Configure>", lambda _e: self.draw())
        self.plot.bind("<Motion>", self._motion)
        self.plot.bind("<Leave>", lambda _e: self._set_cursor(None) if not self._drag else None)
        self.plot.bind("<ButtonPress-1>", self._press)
        self.plot.bind("<ButtonRelease-1>", self._release)
        self.plot.bind("<MouseWheel>", self._wheel)
        self.plot.bind("<Button-4>", lambda event: self._wheel_steps(event, 1))
        self.plot.bind("<Button-5>", lambda event: self._wheel_steps(event, -1))
        self.readout = tk.Label(self.plot_wrap, text="", bg=BG, fg=TEXT, font=(MONO, 10), anchor="w", justify="left")
        self.readout.pack(fill="x", pady=(6, 0))
        self.findings = tk.Text(
            self.plot_wrap, height=6, bg=PANEL, fg=TEXT, insertbackground=TEXT, bd=0,
            font=(FONT, 10), wrap="word", highlightthickness=1, highlightbackground=TRACK,
        )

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
        self.window = None
        self._hide_findings()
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
                activeforeground=color, font=(FONT, 10), anchor="w",
            ).pack(fill="x", padx=8, pady=1)
        self.channel_box["values"] = self.names
        self.right_box["values"] = self.names
        if self.channel.get() not in self.names:
            preferred = next((name for name in self.names if name.lower().startswith("coolant")), "")
            self.channel.set(preferred or (self.names[0] if self.names else ""))
        if self.right_channel.get() not in self.names or self.right_channel.get() == self.channel.get():
            other = next((name for name in self.names if name != self.channel.get()), "")
            self.right_channel.set(other)
        minutes = 0.0
        if rows:
            try:
                minutes = float(rows[-1].get("time_s") or 0) / 60.0
            except ValueError:
                minutes = 0.0
        self.file_label.configure(text=f"{os.path.basename(path)}   {len(rows)} samples   {minutes:.1f} min")
        self._apply_view()

    def reset_zoom(self) -> None:
        self.window = None
        self.draw()

    def analyze(self) -> None:
        if self.on_analyze:
            self.on_analyze(self.path, self.rows)
            return
        from obd.health import analyze as scan_log
        findings = scan_log(self.rows, list(self.rows[0].keys()) if self.rows else [])
        self._show_findings(findings)

    def export(self) -> None:
        if self.on_export:
            self.on_export(self.path, self.rows)
            return
        self.analyze()

    def copy_summary(self) -> None:
        if self.on_copy:
            self.on_copy(self.path, self.rows)

    def compare_dialog(self) -> None:
        window = tk.Toplevel(self.page.winfo_toplevel())
        window.title("Compare logs")
        window.configure(bg=BG)
        window.geometry("820x480")
        window.transient(self.page.winfo_toplevel())
        before = tk.StringVar(value=self.path)
        after = tk.StringVar()
        note = tk.StringVar(value="Log A is before. Log B is after. Only channels present in both files are compared.")

        def row(parent, label, variable):
            line = tk.Frame(parent, bg=BG)
            line.pack(fill="x", padx=12, pady=4)
            tk.Label(line, text=label, bg=BG, fg=MUTED, font=(FONT, 10), width=10, anchor="w").pack(side="left")
            tk.Entry(
                line, textvariable=variable, bg=CARD, fg=TEXT, insertbackground=TEXT,
                bd=0, font=(FONT, 10), highlightthickness=1, highlightbackground=TRACK,
            ).pack(side="left", fill="x", expand=True, padx=(0, 8))

            def browse() -> None:
                path = filedialog.askopenfilename(
                    parent=window,
                    filetypes=[("CSV logs", "*.csv"), ("All files", "*.*")],
                    title=f"Choose {label}",
                )
                if path:
                    variable.set(path)

            tk.Button(
                line, text="Browse", command=browse, bg=PANEL, fg=TEXT, bd=0, padx=10, pady=4, font=(FONT, 10),
            ).pack(side="left")

        row(window, "Before", before)
        row(window, "After", after)
        tk.Label(window, textvariable=note, bg=BG, fg=MUTED, font=(FONT, 10), anchor="w").pack(fill="x", padx=12, pady=(0, 6))
        tree = ttk.Treeview(window, columns=("metric", "before", "after", "delta"), show="headings", height=12)
        for column, heading, width in (
            ("metric", "Metric", 280),
            ("before", "Before", 160),
            ("after", "After", 160),
            ("delta", "Delta", 160),
        ):
            tree.heading(column, text=heading)
            tree.column(column, width=width, anchor="w")
        tree.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        def run() -> None:
            for item in tree.get_children():
                tree.delete(item)
            left, right = before.get().strip(), after.get().strip()
            if not left or not right or not os.path.exists(left) or not os.path.exists(right):
                note.set("Choose two CSV logs that are already on this computer.")
                return
            try:
                fields_a, rows_a = load_csv(left)
                fields_b, rows_b = load_csv(right)
                result = compare_logs(rows_a, fields_a, rows_b, fields_b)
            except OSError as exc:
                note.set(str(exc))
                return
            for item in result["rows"]:
                tree.insert("", "end", values=(item["metric"], item["before"], item["after"], item["delta"]))
            note.set(format_comparison(result).splitlines()[0] + f"  ·  {len(result['rows'])} rows")

        tk.Button(
            window, text="Compare", command=run, bg=ACCENT, fg="#0e141b", bd=0, padx=12, pady=6, font=(FONT, 10, "bold"),
        ).pack(anchor="w", padx=12, pady=(0, 12))

    def show_findings(self, findings) -> None:
        self._show_findings(findings)

    def _show_findings(self, findings) -> None:
        self.findings.pack(fill="x", pady=(6, 0))
        self.findings.configure(state="normal")
        self.findings.delete("1.0", "end")
        if not findings:
            self.findings.insert("1.0", "No pattern in this log matched the built-in checks.")
        else:
            lines = [item.line() if hasattr(item, "line") else str(item) for item in findings]
            self.findings.insert("1.0", "\n\n".join(lines))
        self.findings.configure(state="disabled")

    def _hide_findings(self) -> None:
        self.findings.pack_forget()

    def _apply_view(self) -> None:
        mode = self.view.get()
        one = mode == "One channel"
        dual = mode == "Dual axis"
        self.channel_box.configure(state="readonly" if one or dual else "disabled")
        self.left_caption.configure(text="Left" if dual else "Channel")
        if dual:
            self.right_caption.pack(side="left", padx=(8, 0))
            self.right_box.pack(side="left", padx=8)
            self.right_box.configure(state="readonly")
        else:
            self.right_caption.pack_forget()
            self.right_box.pack_forget()
        if one or dual:
            self.side.pack_forget()
            self.plot_wrap.pack_configure(padx=0)
        else:
            self.side.pack(side="left", fill="y")
            self.plot_wrap.pack_forget()
            self.plot_wrap.pack(side="left", fill="both", expand=True, padx=(12, 0))
        self.draw()

    def _selected(self) -> list[str]:
        mode = self.view.get()
        if mode == "Overlay":
            return [name for name in self.names if self.vars.get(name) and self.vars[name].get()]
        if mode == "Dual axis":
            chosen = []
            for name in (self.channel.get(), self.right_channel.get()):
                if name in self.names and name not in chosen:
                    chosen.append(name)
            return chosen
        name = self.channel.get()
        return [name] if name in self.names else []

    def _bounds(self) -> tuple[float, float]:
        try:
            t0 = float(self.rows[0]["time_s"])
            t1 = float(self.rows[-1]["time_s"])
        except (KeyError, ValueError, IndexError):
            return 0.0, 1.0
        if t1 <= t0:
            t1 = t0 + 1
        return t0, t1

    def _visible(self) -> tuple[float, float]:
        full0, full1 = self._bounds()
        self._full = (full0, full1)
        if not self.window:
            return full0, full1
        return clamp_window(self.window[0], self.window[1], full0, full1)

    def _press(self, event) -> None:
        self._drag = (event.x, event.y)
        self.plot.delete("band")

    def _release(self, event) -> None:
        start = self._drag
        self._drag = None
        self.plot.delete("band")
        if not start or not self.rows:
            return
        if abs(event.x - start[0]) < 12:
            self._hover(event)
            return
        width, height = _size(self.plot)
        left, _top, right, _bottom = _margins(width, height, self.view.get() == "Dual axis")
        visible = self._visible()
        t0, t1 = window_from_pixels(start[0], event.x, left, right, *visible)
        full0, full1 = self._full
        self.window = clamp_window(t0, t1, full0, full1)
        self.cursor_time = None
        self.draw()

    def _motion(self, event) -> None:
        if self._drag:
            self.plot.delete("band")
            x0 = self._drag[0]
            self.plot.create_rectangle(x0, 16, event.x, _size(self.plot)[1] - 46, outline=ACCENT, dash=(3, 2), tags="band")
            return
        self._hover(event)

    def _wheel(self, event) -> None:
        steps = 1 if event.delta > 0 else -1
        self._wheel_steps(event, steps)

    def _wheel_steps(self, event, steps: int) -> None:
        if not self.rows:
            return
        full0, full1 = self._bounds()
        visible = self._visible()
        width, height = _size(self.plot)
        left, _top, right, _bottom = _margins(width, height, self.view.get() == "Dual axis")
        span = max(right - left, 1)
        anchor = visible[0] + (event.x - left) / span * (visible[1] - visible[0])
        shift = bool(event.state & 0x0001)
        if shift:
            self.window = pan_window(*visible, -0.15 * steps, full0, full1)
        else:
            factor = 0.8 if steps > 0 else 1.25
            self.window = zoom_window(*visible, anchor, factor, full0, full1)
        if self.window == (full0, full1):
            self.window = None
        self.draw()

    def _hover(self, event) -> None:
        width, height = _size(self.plot)
        left, _top, right, _bottom = _margins(width, height, self.view.get() == "Dual axis")
        span = max(right - left, 1)
        if not self.rows or event.x < left or event.x > right:
            self._set_cursor(None)
            return
        t0, t1 = self._visible()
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
        dual = self.view.get() == "Dual axis"
        left, top, right, bottom = _margins(width, height, dual)
        plot.create_rectangle(0, 0, width, height, fill=CARD, outline="")
        selected = self._selected()
        if not self.rows or not selected:
            message = "Open a drive log, then pick a channel." if not self.rows else "Pick a channel to draw."
            plot.create_text(width / 2, height / 2, text=message, fill=MUTED, font=(FONT, 12))
            self.readout.configure(text="")
            self._legend([])
            return
        full0, full1 = self._bounds()
        self._full = (full0, full1)
        t0, t1 = self._visible()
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
            plot.create_text(width / 2, height / 2, text="That channel does not have enough samples yet.", fill=MUTED, font=(FONT, 12))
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
        if dual and len(prepared) > 1:
            _name, _raw, low, high, color = prepared[1]
            r_low, r_high = _padded(low, high)
            for step in range(5):
                fraction = step / 4
                y = bottom - fraction * (bottom - top)
                value = r_low + fraction * (r_high - r_low)
                plot.create_text(right + 8, y, text=_num(value), fill=color, anchor="w", font=(FONT, 8))
            plot.create_text(width - 14, (top + bottom) / 2, text=prepared[1][0], angle=90, fill=color, font=(FONT, 8))

        legend = []
        readout = [f"at {_clock(self.cursor_time)}" if self.cursor_time is not None else "Drag to zoom. Wheel zooms, shift-wheel pans."]
        stat_lines = []
        for index, (name, raw, low, high, color) in enumerate(prepared):
            span = (high - low) or 1.0
            if dual:
                axis_low, axis_high = _padded(low, high)
            elif overlay:
                axis_low, axis_high = low, high
            else:
                axis_low, axis_high = y_low, y_high
            coords = []
            visible_points = [(moment, value) for moment, value in decimate(raw) if t0 <= moment <= t1]
            if len(visible_points) < 2:
                visible_points = [(moment, value) for moment, value in raw if t0 <= moment <= t1]
            for moment, value in visible_points:
                x = left + (moment - t0) / (t1 - t0) * (right - left)
                if overlay:
                    fraction = axis_fraction(value, low, high if high != low else low + 1)
                else:
                    fraction = axis_fraction(value, axis_low, axis_high)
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
            stats = window_stats(raw, t0, t1)
            if stats:
                stat_lines.append(
                    f"{name}  min {_num(stats['min'])}   median {_num(stats['median'])}   max {_num(stats['max'])}"
                )
            del span
        self._draw_events(plot, left, top, right, bottom, t0, t1)
        if self.cursor_time is not None and t0 <= self.cursor_time <= t1:
            x = left + (self.cursor_time - t0) / (t1 - t0) * (right - left)
            plot.create_line(x, top, x, bottom, fill="#f4f7fb", dash=(3, 3))
        self._legend(legend)
        zoomed = "Zoomed. " if self.window else ""
        self.readout.configure(text=zoomed + "\n".join(readout[:6] + stat_lines[:4]))

    def _draw_events(self, plot, left, top, right, bottom, t0, t1) -> None:
        span = t1 - t0
        if span <= 0:
            return
        for index, (moment, text) in enumerate(event_marks(self.rows)):
            if moment < t0 or moment > t1:
                continue
            x = left + (moment - t0) / span * (right - left)
            plot.create_line(x, top, x, bottom, fill=WARN, dash=(5, 3))
            label = text if len(text) <= 18 else text[:17] + "…"
            plot.create_text(x + 4, top + 12 + (index % 4) * 14, text=label, fill=WARN, anchor="nw", font=(FONT, 8))

    def _legend(self, items: list[tuple[str, str, str]]) -> None:
        for child in self.legend.winfo_children():
            child.destroy()
        if not items:
            return
        heading = {"Overlay": "Overlay", "Dual axis": "Dual axis"}.get(self.view.get(), "vs time")
        tk.Label(self.legend, text=heading, bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left")
        for color, name, detail in items:
            swatch = tk.Canvas(self.legend, width=18, height=10, bg=BG, highlightthickness=0)
            swatch.create_line(0, 5, 18, 5, fill=color, width=3)
            swatch.pack(side="left", padx=(12, 4))
            tk.Label(self.legend, text=f"{name}   {detail}", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left")


def _size(plot: tk.Canvas) -> tuple[int, int]:
    width = plot.winfo_width()
    height = plot.winfo_height()
    if width < 20:
        width = int(plot.cget("width") or 800)
    if height < 20:
        height = int(plot.cget("height") or 460)
    return width, height


def _margins(width: int, height: int, dual: bool = False) -> tuple[int, int, int, int]:
    right_pad = 78 if dual else 18
    return 78, 16, max(width - right_pad, 90), max(height - 46, 40)


def _padded(low: float, high: float) -> tuple[float, float]:
    span = high - low
    pad = span * 0.08 if span else 1.0
    return low - pad, high + pad


def _draw_axes(plot, left, top, right, bottom, t0, t1, y_low, y_high, y_title: str, percent: bool) -> None:
    plot.create_text(18, (top + bottom) / 2, text=y_title, angle=90, fill=MUTED, font=(FONT, 8), anchor="center")
    plot.create_text((left + right) / 2, bottom + 32, text="Time", fill=MUTED, font=(FONT, 9))
    for step in range(5):
        fraction = step / 4
        y = bottom - fraction * (bottom - top)
        value = y_low + fraction * (y_high - y_low)
        label = f"{value:.0f}%" if percent else _num(value)
        plot.create_line(left, y, right, y, fill=GRID)
        plot.create_text(left - 8, y, text=label, fill=MUTED, anchor="e", font=(FONT, 8))
        x = left + fraction * (right - left)
        moment = t0 + fraction * (t1 - t0)
        plot.create_line(x, top, x, bottom, fill=GRID)
        plot.create_text(x, bottom + 14, text=_clock(moment), fill=TEXT, font=(FONT, 8))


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
