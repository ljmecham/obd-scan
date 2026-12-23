"""Dark dashboard for live OBD data, codes, and a multi-vehicle garage."""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from tkinter import filedialog, messagebox, simpledialog, ttk

from obd import garage, link
from obd.alerts import AlertChime, live_alert_keys, play_tone
from obd.catalog import catalog_pids, label_for
from obd.chart import ChartPage
from obd.console import ConsolePage
from obd.derived import DERIVED, alert_level, available_derived, derive
from obd.dipstick import format_target, temp_f_from_reading
from obd.dtcs import detail, explain, format_detail
from obd.health import analyze
from obd.gitlogs import GitLogError, push_logs
from obd.layout import ScrollRegion, gauge_columns
from obd.library import format_duration, format_stat, list_logs
from obd.livechart import LiveChart, LiveHistory
from obd.picker import GaugePicker
from obd.vin import decode_vin, offline_decode
from obd.presets import apply_preset, looks_like_liberty, preset_choices, starter_vehicle
from obd.session import SessionStats
from obd.link import (
    PIDS,
    PROTOCOL_OPTIONS,
    Reading,
    ScanError,
    channels_for,
    is_available,
    protocol_label,
    protocol_name,
    unknown_pids,
)
from obd.guided import GuidedTests
from obd.history import (
    append_entry,
    attach_freeze,
    code_counts,
    filter_entries,
    format_entries,
    format_entry,
    hit_code,
    load as load_history,
    make_entry,
    record_clear,
    seen_label,
)
from obd.journal import add_entry, build_timeline, delete_entry, load as load_journal, recent, update_entry
from obd.logbook import DriveLog, load_csv
from obd.packs import ACTIVE, activate, enabled_specs, load_packs
from obd.paths import logs_dir
from obd.ports import AUTO_PORT, list_serial_ports, probe_port, scan_adapters
from obd.report import drive_summary, load_log, report_stem, write_report
from obd.summary import format_summary
from obd.speed import RATE_CHOICES, rate_code, rate_label
from obd.tft import TFT_PID, catalog_entry as tft_catalog
from obd.theme import ACCENT, ACCENT_DIM, BAD, BG, CARD, FONT, MONO, MUTED, OK, PANEL, RAISED, TEXT, TRACK, WARN


class Gauge(tk.Frame):
    """Numeric card with a rolling sparkline and a thin range bar."""

    def __init__(self, master: tk.Widget):
        super().__init__(master, bg=CARD, highlightbackground=TRACK, highlightthickness=1, padx=12, pady=8)
        self.history: deque[tuple[float, float]] = deque(maxlen=240)
        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x")
        self.dot = tk.Canvas(head, width=10, height=10, bg=CARD, highlightthickness=0)
        self.dot.pack(side="left", pady=(4, 0))
        self.name = tk.Label(head, text="", bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w")
        self.name.pack(side="left", padx=(6, 0))
        values = tk.Frame(self, bg=CARD)
        values.pack(fill="x", pady=(6, 2))
        self.value = tk.Label(values, text="--", bg=CARD, fg=TEXT, font=(FONT, 20, "bold"), anchor="w")
        self.value.pack(side="left")
        self.unit = tk.Label(values, text="", bg=CARD, fg=MUTED, font=(FONT, 10), anchor="sw")
        self.unit.pack(side="left", padx=(6, 0), pady=(8, 0))
        self.spark = tk.Canvas(self, height=32, bg=CARD, highlightthickness=0)
        self.spark.pack(fill="x", pady=(4, 2))
        self.range = tk.Canvas(self, height=6, bg=CARD, highlightthickness=0)
        self.range.pack(fill="x")
        self.stats = tk.Label(self, text="", bg=CARD, fg=MUTED, font=(FONT, 8), anchor="w")
        self.stats.pack(fill="x", pady=(4, 0))
        self._level = ""

    def show(self, reading: Reading, level: str = "") -> None:
        self.name.configure(text=reading.label)
        number, unit = _split_value(reading.text)
        self.value.configure(text=number, fg={"": TEXT, "warn": WARN, "alert": BAD}.get(level, TEXT))
        self.unit.configure(text=unit)
        border = {"": TRACK, "warn": WARN, "alert": BAD}.get(level, TRACK)
        self.configure(highlightbackground=border)
        self._level = level
        now = time.monotonic()
        if reading.number is not None and reading.text not in ("--", "no data"):
            self.history.append((now, reading.number))
        self._draw_spark(now)
        self._draw_range(reading, level)
        dot = {"": OK, "warn": WARN, "alert": BAD}.get(level, MUTED)
        if reading.number is None:
            dot = MUTED
        self.dot.delete("all")
        self.dot.create_oval(1, 1, 9, 9, fill=dot, outline="")

    def show_stats(self, text: str) -> None:
        self.stats.configure(text=text or "")

    def _draw_spark(self, now: float) -> None:
        canvas = self.spark
        canvas.delete("all")
        width = max(canvas.winfo_width(), 180)
        height = 32
        window = [(moment, value) for moment, value in self.history if now - moment <= 60]
        if len(window) < 2:
            canvas.create_line(0, height - 2, width, height - 2, fill=TRACK)
            return
        low = min(item[1] for item in window)
        high = max(item[1] for item in window)
        span = high - low or 1.0
        start = window[0][0]
        elapsed = max(now - start, 1.0)
        color = {"": ACCENT, "warn": WARN, "alert": BAD}.get(self._level, ACCENT)
        coords = []
        for moment, value in window:
            x = (moment - start) / elapsed * (width - 2)
            y = (height - 4) - (value - low) / span * (height - 8)
            coords.extend((x, y))
        canvas.create_line(*coords, fill=color, width=2, smooth=True)

    def _draw_range(self, reading: Reading, level: str) -> None:
        canvas = self.range
        canvas.delete("all")
        width = max(canvas.winfo_width(), 180)
        canvas.create_rectangle(0, 1, width, 5, fill=TRACK, outline="")
        span = reading.high - reading.low
        if reading.number is None or span <= 0:
            return
        fraction = max(0.0, min(1.0, (reading.number - reading.low) / span))
        color = {"": ACCENT, "warn": WARN, "alert": BAD}.get(level, ACCENT)
        canvas.create_rectangle(0, 1, max(4, width * fraction), 5, fill=color, outline="")


def _while_engine_off(reading: Reading, rpm: float | None) -> Reading:
    """Chrysler modules often send zeros for sensors until the engine is running."""
    if rpm is None or rpm >= 1 or reading.number is None:
        return reading
    kind = PIDS.get(reading.pid, {}).get("kind")
    blank = False
    if kind == "trim" and reading.number <= -99:
        blank = True
    elif kind == "temp" and reading.number <= -39:
        blank = True
    elif reading.pid == "42" and reading.number < 1:
        blank = True
    if not blank:
        return reading
    return Reading(reading.pid, reading.label, "--", None, reading.low, reading.high)


def _split_value(text: str) -> tuple[str, str]:
    parts = (text or "--").split()
    if len(parts) <= 1:
        return text or "--", ""
    return parts[0], " ".join(parts[1:])


def _coerce_hits(value) -> list:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        return []
    return list(value)


def _normalize_report(report) -> dict:
    """Code report with the keys the screen expects, even when a field is missing."""
    if not isinstance(report, dict):
        report = {}
    mil = report.get("mil") or {}
    if not isinstance(mil, dict):
        mil = {"on": bool(getattr(mil, "on", False)), "count": getattr(mil, "count", 0) or 0}
    try:
        count = int(mil.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    return {
        "mil": {"on": bool(mil.get("on")), "count": count},
        "stored": _coerce_hits(report.get("stored")),
        "pending": _coerce_hits(report.get("pending")),
        "permanent": _coerce_hits(report.get("permanent")),
    }


def _freeze_is_possible(codes) -> bool:
    """Mode 02 has a snapshot only when a code is stored or the MIL is on.

    ``None`` means the code read failed, so the caller should still ask. Mode 02
    itself returns immediately when the module has no freeze DTC.
    """
    if not isinstance(codes, dict):
        return True
    report = _normalize_report(codes)
    return bool(report["stored"]) or bool(report["mil"]["on"])


def _tree_iid(raw) -> str:
    """Treeview ids cannot contain whitespace. Empty and duplicate ids get a suffix later."""
    text = str(raw or "").strip()
    cleaned = []
    for ch in text:
        if ch.isalnum() or ch in "-_":
            cleaned.append(ch)
        else:
            cleaned.append("-")
    token = "".join(cleaned).strip("-")
    return token or "row"


class App:
    def __init__(self) -> None:
        self.data = garage.load()
        self.link = link.Link()
        self.events: queue.Queue = queue.Queue()
        self.latest: dict[str, Reading] = {}
        self.drive: DriveLog | None = None
        self.recording = False
        self.connected = False
        self.unit_name = self.data.get("units", "us")
        self.live_thread: threading.Thread | None = None
        self.gauges: dict[str, Gauge] = {}
        self.codes = {"mil": {"on": False, "count": 0}, "stored": [], "pending": [], "permanent": []}
        self.ready_rows: list = []
        self.freeze_state: tuple = (None, [])
        self.monitor_rows: list = []
        self.speed_result: dict = {}
        self._gauge_cols = 0
        self.session = SessionStats()
        self.live_history = LiveHistory()
        self._hz_times: deque[float] = deque(maxlen=8)
        self._mark_tag = "Mark"
        self.packs = load_packs()
        self.archive_next = "scan"
        self.last_log_path = ""
        self._history_rows: dict[str, dict] = {}
        self._timeline_rows: dict[str, dict] = {}
        self._editing_repair = ""
        self._filling_codes = False
        self.root = tk.Tk()
        self.chime = AlertChime(player=lambda: play_tone(self.root))
        self.root.title("OBD Scan")
        self.root.geometry("1280x720")
        self.root.minsize(960, 600)
        self.root.configure(bg=BG)
        self._style_tree()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind_all("<KeyPress-space>", self._space_mark)
        self.root.after(120, self._drain)
        self.root.after(250, self.scan_ports)
        self.root.after(700, self.connect)

    def run(self) -> None:
        self.root.mainloop()

    def _style_tree(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Dark.Treeview",
            background=CARD,
            fieldbackground=CARD,
            foreground=TEXT,
            borderwidth=0,
            rowheight=26,
            font=("Segoe UI", 10),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=PANEL,
            foreground=MUTED,
            borderwidth=0,
            font=("Segoe UI", 10, "bold"),
        )
        style.map("Dark.Treeview", background=[("selected", ACCENT_DIM)], foreground=[("selected", TEXT)])
        style.configure(
            "Vertical.TScrollbar",
            background=RAISED,
            troughcolor=BG,
            borderwidth=0,
            arrowsize=12,
            relief="flat",
        )
        style.configure(
            "TCombobox",
            fieldbackground=CARD,
            background=RAISED,
            foreground=TEXT,
            arrowcolor=TEXT,
            borderwidth=0,
            padding=4,
        )
        style.map("TCombobox", fieldbackground=[("readonly", CARD)], foreground=[("readonly", TEXT)])

    def _build(self) -> None:
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        side = tk.Frame(body, bg=PANEL, width=248, highlightbackground=TRACK, highlightthickness=1)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Label(side, text="GARAGE", bg=PANEL, fg=MUTED, font=(FONT, 9, "bold")).pack(anchor="w", padx=14, pady=(16, 6))
        self.vehicle_list = tk.Listbox(
            side, height=4, bg=CARD, fg=TEXT, selectbackground=ACCENT_DIM, selectforeground=TEXT,
            highlightthickness=1, highlightbackground=TRACK, activestyle="none", font=(FONT, 11), bd=0,
        )
        self.vehicle_list.pack(fill="x", padx=12, pady=4)
        self.vehicle_list.bind("<<ListboxSelect>>", self._select_vehicle)
        row = tk.Frame(side, bg=PANEL)
        row.pack(fill="x", padx=12, pady=6)
        self._button(row, "Add", self.add_vehicle).pack(side="left")
        self._button(row, "Rename", self.rename_vehicle).pack(side="left", padx=6)
        self._button(row, "Remove", self.remove_vehicle).pack(side="left")
        preset_row = tk.Frame(side, bg=PANEL)
        preset_row.pack(fill="x", padx=12, pady=(0, 6))
        self.preset_var = tk.StringVar(value="Add a starter profile")
        preset_box = ttk.Combobox(
            preset_row, textvariable=self.preset_var, width=22, state="readonly",
            values=["Add a starter profile", *[name for _key, name in preset_choices()]],
        )
        preset_box.pack(side="left", fill="x", expand=True)
        preset_box.bind("<<ComboboxSelected>>", self._apply_preset_choice)

        tk.Label(side, text="UNITS", bg=PANEL, fg=MUTED, font=(FONT, 9, "bold")).pack(anchor="w", padx=14, pady=(10, 4))
        self.units = tk.StringVar(value=self.data.get("units", "us"))
        unit_row = tk.Frame(side, bg=PANEL)
        unit_row.pack(anchor="w", padx=14)
        for value, label in (("us", "mph / °F"), ("metric", "km/h / °C")):
            tk.Radiobutton(
                unit_row, text=label, variable=self.units, value=value, command=self._save_units,
                bg=PANEL, fg=TEXT, selectcolor=CARD, activebackground=PANEL, activeforeground=TEXT,
                font=(FONT, 10),
            ).pack(anchor="w")

        tk.Label(side, text="ENGINE SIZE (L)", bg=PANEL, fg=MUTED, font=(FONT, 9, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
        self.displacement = tk.StringVar(value=str(self._selected().get("displacement_l") or ""))
        displacement = tk.Entry(
            side, textvariable=self.displacement, bg=CARD, fg=TEXT, insertbackground=TEXT,
            bd=0, font=(FONT, 10), highlightthickness=1, highlightbackground=TRACK,
        )
        displacement.pack(fill="x", padx=14)
        displacement.bind("<FocusOut>", lambda _event: self._save_displacement())

        bottom = tk.Frame(side, bg=PANEL)
        bottom.pack(side="bottom", fill="x", padx=12, pady=(0, 10))
        self._button(bottom, "Save notes", self._save_notes).pack(anchor="w", pady=(0, 6))
        self._button(bottom, "Custom PIDs", self.choose_packs).pack(anchor="w")
        tk.Label(side, text="NOTES", bg=PANEL, fg=MUTED, font=(FONT, 9, "bold")).pack(anchor="w", padx=14, pady=(10, 4))
        self.notes = tk.Text(
            side, height=4, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=(FONT, 10), wrap="word",
            highlightthickness=1, highlightbackground=TRACK,
        )
        self.notes.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.notes.bind("<FocusOut>", lambda _event: self._save_notes())

        main = tk.Frame(body, bg=BG)
        main.pack(side="left", fill="both", expand=True)

        header = tk.Frame(main, bg=PANEL, highlightbackground=TRACK, highlightthickness=1)
        header.pack(fill="x", padx=12, pady=(10, 0))
        title_row = tk.Frame(header, bg=PANEL)
        title_row.pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(title_row, text="OBD Scan", bg=PANEL, fg=TEXT, font=(FONT, 15, "bold")).pack(side="left")
        self.pill = tk.Label(
            title_row, text="Disconnected", bg=RAISED, fg=MUTED, font=(FONT, 9, "bold"), padx=10, pady=3,
        )
        self.pill.pack(side="left", padx=(12, 6))
        self.protocol_badge = tk.Label(title_row, text="", bg=PANEL, fg=ACCENT, font=(FONT, 9, "bold"))
        self.protocol_badge.pack(side="left", padx=(4, 6))
        self.hz_label = tk.Label(title_row, text="", bg=PANEL, fg=MUTED, font=(FONT, 9))
        self.hz_label.pack(side="left")
        self.sound_state = tk.Label(title_row, text="", bg=PANEL, fg=MUTED, font=(FONT, 9, "bold"))
        self.sound_state.pack(side="right")

        bar = tk.Frame(header, bg=PANEL)
        bar.pack(fill="x", padx=12, pady=(2, 8))
        self.port = tk.StringVar(value=self.data.get("port", "COM3"))
        self.port_box = ttk.Combobox(bar, textvariable=self.port, width=28, state="readonly")
        self.port_box.pack(side="left")
        self._button(bar, "Scan ports", self.scan_ports).pack(side="left", padx=8)
        tk.Label(bar, text="Protocol", bg=PANEL, fg=MUTED, font=(FONT, 10)).pack(side="left", padx=(4, 4))
        self.protocol = tk.StringVar(value=protocol_label(self._selected().get("protocol", "")))
        self.protocol_box = ttk.Combobox(
            bar, textvariable=self.protocol, width=20, state="readonly",
            values=[label for _code, label in PROTOCOL_OPTIONS],
        )
        self.protocol_box.pack(side="left")
        self.protocol_box.bind("<<ComboboxSelected>>", self._save_protocol)
        self.connect_button = self._button(bar, "Connect", self.connect, "primary")
        self.connect_button.pack(side="left", padx=(8, 0))
        self._button(bar, "Disconnect", self.disconnect).pack(side="left", padx=8)
        self._button(bar, "Reconnect", self.reconnect).pack(side="left", padx=(0, 8))
        self.speed_button = self._button(bar, "Speed check", self.speed_check, "primary")
        self.speed_button.pack(side="left")

        self.alert = tk.Label(main, text="", bg=BG, fg=BAD, font=(FONT, 13, "bold"), anchor="w")
        self.alert.pack(fill="x", padx=16, pady=(8, 0))
        self.status = tk.Label(main, text="Choose a cable and connect.", bg=BG, fg=MUTED, font=(FONT, 10), anchor="w")
        self.status.pack(fill="x", padx=16, pady=(2, 6))

        tabs = tk.Frame(main, bg=BG)
        tabs.pack(fill="x", padx=16, pady=(0, 2))
        self.tab_buttons = {}
        self.pages = {}
        for name in ("Dashboard", "Live", "Codes", "Readiness", "Freeze frame", "Monitors", "Vehicle", "Charts", "Logs", "Journal", "Console"):
            button = tk.Button(
                tabs, text=name, command=lambda n=name: self.show_tab(n),
                bg=BG, fg=MUTED, activebackground=ACCENT_DIM, activeforeground=TEXT,
                bd=0, padx=12, pady=7, font=(FONT, 10),
                highlightthickness=0,
            )
            button.pack(side="left", padx=(0, 4))
            self.tab_buttons[name] = button
            page = tk.Frame(main, bg=BG)
            self.pages[name] = page
        self._build_dashboard(self.pages["Dashboard"])
        self.live_chart = LiveChart(self.pages["Live"], self.live_history)
        self.live_chart.pack(fill="both", expand=True)
        self._build_codes(self.pages["Codes"])
        self._build_readiness(self.pages["Readiness"])
        self._build_freeze(self.pages["Freeze frame"])
        self._build_monitors(self.pages["Monitors"])
        self._build_vehicle(self.pages["Vehicle"])
        self._build_journal(self.pages["Journal"])
        self._build_logs(self.pages["Logs"])
        self.console = ConsolePage(self.pages["Console"], self._button, self._send_console)
        self.charts = ChartPage(
            self.pages["Charts"], self._button,
            on_analyze=self._analyze_loaded, on_export=self._export_loaded, on_copy=self.copy_summary,
        )
        self.show_tab("Dashboard")
        self._show_sound_state()
        self.refresh_ports()
        self.refresh_vehicles()
        self._load_vehicle_units()

    def _build_dashboard(self, page: tk.Frame) -> None:
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=(4, 0))
        self._button(tools, "Choose gauges", self.choose_gauges).pack(side="left")
        self._button(tools, "Guided tests", self.open_guided, "primary").pack(side="left", padx=(8, 0))
        self._button(tools, "Copy summary", self.copy_summary).pack(side="left", padx=(8, 0))
        self.sound_var = tk.BooleanVar(value=bool(self.data.get("sound_alerts")))
        tk.Checkbutton(
            tools, text="Sound alerts", variable=self.sound_var, command=self._save_sound,
            bg=BG, fg=TEXT, selectcolor=CARD, activebackground=BG, activeforeground=TEXT,
            font=(FONT, 10),
        ).pack(side="left", padx=(16, 0))
        self.engine_note = tk.Label(tools, text="", bg=BG, fg=WARN, font=("Segoe UI", 10))
        self.engine_note.pack(side="left", padx=12)

        log_bar = tk.Frame(page, bg=BG)
        log_bar.pack(fill="x", padx=16, pady=(4, 0))
        self.start_button = self._button(log_bar, "Start recording", self._start_record, "success")
        self.start_button.pack(side="left")
        self.stop_button = self._button(log_bar, "Stop recording", self._stop_record, "danger")
        self.stop_button.pack(side="left", padx=8)
        self.stop_button.configure(state="disabled")
        self.mark_button = self._button(log_bar, "Mark event", self._mark_default, "primary")
        self.mark_button.pack(side="left", padx=(4, 0))
        for tag in ("Idle", "WOT", "Stumble", "Hot crank", "Note"):
            self._button(log_bar, tag, lambda t=tag: self._mark_event(t)).pack(side="left", padx=(6, 0))

        rate_row = tk.Frame(page, bg=BG)
        rate_row.pack(fill="x", padx=16, pady=(4, 0))
        tk.Label(rate_row, text="Log every", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left")
        self.rate_var = tk.StringVar(value=rate_label(self._selected().get("sample_hz") or "1"))
        rate_box = ttk.Combobox(
            rate_row, textvariable=self.rate_var, width=16, state="readonly",
            values=tuple(label for _code, _seconds, label in RATE_CHOICES),
        )
        rate_box.pack(side="left", padx=(6, 8))
        rate_box.bind("<<ComboboxSelected>>", lambda _e: self._save_rate())
        self.apply_button = self._button(rate_row, "Apply recommended", self.apply_recommended, "primary")
        self.apply_button.pack(side="left")
        self.apply_button.configure(state="disabled")
        self._button(rate_row, "Chart last", self._chart_last).pack(side="left", padx=(10, 0))
        self._button(rate_row, "Export report", self.export_report).pack(side="left", padx=6)
        self._button(rate_row, "Logs", self._open_logs).pack(side="left")
        self.speed_label = tk.Label(page, text="", bg=BG, fg=MUTED, font=(FONT, 9), anchor="w")
        self.speed_label.pack(fill="x", padx=16, pady=(2, 0))
        self.log_label = tk.Label(
            page, text="Not recording. Space marks an event while recording.",
            bg=BG, fg=MUTED, font=(FONT, 9), justify="left", anchor="w",
        )
        self.log_label.pack(fill="x", padx=16, pady=(2, 0))

        self.tft_helper = tk.Label(
            page, text="", bg=BG, fg=ACCENT, font=(FONT, 10), anchor="w", justify="left", wraplength=980,
        )
        self.tft_helper.pack(fill="x", padx=16, pady=(4, 0))
        self.session_label = tk.Label(page, text="", bg=BG, fg=MUTED, font=(FONT, 9), anchor="w")
        self.session_label.pack(fill="x", padx=16, pady=(0, 0))

        self.dash_region = ScrollRegion(page, bg=BG, stretch=True, on_resize=self._dash_resized)
        self.dash_region.frame.pack(fill="both", expand=True, padx=(16, 8), pady=8)
        self.dash_canvas = self.dash_region.canvas
        self.gauge_host = self.dash_region.inner
        self.dash_window = self.dash_region.window
        self.root.bind_all("<MouseWheel>", self._wheel)
        self.root.bind_all("<Button-4>", self._wheel)
        self.root.bind_all("<Button-5>", self._wheel)

    def _build_codes(self, page: tk.Frame) -> None:
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=(8, 4))
        self._button(tools, "Read codes", self.read_codes).pack(side="left")
        self._button(tools, "Clear codes", self.clear_codes, "danger").pack(side="left", padx=8)
        self._button(tools, "Copy summary", self.copy_summary).pack(side="left")
        self._button(tools, "Latest scan", self._show_latest_codes).pack(side="left", padx=8)
        upper = tk.Frame(page, bg=BG)
        upper.pack(fill="both", expand=True, padx=16)
        left = tk.Frame(upper, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        self.code_tree = self._tree(left, ("code", "where", "seen"), ("Code", "Where", "History"))
        self.code_tree.pack(fill="both", expand=True)
        self.code_tree.tag_configure("repeat", foreground=WARN)
        self.code_tree.bind("<<TreeviewSelect>>", self._code_selected)
        right = tk.Frame(upper, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self.detail_text = self._text(right)
        self.detail_text.pack(fill="both", expand=True)
        hist = tk.Frame(page, bg=BG)
        hist.pack(fill="x", padx=16, pady=(6, 8))
        bar = tk.Frame(hist, bg=BG)
        bar.pack(fill="x", pady=(0, 4))
        tk.Label(bar, text="CODE HISTORY", bg=BG, fg=MUTED, font=(FONT, 9, "bold")).pack(side="left")
        self.history_filter = ttk.Combobox(bar, width=22, state="readonly")
        self.history_filter.pack(side="left", padx=8)
        self.history_filter.bind("<<ComboboxSelected>>", lambda _e: self._refresh_history())
        self._button(bar, "Copy entry", self._copy_history).pack(side="left")
        self._button(bar, "Export", self._export_history).pack(side="left", padx=6)
        self.history_tree = self._tree(hist, ("when", "event", "vehicle", "codes"), ("When", "Event", "Vehicle", "Codes"))
        self.history_tree.configure(height=5)
        self.history_tree.pack(fill="x")
        self.history_tree.tag_configure("repeat", foreground=WARN)
        self.history_tree.bind("<<TreeviewSelect>>", self._history_selected)

    def _build_journal(self, page: tk.Frame) -> None:
        form = tk.Frame(page, bg=BG)
        form.pack(fill="x", padx=16, pady=(8, 0))
        tk.Label(form, text="Date", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left")
        self.repair_date = tk.StringVar(value=time.strftime("%Y-%m-%d"))
        tk.Entry(
            form, textvariable=self.repair_date, width=12, bg=CARD, fg=TEXT, insertbackground=TEXT,
            bd=0, font=(FONT, 10), highlightthickness=1, highlightbackground=TRACK,
        ).pack(side="left", padx=(4, 10))
        tk.Label(form, text="Mileage", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left")
        self.repair_miles = tk.StringVar()
        tk.Entry(
            form, textvariable=self.repair_miles, width=10, bg=CARD, fg=TEXT, insertbackground=TEXT,
            bd=0, font=(FONT, 10), highlightthickness=1, highlightbackground=TRACK,
        ).pack(side="left", padx=(4, 10))
        tk.Label(form, text="Title", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left")
        self.repair_title = tk.StringVar()
        tk.Entry(
            form, textvariable=self.repair_title, width=36, bg=CARD, fg=TEXT, insertbackground=TEXT,
            bd=0, font=(FONT, 10), highlightthickness=1, highlightbackground=TRACK,
        ).pack(side="left", padx=(4, 0), fill="x", expand=True)
        tk.Label(
            page, text="Examples: Replaced PCV valve, Oil change, Replaced HPFP and cam follower.",
            bg=BG, fg=MUTED, font=(FONT, 9), anchor="w",
        ).pack(fill="x", padx=16, pady=(4, 0))
        self.repair_notes = tk.Text(
            page, height=3, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=(FONT, 10), wrap="word",
            highlightthickness=1, highlightbackground=TRACK,
        )
        self.repair_notes.pack(fill="x", padx=16, pady=(4, 0))
        actions = tk.Frame(page, bg=BG)
        actions.pack(fill="x", padx=16, pady=6)
        self._button(actions, "Add repair", self._add_repair, "primary").pack(side="left")
        self._button(actions, "Update", self._update_repair).pack(side="left", padx=6)
        self._button(actions, "Delete", self._delete_repair, "danger").pack(side="left")
        tk.Label(page, text="TIMELINE", bg=BG, fg=MUTED, font=(FONT, 9, "bold")).pack(anchor="w", padx=16)
        self.timeline = self._tree(page, ("when", "kind", "title", "change"), ("When", "Kind", "What happened", "After the repair"))
        self.timeline.pack(fill="both", expand=True, padx=16, pady=(2, 4))
        self.timeline.bind("<<TreeviewSelect>>", self._timeline_selected)
        self.timeline_detail = self._text(page)
        self.timeline_detail.configure(height=6)
        self.timeline_detail.pack(fill="x", padx=16, pady=(0, 10))

    def _build_readiness(self, page: tk.Frame) -> None:
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=8)
        self._button(tools, "Read monitors", self.read_readiness).pack(side="left")
        self.ready_tree = self._tree(page, ("monitor", "since", "cycle"), ("Monitor", "Since codes cleared", "This drive cycle"))
        self.ready_tree.pack(fill="both", expand=True, padx=16, pady=(0, 12))

    def _build_freeze(self, page: tk.Frame) -> None:
        self.freeze_text = self._text(page)
        self.freeze_text.pack(fill="both", expand=True, padx=16, pady=12)

    def _build_monitors(self, page: tk.Frame) -> None:
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=8)
        self._button(tools, "Read on-board tests", self.read_monitors).pack(side="left")
        tk.Label(
            tools, text="Shown only when the computer uses the standard test layout.",
            bg=BG, fg=MUTED, font=("Segoe UI", 10),
        ).pack(side="left", padx=10)
        self.monitor_tree = self._tree(
            page,
            ("monitor", "test", "value", "minimum", "maximum", "result"),
            ("Monitor", "Test", "Value", "Minimum", "Maximum", "Result"),
        )
        self.monitor_tree.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self.monitor_tree.tag_configure("bad", foreground=BAD)
        self.monitor_tree.tag_configure("good", foreground=OK)

    def _build_vehicle(self, page: tk.Frame) -> None:
        self.vehicle_text = self._text(page)
        self.vehicle_text.pack(fill="both", expand=True, padx=16, pady=12)

    def _build_logs(self, page: tk.Frame) -> None:
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=(8, 4))
        row = tk.Frame(tools, bg=BG)
        row.pack(fill="x")
        self._button(row, "Refresh", self._refresh_logs).pack(side="left")
        self._button(row, "Open chart", self._chart_selected_log, "primary").pack(side="left", padx=8)
        self._button(row, "Open file", self._open_selected_log).pack(side="left")
        self._button(row, "Open folder", self._open_logs).pack(side="left", padx=8)
        self._button(row, "Push logs to GitHub", self._push_logs, "primary").pack(side="left")
        filters = tk.Frame(tools, bg=BG)
        filters.pack(fill="x", pady=(6, 0))
        tk.Label(filters, text="Vehicle", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left", padx=(0, 4))
        self.log_filter = ttk.Combobox(filters, width=24, state="readonly")
        self.log_filter.pack(side="left")
        self.log_filter.bind("<<ComboboxSelected>>", lambda _e: self._refresh_logs())
        tk.Label(filters, text="Push note", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left", padx=(12, 4))
        self.log_note = tk.StringVar()
        tk.Entry(
            filters, textvariable=self.log_note, bg=CARD, fg=TEXT, insertbackground=TEXT,
            bd=0, font=(FONT, 10), highlightthickness=1, highlightbackground=TRACK, width=28,
        ).pack(side="left", fill="x", expand=True, ipady=3)
        tk.Label(
            page,
            text="Stats are min/avg/max. Logs stay on this laptop. Push copies the selected rows to the drive-logs branch so main stays clean for the updater.",
            bg=BG, fg=MUTED, font=(FONT, 9), anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 4))
        holder = tk.Frame(page, bg=BG)
        holder.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        self.log_tree = self._tree(
            holder,
            ("when", "vehicle", "duration", "samples", "coolant", "tft", "rpm", "battery"),
            ("When", "Vehicle", "Time", "Samples", "Coolant", "TFT", "RPM", "Battery"),
        )
        widths = {
            "when": 138, "vehicle": 210, "duration": 64, "samples": 68,
            "coolant": 92, "tft": 92, "rpm": 108, "battery": 100,
        }
        for column, width in widths.items():
            self.log_tree.column(column, width=width, minwidth=56, stretch=(column == "vehicle"), anchor="w")
            self.log_tree.heading(column, anchor="w")
        scroll_y = ttk.Scrollbar(holder, orient="vertical", command=self.log_tree.yview)
        scroll_x = ttk.Scrollbar(holder, orient="horizontal", command=self.log_tree.xview)
        self.log_tree.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        self.log_tree.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        self.log_tree.bind("<Double-1>", lambda _e: self._chart_selected_log())
        self._log_rows: dict[str, dict] = {}

    def _text(self, page: tk.Frame) -> tk.Text:
        widget = tk.Text(page, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=("Consolas", 11), wrap="word", padx=12, pady=10)
        return widget

    def _tree(self, page: tk.Frame, columns: tuple[str, ...], headings: tuple[str, ...]) -> ttk.Treeview:
        tree = ttk.Treeview(page, columns=columns, show="headings", style="Dark.Treeview")
        for column, heading in zip(columns, headings):
            tree.heading(column, text=heading)
            tree.column(column, width=160, anchor="w")
        return tree

    def _button(self, parent: tk.Widget, text: str, command, role: str = "secondary") -> tk.Button:
        colors = {
            # Dark slate on the bright accent. White on this blue washes out.
            "primary": (ACCENT, "#0b1220", "#5b92ea"),
            "secondary": (RAISED, TEXT, "#34506f"),
            "danger": ("#6e2c32", TEXT, "#8a3a42"),
            "success": ("#1d6b45", TEXT, "#2e8b5a"),
        }
        bg, fg, active = colors.get(role, colors["secondary"])
        return tk.Button(
            parent, text=text, command=command, bg=bg, fg=fg, activebackground=active,
            activeforeground=fg, disabledforeground=fg, bd=0, padx=12, pady=6,
            font=(FONT, 10), highlightthickness=0, cursor="hand2",
        )

    def show_tab(self, name: str) -> None:
        for key, page in self.pages.items():
            if key == name:
                page.pack(fill="both", expand=True)
                self.tab_buttons[key].configure(fg=TEXT, bg=ACCENT_DIM)
            else:
                page.pack_forget()
                self.tab_buttons[key].configure(fg=MUTED, bg=BG)
        if name == "Live":
            self._refresh_live_chart()
        if name == "Dashboard":
            self._refresh_tft_helper()
        if name == "Logs":
            self._refresh_logs()

    def _wheel(self, event) -> None:
        if self.pages["Charts"].winfo_ismapped():
            return
        widget = event.widget
        try:
            if str(widget).startswith(str(self.root)) and self.pages["Dashboard"].winfo_ismapped():
                from obd.layout import wheel_steps

                steps = wheel_steps(event)
                if steps:
                    self.dash_canvas.yview_scroll(-steps, "units")
        except tk.TclError:
            return

    def refresh_ports(self) -> None:
        ports = list_serial_ports()
        labels = [AUTO_PORT] + [label for _device, label in ports]
        self.port_map = {AUTO_PORT: AUTO_PORT}
        for device, label in ports:
            self.port_map[label] = device
        self.port_box["values"] = labels
        current = self.port.get()
        if current not in labels:
            preferred = next(
                (label for label in labels if "COM3" in label or "USB SERIAL" in label.upper() or "FTDI" in label.upper()),
                AUTO_PORT,
            )
            self.port.set(preferred)

    def scan_ports(self) -> None:
        self.status.configure(text="Scanning serial ports for an ELM327...")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self) -> None:
        ports = list_serial_ports()
        found = scan_adapters(ports, probe_port)
        self.events.put(("ports", (ports, found)))

    def _apply_ports(self, _ports, found: list) -> None:
        self.refresh_ports()
        if not found:
            self.status.configure(text="No ELM327 answered ATI. Choose the COM port yourself, or plug the cable in and scan again.")
            return
        if self.port.get() in ("", AUTO_PORT):
            self.port.set(found[0]["label"])
        names = ", ".join(f"{item['label']} ({item['identity']})" for item in found)
        self.status.configure(text=f"Adapter found: {names}")

    def refresh_vehicles(self) -> None:
        self.vehicle_list.delete(0, "end")
        active_index = 0
        for index, item in enumerate(self.data["vehicles"]):
            self.vehicle_list.insert("end", item["name"])
            if item["id"] == self.data.get("active"):
                active_index = index
        self.vehicle_list.selection_clear(0, "end")
        self.vehicle_list.selection_set(active_index)
        self.vehicle_list.activate(active_index)
        self._load_notes()
        self._load_protocol()
        if hasattr(self, "displacement"):
            self.displacement.set(str(self._selected().get("displacement_l") or ""))
        if hasattr(self, "rate_var"):
            self.rate_var.set(rate_label(self._selected().get("sample_hz") or "1"))
        self._refresh_history_filter()
        self._refresh_history()
        self._refresh_journal()

    def _selected(self) -> dict:
        return garage.active(self.data)

    def _select_vehicle(self, _event=None) -> None:
        selection = self.vehicle_list.curselection()
        if not selection:
            return
        self._save_notes()
        self.data["active"] = self.data["vehicles"][selection[0]]["id"]
        garage.save(self.data)
        self._load_notes()
        self._load_protocol()
        self._load_vehicle_units()
        self.displacement.set(str(self._selected().get("displacement_l") or ""))
        if hasattr(self, "rate_var"):
            self.rate_var.set(rate_label(self._selected().get("sample_hz") or "1"))
        self._refresh_history_filter()
        self._refresh_history()
        self._refresh_journal()
        self._rebuild_gauges()
        self._refresh_tft_helper()

    def _load_notes(self) -> None:
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", self._selected().get("notes", ""))

    def _save_notes(self) -> None:
        self._selected()["notes"] = self.notes.get("1.0", "end").strip()
        garage.save(self.data)

    def _load_vehicle_units(self) -> None:
        chosen = self._selected().get("units") or self.data.get("units") or "us"
        if chosen not in ("us", "metric"):
            chosen = "us"
        self.unit_name = chosen
        if hasattr(self, "units"):
            self.units.set(chosen)

    def _save_units(self) -> None:
        self.unit_name = self.units.get()
        self.data["units"] = self.unit_name
        self._selected()["units"] = self.unit_name
        garage.save(self.data)
        self.latest.clear()

    def add_vehicle(self) -> None:
        name = simpledialog.askstring("Add vehicle", "Name this vehicle", parent=self.root)
        if not name:
            return
        garage.add_vehicle(self.data, name)
        self.refresh_vehicles()

    def rename_vehicle(self) -> None:
        item = self._selected()
        name = simpledialog.askstring("Rename", "Vehicle name", initialvalue=item["name"], parent=self.root)
        if not name:
            return
        item["name"] = name.strip()
        garage.save(self.data)
        self.refresh_vehicles()

    def remove_vehicle(self) -> None:
        item = self._selected()
        if not messagebox.askyesno("Remove vehicle", f"Remove {item['name']} from the garage?"):
            return
        garage.remove_vehicle(self.data, item["id"])
        self.data = garage.load()
        self.refresh_vehicles()

    def reconnect(self) -> None:
        if self.connected or (self.live_thread and self.live_thread.is_alive()):
            self.disconnect()
        self.connect()

    def connect(self) -> None:
        if self.connected:
            return
        label = self.port.get()
        port = self.port_map.get(label, label.split()[0] if label else "")
        if not port:
            self.status.configure(text="Plug in the OBDLink, then press Refresh.")
            return
        self.data["port"] = label
        garage.save(self.data)
        self.connect_button.configure(state="disabled")
        self._set_pill("connecting")
        self.status.configure(text="Searching for the vehicle. Older cars can take a little longer...")
        prefer = self._preferred_protocol()
        system = self.units.get()
        threading.Thread(target=self._connect_worker, args=(port, prefer, system), daemon=True).start()

    def _preferred_protocol(self) -> str:
        vehicle = self._selected()
        return vehicle.get("protocol") or vehicle.get("detected_protocol") or ""

    def _load_protocol(self) -> None:
        if not hasattr(self, "protocol"):
            return
        self.protocol.set(protocol_label(self._selected().get("protocol", "")))

    def _save_protocol(self, _event=None) -> None:
        label = self.protocol.get()
        code = next((item for item, name in PROTOCOL_OPTIONS if name == label), "")
        self._selected()["protocol"] = code
        garage.save(self.data)

    def _connect_worker(self, port: str, prefer: str, system: str) -> None:
        try:
            if port == AUTO_PORT:
                found = scan_adapters(list_serial_ports(), probe_port)
                if not found:
                    self.events.put(("connect-error", "No ELM327 answered. Plug in the cable, press Scan ports, or choose the COM port yourself."))
                    return
                port = found[0]["device"]
                self.events.put(("status", f"Using {found[0]['label']} ({found[0]['identity']})."))
            self.link.open(port)
            facts = self.link.initialize(
                prefer,
                on_status=lambda message: self.events.put(("status", message)),
            )
            decoded = offline_decode(facts.vin) if facts.vin else {}
            _vehicle, note = garage.adopt_or_create(
                self.data, facts.vin, facts.protocol_id, facts.supported, decoded,
            )
            self._identity_note = note
            if facts.vin:
                threading.Thread(target=self._enrich_vin, args=(facts.vin,), daemon=True).start()
            # A VIN or fingerprint that belongs to another saved car must not
            # rewrite that car's gauge list.
            if note not in ("vin-mismatch", "fingerprint-mismatch"):
                garage.assign_dashboard(self._selected(), facts.supported)
            self.link.custom_specs = enabled_specs(self._selected(), self.packs)
            activate(self.link.custom_specs)
            self.events.put(("status", "Looking for transmission fluid temperature..."))
            self.link.probe_tft(facts.protocol_id, facts.vin)
            garage.save(self.data)
            if note == "switched":
                self.events.put(("garage-switch", self._selected().get("name", "")))
            elif note == "created":
                self.events.put(("garage-switch", self._selected().get("name", "")))
                self.events.put(("status", f"Saved a new profile for {self._selected().get('name')}."))
            elif note == "identified":
                self.events.put(("garage-switch", self._selected().get("name", "")))
            elif note == "vin-mismatch":
                self.events.put(("status", "This VIN belongs to a different saved vehicle. That profile was left as it is."))
            elif note == "fingerprint-mismatch":
                self.events.put(("status", "This bus does not match the selected vehicle. Its saved settings were left alone."))
            self.events.put(("facts", facts))
            # Gauges and recording start as soon as the bus is up. Mode 03,
            # Mode 01 PID 01, and Mode 02 must not hold the screen on Connecting.
            self.events.put(("connected", port))
            self._start_live()
            codes = None
            try:
                codes = self.link.read_codes()
                self.events.put(("codes", codes))
            except ScanError as exc:
                self.events.put(("status", f"Connected. Trouble codes were not read. {exc}"))
            try:
                self.events.put(("ready", self.link.read_readiness()))
            except ScanError:
                pass
            # No stored code and the MIL is off: a 2001 PCM has no freeze frame.
            # read_freeze() also returns immediately when 020200 is empty.
            if _freeze_is_possible(codes):
                try:
                    self.events.put(("freeze", self.link.read_freeze(system)))
                except ScanError:
                    pass
        except ScanError as exc:
            self.link.close()
            self.events.put(("connect-error", str(exc)))
        except Exception as exc:
            self.link.close()
            self.events.put(("connect-error", f"Unexpected error: {exc}"))

    def _start_live(self) -> None:
        if self.live_thread and self.live_thread.is_alive():
            return
        self.link.stop.clear()

        def run() -> None:
            self.link.live(
                self._poll_pids,
                lambda: self.unit_name,
                lambda batch: self.events.put(("live", batch)),
                lambda msg: self.events.put(("link-lost", msg)),
                lambda msg: self.events.put(("wait", msg)),
                period=lambda: rate_code(self.rate_var.get()),
                on_sample=lambda batch: self.events.put(("sample", batch)),
            )

        self.live_thread = threading.Thread(target=run, daemon=True)
        self.live_thread.start()

    def disconnect(self) -> None:
        self.link.stop.set()
        if self.live_thread and self.live_thread.is_alive():
            self.live_thread.join(timeout=3)
        self.live_thread = None
        self.link.close()
        self.link = link.Link()
        self.connected = False
        self.session.clear()
        self.live_history.clear()
        self._finish_log()
        if hasattr(self, "tft_helper"):
            self.tft_helper.configure(text="")
        self.connect_button.configure(state="normal")
        self.status.configure(text="Disconnected.")
        self._set_pill("disconnected")
        self.engine_note.configure(text="")

    def read_codes(self) -> None:
        if not self.connected:
            return
        threading.Thread(target=self._codes_worker, daemon=True).start()

    def _codes_worker(self) -> None:
        try:
            codes = self.link.read_codes()
            self.events.put(("codes", codes))
            try:
                self.events.put(("ready", self.link.read_readiness()))
            except ScanError:
                pass
            if _freeze_is_possible(codes):
                try:
                    self.events.put(("freeze", self.link.read_freeze(self.unit_name)))
                except ScanError:
                    pass
        except ScanError as exc:
            self.events.put(("error", str(exc)))

    def read_readiness(self) -> None:
        self.read_codes()

    def read_monitors(self) -> None:
        if not self.connected:
            return
        self.status.configure(text="Reading on-board tests. Live gauges pause for a few seconds.")

        def run() -> None:
            try:
                rows = self.link.read_monitors()
                self.events.put(("monitors", rows))
            except ScanError as exc:
                self.events.put(("error", str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def clear_codes(self) -> None:
        if not self.connected:
            return
        name = self._selected()["name"]
        if not messagebox.askyesno(
            "Clear codes",
            f"Clear stored and pending codes on {name}?\n\nA pre-clear snapshot is saved in Code history first. "
            "The freeze frame is erased with the codes. "
            "A permanent code stays until the car completes that monitor and it passes.",
        ):
            return
        vehicle = dict(self._selected())
        latest = dict(self.latest)
        system = self.unit_name
        protocol = self.link.facts.protocol or vehicle.get("detected_protocol") or ""
        previous_freeze = self.freeze_state

        def run() -> None:
            try:
                codes = self.link.read_codes()
                if _freeze_is_possible(codes):
                    try:
                        freeze_code, freeze = self.link.read_freeze(system)
                    except ScanError:
                        freeze_code, freeze = previous_freeze
                else:
                    freeze_code, freeze = (None, [])
                before = make_entry(
                    event="pre-clear", vehicle=vehicle, vin=vehicle.get("vin") or self.link.facts.vin,
                    protocol=protocol, codes=codes, freeze_code=freeze_code or "", freeze=freeze, latest=latest,
                )

                def finish():
                    self.link.clear_codes()
                    after_codes = self.link.read_codes()
                    return make_entry(
                        event="cleared", vehicle=vehicle, vin=before["vin"], protocol=protocol,
                        codes=after_codes, freeze_code="", freeze=[], latest=latest,
                    )

                _pre, _done = record_clear(before, finish)
                after_codes = {
                    "mil": _done.get("mil") or {"on": False, "count": 0},
                    "stored": _done.get("stored") or [],
                    "pending": _done.get("pending") or [],
                    "permanent": _done.get("permanent") or [],
                }
                self.archive_next = "skip"
                self.events.put(("codes", after_codes))
                self.events.put(("freeze", ("", [])))
                self.events.put(("history", None))
                self.events.put(("status", "Codes cleared. A pre-clear snapshot is in Code history. Permanent codes can remain."))
            except ScanError as exc:
                self.events.put(("error", str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def choose_gauges(self) -> None:
        supported = self.link.facts.supported
        extra = []
        if self.link.tft_candidate is not None:
            extra.append(TFT_PID)
        pids = catalog_pids(supported or None, extra)
        selected = list(self._selected().get("dashboard") or [])
        automatic = garage.layout_is_automatic(self._selected())

        def save(order: list[str], all_checked: bool) -> None:
            # Every box checked means "show whatever this vehicle supports",
            # which is also what Select all does. A partial selection is a
            # manual layout and stays put on the next connection.
            if all_checked:
                if supported:
                    order = [pid for pid in channels_for(supported, garage.DEFAULT_DASH) if pid in set(pids)]
                    if TFT_PID in pids and TFT_PID not in order:
                        order.insert(0, TFT_PID)
                self._selected()["dashboard_custom"] = False
            else:
                self._selected()["dashboard_custom"] = True
            self._selected()["dashboard"] = order
            garage.save(self.data)
            self._rebuild_gauges()
            if self.connected:
                self.disconnect()
                self.connect()

        GaugePicker(self.root, pids, selected, save, automatic=automatic)

    def _poll_pids(self) -> list[str]:
        """Dashboard channels plus the raw PIDs a derived channel needs."""
        chosen = list(self._selected().get("dashboard") or garage.DEFAULT_DASH)
        supported = set(self.link.facts.supported)
        inputs = {
            "DT1": ("06", "07"),
            "DT2": ("08", "09"),
            "DBO": ("0B", "33"),
            "DVE": ("10", "0C", "0F", "0B", "04", "43"),
            "DFE": ("0D", "5E", "10"),
        }
        have = set(chosen)
        for derived in available_derived(supported):
            for raw in inputs.get(derived, ()):
                if raw in supported and raw not in have:
                    chosen.append(raw)
                    have.add(raw)
        return chosen

    def _channel_list(self) -> list[str]:
        supported = self.link.facts.supported
        chosen = self._selected().get("dashboard") or garage.DEFAULT_DASH
        visible = [pid for pid in chosen if is_available(pid, supported)]
        for pid in available_derived(supported):
            if pid not in visible:
                visible.append(pid)
        for spec in enabled_specs(self._selected(), self.packs):
            if spec.key not in visible:
                visible.append(spec.key)
        if self.link.tft_candidate is not None:
            if TFT_PID in visible:
                visible.remove(TFT_PID)
            # Keep the fluid temperature on the first row for a dipstick check.
            visible.insert(0, TFT_PID)
        return visible

    def _visible_pids(self) -> list[str]:
        return self._channel_list()

    def _sample_rate_text(self) -> str:
        return rate_label(rate_code(self.rate_var.get()))

    def _save_rate(self) -> None:
        self._selected()["sample_hz"] = rate_code(self.rate_var.get())
        garage.save(self.data)

    def _save_displacement(self) -> None:
        self._selected()["displacement_l"] = self.displacement.get().strip()
        garage.save(self.data)

    def _displacement(self) -> float | None:
        raw = self._selected().get("displacement_l") or self.displacement.get()
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return value or None

    def _start_record(self) -> None:
        if self.drive is not None:
            return
        if not self.connected:
            messagebox.showinfo("Record", "Connect to the car first, then start the recording.")
            return
        self._finish_log()
        vehicle = self._selected()
        self.drive = DriveLog(
            vehicle["name"],
            self.unit_name,
            self._visible_pids(),
            meta={
                "vehicle": vehicle.get("name") or "",
                "profile": vehicle.get("id") or "",
                "vin": vehicle.get("vin") or self.link.facts.vin or "",
                "year": vehicle.get("year") or "",
                "make": vehicle.get("make") or "",
                "model": vehicle.get("model") or "",
                "engine": vehicle.get("engine") or "",
                "units": self.unit_name,
            },
        )
        self.recording = True
        self._set_record_buttons()
        self.log_label.configure(text=f"Recording at {self._sample_rate_text()}\n{self.drive.path}")

    def _stop_record(self) -> None:
        path = self._finish_log()
        if path:
            summary = self.session.summary_lines()
            extra = f"\n{len(summary)} channels with session min/avg/max." if summary else ""
            self.log_label.configure(text=f"Saved\n{path}{extra}")
            if hasattr(self, "session_label"):
                self.session_label.configure(text="  ·  ".join(summary[:4]))
            self._refresh_logs()
            self.show_tab("Charts")
            self.charts.load(path)

    def _set_record_buttons(self) -> None:
        recording = self.drive is not None
        self.start_button.configure(state="disabled" if recording else "normal")
        self.stop_button.configure(state="normal" if recording else "disabled")

    def _finish_log(self) -> str:
        if self.drive is None:
            return ""
        path = self.drive.close()
        self.drive = None
        self.recording = False
        self.last_log_path = path
        self._set_record_buttons()
        return path

    def _chart_last(self) -> None:
        folder = logs_dir()
        names = sorted((name for name in os.listdir(folder) if name.lower().endswith(".csv")), reverse=True)
        if not names:
            messagebox.showinfo("Charts", "Record a drive first. The CSV is written into the logs folder.")
            return
        self.show_tab("Charts")
        self.charts.load(os.path.join(folder, names[0]))

    def _open_path(self, path: str) -> None:
        if not path:
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except OSError as exc:
            messagebox.showinfo("Logs", f"Could not open {path}. {exc}")

    def _open_logs(self) -> None:
        self._open_path(logs_dir())

    def _open_selected_log(self) -> None:
        item = self._selected_log()
        path = item.get("path") or ""
        if not path:
            messagebox.showinfo("Logs", "Record a drive first.")
            return
        self._open_path(path)

    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                try:
                    self._on_event(kind, payload)
                except Exception as exc:
                    self._note_event_error(exc)
        except queue.Empty:
            pass
        finally:
            # A handler error must not kill the Tk loop. The next tick still runs.
            try:
                self.root.after(100, self._drain)
            except tk.TclError:
                return

    def _note_event_error(self, exc: Exception) -> None:
        logging.getLogger("obd.app").exception("Event handler failed")
        try:
            self.status.configure(text=f"Screen update failed. {exc}")
        except tk.TclError:
            pass

    def _on_event(self, kind, payload) -> None:
        if kind == "facts":
            self._show_facts(payload)
        elif kind == "codes":
            self.codes = payload
            self._show_codes(payload)
        elif kind == "ready":
            self._show_ready(payload)
        elif kind == "freeze":
            self._show_freeze(*payload)
            self._remember_freeze(*payload)
        elif kind == "history":
            self._refresh_history()
            self._refresh_journal()
        elif kind == "connected":
            self.connected = True
            self.connect_button.configure(state="normal")
            protocol = self.link.facts.protocol or ""
            self._set_pill("connected", protocol)
            extra = getattr(self, "channel_summary", "")
            text = f"Connected on {payload}. Live data is running."
            if extra:
                text = f"{text} {extra}"
            tft_note = getattr(self.link, "tft_note", "") or ""
            if tft_note:
                text = f"{text} {tft_note}"
            if self.link.tft_candidate is not None:
                text = (
                    f"{text} For a 42RLE fluid check, idle in Reverse or Drive "
                    "and match the dipstick to this temperature."
                )
            self.status.configure(text=text)
            self._rebuild_gauges()
            self.refresh_vehicles()
        elif kind == "ports":
            self._apply_ports(*payload)
        elif kind == "garage-switch":
            self.refresh_vehicles()
            self.status.configure(text=f"Switched to saved vehicle {payload}.")
        elif kind == "vin-enriched":
            self.refresh_vehicles()
            self._refresh_logs()
            if self.connected:
                self._show_facts(self.link.facts)
            self.status.configure(text=f"Vehicle identified as {payload}.")
        elif kind == "speed":
            self._show_speed(payload)
        elif kind == "resume-live":
            self.speed_button.configure(state="normal")
            if self.connected:
                self._start_live()
        elif kind == "probed":
            self._selected()["custom_pids"] = list(payload)
            self.link.custom_specs = enabled_specs(self._selected(), self.packs)
            activate(self.link.custom_specs)
            garage.save(self.data)
            self._rebuild_gauges()
            shown = ", ".join(payload) if payload else "none"
            self.status.configure(text=f"Custom PIDs that answered: {shown}")
        elif kind == "live":
            self._apply_live(payload, record=False)
        elif kind == "sample":
            self._apply_live(payload, record=True)
        elif kind == "wait":
            self.engine_note.configure(text=payload)
            self._mark_stale()
        elif kind == "monitors":
            self._show_monitors(payload)
            if payload:
                self.status.configure(text=f"{len(payload)} standard on-board test results.")
            else:
                self.status.configure(text="No standard on-board tests to judge. Readiness is the list to use.")
        elif kind == "console":
            if hasattr(self, "console"):
                self.console.append(payload)
        elif kind == "status":
            self.status.configure(text=payload)
        elif kind == "link-lost":
            self.status.configure(text=f"{payload} Press Reconnect if the gauges stay blank.")
            recording = self.drive is not None
            self.connected = False
            self._set_pill("disconnected")
            if recording and self.sound_var.get():
                self.chime.notify("dropout")
        elif kind == "connect-error":
            self.connected = False
            self.connect_button.configure(state="normal")
            self._set_pill("disconnected")
            self.status.configure(text="Not connected.")
            self.alert.configure(text="")
            messagebox.showwarning("OBD", payload)
        elif kind == "error":
            self.status.configure(text=payload)
            messagebox.showwarning("OBD", payload)

    def _clear_tree(self, tree) -> None:
        try:
            children = tree.get_children("")
        except tk.TclError:
            return
        for child in children:
            try:
                tree.delete(child)
            except tk.TclError:
                continue

    def _insert_row(self, tree, values, tags=(), iid: str = "") -> str:
        """Insert one row. A repeated id gets a suffix instead of raising TclError."""
        safe = tuple("" if value is None else value for value in values)
        try:
            existing = set(tree.get_children(""))
        except tk.TclError:
            existing = set()
        base = _tree_iid(iid)
        candidate = base
        number = 2
        while candidate in existing:
            candidate = f"{base}-{number}"
            number += 1
        options = {"tags": tags} if tags else {}
        try:
            tree.insert("", "end", iid=candidate, values=safe, **options)
            return candidate
        except tk.TclError:
            fallback = f"row-{number}-{len(existing)}"
            while fallback in existing:
                number += 1
                fallback = f"row-{number}-{len(existing)}"
            tree.insert("", "end", iid=fallback, values=tuple(str(value) for value in safe), **options)
            return fallback

    def _show_facts(self, facts) -> None:
        vehicle = self._selected()
        if getattr(self, "_identity_note", "") not in ("vin-mismatch", "fingerprint-mismatch"):
            if facts.protocol_id:
                vehicle["detected_protocol"] = facts.protocol_id
            if facts.vin and vehicle.get("vin") in ("", facts.vin):
                vehicle["vin"] = facts.vin
            garage.save(self.data)
        year = garage.model_year(facts.vin)
        chosen = vehicle.get("protocol") or ""
        if chosen and chosen == facts.protocol_id:
            how = "chosen in the protocol list"
        elif chosen and chosen != facts.protocol_id:
            how = "the chosen protocol did not answer; found by trying the others"
        elif facts.detected_how == "auto":
            how = "auto-detected"
        elif facts.detected_how == "selected":
            how = "opened on the protocol that worked last time"
        else:
            how = "found by trying each standard protocol"
        if facts.vin:
            vin_line = facts.vin
        elif facts.info_supported:
            vin_line = "not reported"
        else:
            vin_line = "not supported by this vehicle"
        vehicle_line = " ".join(
            part for part in (
                vehicle.get("year") or year,
                vehicle.get("make") or "",
                vehicle.get("model") or "",
                vehicle.get("engine") or "",
            ) if part
        )
        lines = [
            f"Adapter     {facts.adapter}",
            f"Protocol    {facts.protocol}  ({how})",
            f"Voltage     {facts.voltage:.1f} V" if facts.voltage is not None else "Voltage     not reported",
            f"VIN         {vin_line}",
            f"Model year  {year or 'not in the VIN'}",
            f"Vehicle     {vehicle_line or vehicle.get('name') or 'not decoded yet'}",
            f"Calibration {facts.calibration or 'not reported'}",
            f"CVN         {facts.cvn or 'not reported'}",
            f"Module      {facts.module or 'not reported'}",
            "",
            "Gauges only appear for items it actually supports.",
            "Unsupported items (VIN on many pre-2004 trucks, fuel rail pressure, and others) are skipped.",
        ]
        available = channels_for(facts.supported, garage.DEFAULT_DASH)
        showing = [pid for pid in (vehicle.get("dashboard") or []) if is_available(pid, facts.supported)]
        missing = unknown_pids(facts.supported)
        decoded = len(facts.supported) - len(missing)
        lines.extend([
            "",
            f"Supported Mode 01 PIDs found: {len(facts.supported)}.",
            f"Decoded: {decoded}. Channels available: {len(available)}, including battery.",
            f"Showing: {len(showing)} of {len(available)}.",
        ])
        if vehicle.get("dashboard_custom"):
            lines.append("The gauge list was customized. Choose gauges, then Select all supported, to show every channel.")
        else:
            lines.append("Every supported channel is on the dashboard and in new recordings.")
        if missing:
            lines.extend([
                "",
                "The computer also reports these Mode 01 PIDs, which this catalog does not decode:",
                ", ".join(missing),
            ])
        self.channel_summary = f"{len(showing)} of {len(available)} channels."
        if len(facts.attempts) > 1:
            tried = ", ".join(protocol_name(item) for item in facts.attempts)
            lines.extend(["", f"Search tried: {tried}."])
        lines.extend([
            "",
            "Actuator commands are not in this tool. Those are different for every make",
            "and can change how the car runs.",
        ])
        if facts.vin and vehicle.get("vin") not in ("", facts.vin):
            lines.insert(0, f"This VIN does not match {vehicle['name']} ({vehicle.get('vin')}). Add a garage entry for it.")
        self._set_text(self.vehicle_text, "\n".join(lines))

    def _show_codes(self, report) -> None:
        report = _normalize_report(report)
        stored = [hit for hit in report["stored"] if hit_code(hit)]
        if stored:
            self.alert.configure(text="Check engine  " + "   ".join(hit_code(hit) for hit in stored), fg=BAD)
        elif report["mil"]["on"]:
            self.alert.configure(text="Check engine light is on", fg=BAD)
        else:
            self.alert.configure(text="No stored codes", fg=OK)
        mode = self.archive_next
        self.archive_next = "scan"
        if mode != "skip":
            try:
                self._archive_scan(report)
            except Exception as exc:
                self.status.configure(text=f"Code history was not saved. {exc}")
        self._refresh_history()
        self._refresh_journal()
        self._fill_code_tree(report, preamble="")

    def _show_ready(self, rows) -> None:
        rows = list(rows or [])
        self.ready_rows = rows
        self._clear_tree(self.ready_tree)
        grouped: dict[str, dict] = {}
        for row in rows:
            if isinstance(row, dict):
                name = row.get("name") or ""
                cycle_name = row.get("cycle") or ""
                supported = bool(row.get("supported"))
                complete = bool(row.get("complete"))
            else:
                name = getattr(row, "name", "") or ""
                cycle_name = getattr(row, "cycle", "") or ""
                supported = bool(getattr(row, "supported", False))
                complete = bool(getattr(row, "complete", False))
            if not name:
                continue
            slot = grouped.setdefault(str(name), {})
            if not supported:
                slot[cycle_name] = "not supported"
            elif complete:
                slot[cycle_name] = "complete"
            else:
                slot[cycle_name] = "not complete"
        for name, slot in grouped.items():
            since = slot.get("since codes cleared", "")
            cycle = slot.get("this drive cycle", "")
            tag = "bad" if "not complete" in (since, cycle) and since != "not supported" else ""
            if since == "not complete":
                tag = "bad"
            self._insert_row(self.ready_tree, (name, since, cycle), tags=(tag,) if tag else ())

    def _show_freeze(self, code, readings) -> None:
        readings = list(readings or [])
        self.freeze_state = (code, readings)
        lines = ["Snapshot saved when the fault was stored.", ""]
        if code:
            code_text = str(code)
            lines.append(f"Code    {code_text}")
            try:
                lines.append(explain(code_text))
            except Exception:
                lines.append(code_text)
            lines.append("")
        else:
            lines.append("No freeze frame is stored.")
            lines.append("")
        for reading in readings:
            if isinstance(reading, dict):
                label = reading.get("label") or reading.get("pid") or "Reading"
                text = reading.get("text") or ""
            else:
                label = getattr(reading, "label", None) or getattr(reading, "pid", None) or "Reading"
                text = getattr(reading, "text", "") or ""
            lines.append(f"{str(label):<24} {text}")
        if code and not readings:
            lines.append("The computer did not send the sensor snapshot with this code.")
        self._set_text(self.freeze_text, "\n".join(lines))

    def _show_monitors(self, rows) -> None:
        self.monitor_rows = list(rows)
        for item in self.monitor_tree.get_children():
            self.monitor_tree.delete(item)
        for row in rows:
            tag = "bad" if row.result == "outside limits" else "good" if row.result == "inside limits" else ""
            self.monitor_tree.insert(
                "", "end",
                values=(row.monitor, row.tid, row.value, row.minimum, row.maximum, row.result),
                tags=(tag,),
            )

    def _set_text(self, widget: tk.Text, content: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)

    def _spec_for(self, pid: str) -> dict:
        if pid == TFT_PID:
            return tft_catalog()
        return PIDS.get(pid) or DERIVED.get(pid) or ACTIVE.get(pid) or {"label": pid, "low": 0, "high": 1}

    def _rebuild_gauges(self) -> None:
        try:
            children = list(self.gauge_host.winfo_children())
        except tk.TclError:
            return
        for child in children:
            try:
                child.destroy()
            except tk.TclError:
                pass
        self.gauges.clear()
        self._gauge_cols = 0
        supported = self.link.facts.supported or set()
        try:
            visible = self._channel_list() if self.connected else []
        except (TypeError, AttributeError):
            visible = []
        self._gauge_order = visible
        if not visible:
            if self.connected and not supported:
                note = "This vehicle did not report any standard live-data items."
            elif self.connected:
                note = "None of the selected gauges are supported by this vehicle."
            else:
                note = "Connect to a vehicle to see the gauges it supports."
            tk.Label(
                self.gauge_host,
                text=note,
                bg=BG, fg=MUTED, font=(FONT, 12),
                wraplength=640, justify="left",
            ).pack(anchor="w", pady=24, padx=8)
            return
        width = max(self.dash_canvas.winfo_width(), 480)
        self._place_gauges(width)
        self.dash_region.refresh_wheel()
        for pid, gauge in self.gauges.items():
            if pid in self.latest:
                reading = self.latest[pid]
                gauge.show(reading, alert_level(pid, reading.number, self.unit_name))
                gauge.show_stats(self.session.card_text(pid))
            else:
                spec = self._spec_for(pid)
                low = spec.get("low")
                high = spec.get("high")
                if not isinstance(low, (int, float)):
                    low = 0
                if not isinstance(high, (int, float)):
                    high = 1
                gauge.show(Reading(pid, spec.get("label") or pid, "--", None, low, high))

    def _dash_resized(self, width) -> None:
        if hasattr(width, "width"):
            width = width.width
        if hasattr(self, "tft_helper"):
            self.tft_helper.configure(wraplength=max(int(width), 320))
        if self.gauges:
            self._place_gauges(int(width))

    def _place_gauges(self, width: int) -> None:
        cols = gauge_columns(width)
        order = getattr(self, "_gauge_order", [])
        if cols == self._gauge_cols and all(pid in self.gauges for pid in order):
            return
        self._gauge_cols = cols
        for index, pid in enumerate(order):
            gauge = self.gauges.get(pid)
            if gauge is None:
                gauge = Gauge(self.gauge_host)
                self.gauges[pid] = gauge
            gauge.grid(row=index // cols, column=index % cols, padx=8, pady=8, sticky="nsew")
        for column in range(6):
            self.gauge_host.columnconfigure(column, weight=1 if column < cols else 0)

    def _apply_live(self, batch: list[Reading], record: bool = False) -> None:
        rpm = next((reading.number for reading in batch if reading.pid == "0C"), None)
        if rpm is None and "0C" in self.latest and self.latest["0C"].number is not None:
            rpm = self.latest["0C"].number
        shown: list[Reading] = []
        for reading in batch:
            reading = _while_engine_off(reading, rpm)
            self.latest[reading.pid] = reading
            shown.append(reading)
        for reading in derive(self.latest, self.unit_name, self._displacement(), self.link.facts.supported):
            self.latest[reading.pid] = reading
            shown.append(reading)
        for reading in shown:
            gauge = self.gauges.get(reading.pid)
            if gauge is not None:
                gauge.show(reading, alert_level(reading.pid, reading.number, self.unit_name, rpm))
            if reading.number is not None and reading.text not in ("--", "no data"):
                _number, unit = _split_value(reading.text)
                self.session.note(reading.pid, reading.number, reading.label, unit)
                self.live_history.note(reading.pid, reading.number, reading.label)
                if gauge is not None:
                    gauge.show_stats(self.session.card_text(reading.pid))
        self._refresh_tft_helper()
        if self.pages["Live"].winfo_ismapped():
            self._refresh_live_chart()
        has_engine_data = any(reading.pid != "RV" and reading.pid in PIDS for reading in batch)
        if not has_engine_data and not any(reading.pid != "RV" for reading in batch):
            self._mark_stale()
            return
        if rpm is not None and rpm < 1:
            self.engine_note.configure(text="Engine is off, key is on. Temperatures and pressures keep updating.")
        elif rpm is not None:
            self.engine_note.configure(text="Engine is running.")
        # A slow pre-CAN sweep updates gauges as each PID arrives. The CSV gets
        # one row when that sweep finishes, so a long cycle is still one sample.
        if record:
            self._note_hz()
            if self.drive is not None:
                self.drive.add(shown)
                self.log_label.configure(
                    text=f"Recording  {self.drive.count} samples at {self._sample_rate_text()}\n{self.drive.path}"
                )
        self._maybe_chime()

    def _mark_stale(self) -> None:
        for pid, gauge in self.gauges.items():
            old = self.latest.get(pid)
            spec = self._spec_for(pid)
            label = old.label if old else spec.get("label", pid)
            low = old.low if old else spec.get("low") or 0
            high = old.high if old else spec.get("high") or 1
            gauge.show(Reading(pid, label, "no data", None, low, high))

    def _set_pill(self, state: str, protocol: str = "") -> None:
        if state == "connected":
            self.pill.configure(text="Connected", bg="#1d6b45", fg=TEXT)
            self.protocol_badge.configure(text=protocol)
        elif state == "connecting":
            self.pill.configure(text="Connecting", bg="#6a4b16", fg=TEXT)
            self.protocol_badge.configure(text="")
        else:
            self.pill.configure(text="Disconnected", bg=RAISED, fg=MUTED)
            self.protocol_badge.configure(text="")
            self.hz_label.configure(text="")

    def _note_hz(self) -> None:
        now = time.monotonic()
        self._hz_times.append(now)
        if len(self._hz_times) < 2:
            return
        span = self._hz_times[-1] - self._hz_times[0]
        if span <= 0:
            return
        hz = (len(self._hz_times) - 1) / span
        self.hz_label.configure(text=f"{hz:.1f} Hz")

    def speed_check(self) -> None:
        if not self.connected:
            self.status.configure(text="Connect first, then run the speed check.")
            return
        self.speed_button.configure(state="disabled")
        self.speed_label.configure(text="Checking round-trip time, then one fast sweep...")
        pids = list(self._channel_list())
        system = self.unit_name
        threading.Thread(target=self._speed_worker, args=(pids, system), daemon=True).start()

    def _speed_worker(self, pids: list[str], system: str) -> None:
        self.link.stop.set()
        if self.live_thread and self.live_thread.is_alive():
            self.live_thread.join(timeout=8)
        self.live_thread = None
        self.link.stop.clear()
        try:
            result = self.link.measure_speed(pids, system)
            self.events.put(("speed", result))
        except ScanError as exc:
            self.events.put(("status", str(exc)))
        self.events.put(("resume-live", None))

    def _show_speed(self, result: dict) -> None:
        self.speed_result = result
        self._selected()["speed"] = result
        garage.save(self.data)
        self.speed_label.configure(
            text=(
                f"Recommended {result['label']}    "
                f"{result['latency_ms']:.0f} ms/request    "
                f"{result['pids_per_second']:.1f} PIDs/s    "
                f"fast sweep {result['sweep_s']:.2f} s"
            )
        )
        self.apply_button.configure(state="normal")

    def apply_recommended(self) -> None:
        result = self.speed_result or self._selected().get("speed") or {}
        code = result.get("code")
        if not code:
            return
        self.rate_var.set(rate_label(code))
        self._save_rate()
        self.status.configure(text=f"Logging set to {rate_label(code)} for {self._selected()['name']}.")

    def _mark_default(self) -> None:
        self._mark_event(self._mark_tag or "Mark")

    def _mark_event(self, tag: str) -> None:
        if tag == "Note":
            text = simpledialog.askstring("Event note", "Note for this moment", parent=self.root)
            if not text:
                return
            tag = text.strip()
        else:
            self._mark_tag = tag
        if self.drive is None:
            self.status.configure(text="Start recording, then mark the event. Space does it too.")
            return
        self.drive.mark(tag)
        self.log_label.configure(text=f"Marked “{tag}”. It lands on the next sample row.\n{self.drive.path}")

    def _space_mark(self, event) -> str | None:
        if event.widget.winfo_class() in ("TCombobox", "TEntry", "Text", "Entry"):
            return None
        if self.drive is None:
            return None
        self._mark_event(self._mark_tag or "Mark")
        return "break"

    def choose_packs(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("Custom PIDs")
        window.configure(bg=PANEL)
        window.geometry("560x420")
        tk.Label(
            window,
            text="Mode 22 packs stay off until Probe finds a positive reply. Mode 01 polling is unchanged.",
            bg=PANEL, fg=MUTED, font=(FONT, 10), wraplength=520, justify="left",
        ).pack(anchor="w", padx=14, pady=(12, 6))
        chosen = set(self._selected().get("packs") or [])
        variables = {}
        for pack in self.packs:
            var = tk.BooleanVar(value=pack.id in chosen)
            variables[pack.id] = var
            tk.Checkbutton(
                window, text=f"{pack.name}", variable=var, bg=PANEL, fg=TEXT, selectcolor=CARD,
                activebackground=PANEL, activeforeground=TEXT, font=(FONT, 11, "bold"), anchor="w",
            ).pack(fill="x", padx=12)
            tk.Label(window, text=pack.notes, bg=PANEL, fg=MUTED, font=(FONT, 9), wraplength=520, justify="left").pack(anchor="w", padx=28, pady=(0, 8))

        def selected_ids() -> list[str]:
            return [pack_id for pack_id, var in variables.items() if var.get()]

        def save() -> None:
            self._selected()["packs"] = selected_ids()
            garage.save(self.data)
            self.link.custom_specs = enabled_specs(self._selected(), self.packs)
            activate(self.link.custom_specs)
            window.destroy()

        def probe() -> None:
            self._selected()["packs"] = selected_ids()
            garage.save(self.data)
            window.destroy()
            if not self.connected:
                self.status.configure(text="Connect first, then probe the custom PIDs.")
                return
            threading.Thread(target=self._probe_worker, daemon=True).start()

        buttons = tk.Frame(window, bg=PANEL)
        buttons.pack(fill="x", padx=12, pady=12)
        self._button(buttons, "Save", save, "primary").pack(side="left")
        self._button(buttons, "Probe now", probe).pack(side="left", padx=8)

    def _probe_worker(self) -> None:
        self.link.stop.set()
        if self.live_thread and self.live_thread.is_alive():
            self.live_thread.join(timeout=8)
        self.live_thread = None
        self.link.stop.clear()
        specs = []
        enabled = set(self._selected().get("packs") or [])
        for pack in self.packs:
            if pack.id in enabled:
                specs.extend(pack.pids)
        try:
            found = self.link.probe_custom(specs, self.unit_name) if specs else []
        except ScanError as exc:
            self.events.put(("status", str(exc)))
            found = []
        self.events.put(("probed", found))
        self.events.put(("resume-live", None))

    def _analyze_loaded(self, path: str, rows: list) -> None:
        if path and not rows:
            _fields, rows = load_csv(path)
        fields = list(rows[0].keys()) if rows else []
        self.charts.show_findings(analyze(rows, fields))

    def _export_loaded(self, path: str, _rows: list) -> None:
        self._write_report(path)

    def export_report(self) -> None:
        path = ""
        if self.drive is not None:
            path = self.drive.path
        elif self.charts.path:
            path = self.charts.path
        else:
            path = self._latest_csv()
        self._write_report(path)

    def _latest_csv(self) -> str:
        folder = logs_dir()
        names = sorted((name for name in os.listdir(folder) if name.lower().endswith(".csv")), reverse=True)
        return os.path.join(folder, names[0]) if names else ""

    def _write_report(self, csv_path: str) -> None:
        fields, rows = load_log(csv_path)
        findings = analyze(rows, fields) if rows else []
        facts = self.link.facts if (self.link.facts.protocol or self.link.facts.vin) else None
        context = {
            "vehicle": self._selected(),
            "facts": facts,
            "speed": self.speed_result or self._selected().get("speed") or {},
            "codes": self.codes,
            "readiness": self.ready_rows,
            "freeze_code": self.freeze_state[0],
            "freeze": self.freeze_state[1],
            "monitors": self.monitor_rows,
            "rows": rows,
            "fields": fields,
            "findings": findings,
            "repairs": recent(self._selected().get("id") or "", limit=8, vehicle_name=self._selected().get("name") or ""),
        }
        html_path, md_path = write_report(logs_dir(), report_stem(self._selected()["name"], csv_path), context)
        self.status.configure(text=f"Report saved. {os.path.basename(html_path)} and {os.path.basename(md_path)}")
        if rows and self.pages["Charts"].winfo_ismapped():
            self.charts.show_findings(findings)

    def _save_sound(self) -> None:
        self.data["sound_alerts"] = bool(self.sound_var.get())
        garage.save(self.data)
        self._show_sound_state()

    def _show_sound_state(self) -> None:
        if self.sound_var.get():
            self.sound_state.configure(text="Sound on", fg=WARN)
        else:
            self.sound_state.configure(text="Sound off", fg=MUTED)

    def _maybe_chime(self) -> None:
        if not self.sound_var.get():
            return
        for key in live_alert_keys(self.latest, self.unit_name, recording=self.drive is not None):
            self.chime.notify(key)

    def _archive_scan(self, report) -> None:
        vehicle = self._selected()
        protocol = self.link.facts.protocol or vehicle.get("detected_protocol") or vehicle.get("protocol") or ""
        # Freeze frame arrives in its own event and is attached to this scan.
        # Copying freeze_state here would keep the previous car's snapshot.
        append_entry(make_entry(
            event="scan",
            vehicle=vehicle,
            vin=self.link.facts.vin or vehicle.get("vin") or "",
            protocol=protocol,
            codes=report,
            freeze_code="",
            freeze=[],
            latest=self.latest,
        ))

    def _remember_freeze(self, code, readings) -> None:
        try:
            saved = attach_freeze(self._selected().get("id") or "", code or "", list(readings or []))
        except (OSError, ValueError, TypeError) as exc:
            self.status.configure(text=f"Freeze frame was not saved. {exc}")
            return
        if saved:
            self._refresh_history()

    def _history_query(self) -> tuple[str, str]:
        label = self.history_filter.get() if hasattr(self, "history_filter") else ""
        if not label or label == "All vehicles":
            return "", ""
        for item in self.data["vehicles"]:
            if item.get("name") == label:
                return item.get("id") or "", item.get("name") or ""
        return "", label

    def _refresh_history_filter(self) -> None:
        if not hasattr(self, "history_filter"):
            return
        names = [item["name"] for item in self.data["vehicles"]]
        values = ["All vehicles", *names]
        current = self.history_filter.get()
        self.history_filter["values"] = values
        if current not in values:
            active = self._selected().get("name") or ""
            self.history_filter.set(active if active in names else "All vehicles")

    def _refresh_history(self) -> None:
        if not hasattr(self, "history_tree"):
            return
        vehicle_id, vehicle_name = self._history_query()
        try:
            entries = filter_entries(load_history()["entries"], vehicle_id, vehicle_name)
            counts = code_counts(entries)
        except (OSError, ValueError, TypeError) as exc:
            self.status.configure(text=f"Code history could not be read. {exc}")
            return
        self._history_rows = {}
        self._clear_tree(self.history_tree)
        for entry in reversed(entries):
            if not isinstance(entry, dict):
                continue
            coded = []
            repeat = False
            seen = set()
            for key in ("stored", "pending", "permanent"):
                hits = entry.get(key) or []
                if isinstance(hits, (str, bytes)) or not isinstance(hits, (list, tuple)):
                    continue
                for hit in hits:
                    code = hit_code(hit)
                    if not code or code in seen:
                        continue
                    seen.add(code)
                    label = seen_label(counts.get(code, 0))
                    if label:
                        repeat = True
                        coded.append(f"{code} {label}")
                    else:
                        coded.append(code)
            iid = self._insert_row(
                self.history_tree,
                (
                    str(entry.get("timestamp") or "").replace("T", " "),
                    str(entry.get("event") or ""),
                    str(entry.get("vehicle_name") or ""),
                    ", ".join(coded) or "(none)",
                ),
                tags=("repeat",) if repeat else (),
                iid=str(entry.get("id") or f"h{id(entry)}"),
            )
            self._history_rows[iid] = entry

    def _fill_code_tree(self, report, preamble: str = "", vehicle_id: str = "", vehicle_name: str = "") -> None:
        report = _normalize_report(report)
        self._detail_preamble = preamble or ""
        if not vehicle_id and not vehicle_name:
            vehicle = self._selected()
            vehicle_id = vehicle.get("id") or ""
            vehicle_name = vehicle.get("name") or ""
        try:
            counts = code_counts(load_history()["entries"], vehicle_id, vehicle_name)
        except (OSError, ValueError, TypeError):
            counts = {}
        self._filling_codes = True
        try:
            self._clear_tree(self.code_tree)
            first = ""
            index = 0
            for where, key in (("Stored", "stored"), ("Pending", "pending"), ("Permanent", "permanent")):
                for hit in report.get(key) or []:
                    code = hit_code(hit)
                    if not code:
                        continue
                    label = seen_label(counts.get(code, 0))
                    iid = self._insert_row(
                        self.code_tree,
                        (code, where, label),
                        tags=("repeat",) if label else (),
                        iid=f"code-{index}",
                    )
                    index += 1
                    if not first:
                        first = iid
            if first:
                try:
                    self.code_tree.selection_set(first)
                    self._show_code_detail(self.code_tree.set(first, "code"))
                except tk.TclError:
                    self._set_text(self.detail_text, preamble or "No codes in this snapshot.")
            else:
                self._set_text(self.detail_text, preamble or "No codes in this snapshot.")
        finally:
            self._filling_codes = False

    def _code_selected(self, _event=None) -> None:
        if self._filling_codes:
            return
        selected = self.code_tree.selection()
        if not selected:
            return
        self._show_code_detail(self.code_tree.set(selected[0], "code"))

    def _show_code_detail(self, code: str) -> None:
        body = format_detail(detail(code)) if code else ""
        preamble = getattr(self, "_detail_preamble", "") or ""
        self._set_text(self.detail_text, f"{preamble}\n\n{body}".strip())

    def _show_latest_codes(self) -> None:
        self._fill_code_tree(self.codes, preamble="")

    def _selected_history_entry(self):
        selected = self.history_tree.selection()
        if not selected:
            return None
        return self._history_rows.get(selected[0])

    def _history_selected(self, _event=None) -> None:
        entry = self._selected_history_entry()
        if not entry:
            return
        report = {
            "mil": entry.get("mil") or {"on": False, "count": 0},
            "stored": entry.get("stored") or [],
            "pending": entry.get("pending") or [],
            "permanent": entry.get("permanent") or [],
        }
        self._fill_code_tree(
            report,
            preamble=format_entry(entry),
            vehicle_id=entry.get("vehicle_id") or "",
            vehicle_name=entry.get("vehicle_name") or "",
        )

    def _history_text(self) -> str:
        entry = self._selected_history_entry()
        if entry:
            return format_entry(entry)
        vehicle_id, vehicle_name = self._history_query()
        return format_entries(filter_entries(load_history()["entries"], vehicle_id, vehicle_name))

    def _copy_history(self) -> None:
        self._copy_text(self._history_text())
        self.status.configure(text="Copied!")

    def _export_history(self) -> None:
        text = self._history_text()
        path = filedialog.asksaveasfilename(
            parent=self.root,
            defaultextension=".txt",
            filetypes=[("Text", "*.txt"), ("All files", "*.*")],
            title="Export code history",
        )
        if not path:
            return
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text if text.endswith("\n") else text + "\n")
        self.status.configure(text=f"Exported {os.path.basename(path)}")

    def _copy_text(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()

    def _repair_payload(self) -> dict:
        return {
            "date": self.repair_date.get(),
            "mileage": self.repair_miles.get(),
            "title": self.repair_title.get(),
            "notes": self.repair_notes.get("1.0", "end").strip(),
        }

    def _add_repair(self) -> None:
        try:
            add_entry(self._repair_payload(), self._selected())
        except ValueError as exc:
            self.status.configure(text=str(exc))
            return
        self.repair_title.set("")
        self.repair_miles.set("")
        self.repair_notes.delete("1.0", "end")
        self._editing_repair = ""
        self._refresh_journal()
        self.status.configure(text="Repair saved.")

    def _update_repair(self) -> None:
        if not self._editing_repair:
            self.status.configure(text="Select a repair in the timeline first.")
            return
        try:
            updated = update_entry(self._editing_repair, self._repair_payload(), self._selected())
        except ValueError as exc:
            self.status.configure(text=str(exc))
            return
        if updated is None:
            self.status.configure(text="That repair is no longer in the journal.")
            return
        self._refresh_journal()
        self.status.configure(text="Repair updated.")

    def _delete_repair(self) -> None:
        if not self._editing_repair:
            self.status.configure(text="Select a repair in the timeline first.")
            return
        if not messagebox.askyesno("Delete repair", "Delete this repair note?"):
            return
        delete_entry(self._editing_repair)
        self._editing_repair = ""
        self.repair_title.set("")
        self.repair_notes.delete("1.0", "end")
        self._refresh_journal()
        self.status.configure(text="Repair deleted.")

    def _refresh_journal(self) -> None:
        if not hasattr(self, "timeline"):
            return
        vehicle = self._selected()
        try:
            items = build_timeline(
                load_history()["entries"],
                load_journal()["entries"],
                vehicle.get("id") or "",
                vehicle.get("name") or "",
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.status.configure(text=f"Repair journal could not be read. {exc}")
            return
        self._timeline_rows = {}
        self._clear_tree(self.timeline)
        labels = {"scan": "Scan", "pre-clear": "Pre-clear", "cleared": "Cleared", "repair": "Repair"}
        for item in reversed(items):
            if not isinstance(item, dict):
                continue
            kind_key = item.get("kind") or ""
            iid = self._insert_row(
                self.timeline,
                (
                    str(item.get("timestamp") or "").replace("T", " "),
                    labels.get(kind_key, kind_key or "Item"),
                    str(item.get("title") or ""),
                    str(item.get("change") or ""),
                ),
                iid=str(item.get("id") or f"t{id(item)}"),
            )
            self._timeline_rows[iid] = item

    def _timeline_selected(self, _event=None) -> None:
        selected = self.timeline.selection()
        if not selected:
            return
        item = self._timeline_rows.get(selected[0])
        if not item:
            return
        self._set_text(self.timeline_detail, item.get("detail") or "")
        repair = item.get("repair")
        if not repair:
            self._editing_repair = ""
            return
        self._editing_repair = repair.get("id") or ""
        self.repair_date.set(repair.get("date") or "")
        self.repair_miles.set(repair.get("mileage") or "")
        self.repair_title.set(repair.get("title") or "")
        self.repair_notes.delete("1.0", "end")
        self.repair_notes.insert("1.0", repair.get("notes") or "")

    def open_guided(self) -> None:
        GuidedTests(self.root, self._guided_sample, self._save_guided, self.unit_name, lambda: self.connected)

    def _guided_sample(self) -> dict:
        from obd.guided import snapshot

        return snapshot(self.latest)

    def _save_guided(self, fields: dict) -> None:
        add_entry(fields, self._selected())
        self._refresh_journal()
        self.status.configure(text="Saved the guided test to this vehicle's journal.")

    def copy_summary(self, path=None, rows=None) -> None:
        explicit = path is not None or rows is not None
        if not explicit:
            if getattr(self.charts, "path", ""):
                path = self.charts.path
                rows = list(self.charts.rows)
            elif self.drive is not None:
                path = self.drive.path
            else:
                path = self.last_log_path or self._latest_csv()
        if rows is None and path:
            _fields, rows = load_log(path)
        rows = list(rows or [])
        fields = list(rows[0].keys()) if rows else []
        drive = drive_summary(rows, fields) if rows else None
        findings = analyze(rows, fields) if rows else []
        vehicle = self._selected()
        repairs = recent(vehicle.get("id") or "", limit=1, vehicle_name=vehicle.get("name") or "")
        freeze_code, freeze = self.freeze_state
        text = format_summary(
            vehicle_name=vehicle.get("name") or "",
            vin=self.link.facts.vin or vehicle.get("vin") or "",
            protocol=self.link.facts.protocol or vehicle.get("detected_protocol") or vehicle.get("protocol") or "",
            codes=self.codes,
            freeze_code=freeze_code or "",
            freeze=list(freeze or []),
            repair=repairs[-1] if repairs else None,
            drive=drive,
            findings=findings,
        )
        self._copy_text(text)
        self.status.configure(text="Copied!")

    def _enrich_vin(self, vin: str) -> None:
        try:
            info = decode_vin(vin, online=True)
        except Exception:
            return
        if info.get("source") == "offline":
            return
        vehicle = None
        cleaned = info.get("vin") or ""
        for item in self.data.get("vehicles") or []:
            if (item.get("vin") or "").replace(" ", "").upper() == cleaned:
                vehicle = item
                break
        if vehicle is None:
            return
        garage.apply_decode(vehicle, info)
        garage.save(self.data)
        self.events.put(("vin-enriched", info.get("name") or cleaned))

    def _refresh_logs(self) -> None:
        if not hasattr(self, "log_tree"):
            return
        try:
            entries = list_logs()
        except OSError as exc:
            self.status.configure(text=f"Drive logs could not be read. {exc}")
            return
        vehicles = sorted({item.get("vehicle") or "Unknown" for item in entries})
        values = ["All vehicles", *vehicles]
        current = self.log_filter.get() if hasattr(self, "log_filter") else ""
        self.log_filter["values"] = values
        if current not in values:
            self.log_filter.set("All vehicles")
            current = "All vehicles"
        self._log_rows = {}
        self._clear_tree(self.log_tree)
        for item in entries:
            if current not in ("", "All vehicles") and item.get("vehicle") != current:
                continue
            iid = self._insert_row(
                self.log_tree,
                (
                    item.get("started") or item.get("name"),
                    item.get("vehicle") or "",
                    format_duration(item.get("duration_s") or 0),
                    item.get("samples") or 0,
                    format_stat(item.get("stats") or {}, "coolant"),
                    format_stat(item.get("stats") or {}, "tft"),
                    format_stat(item.get("stats") or {}, "rpm"),
                    format_stat(item.get("stats") or {}, "battery"),
                ),
                iid=item.get("name") or "",
            )
            self._log_rows[iid] = item
        self._restore_vehicle_selection()

    def _restore_vehicle_selection(self) -> None:
        if not hasattr(self, "vehicle_list"):
            return
        active_index = 0
        for index, item in enumerate(self.data.get("vehicles") or []):
            if item.get("id") == self.data.get("active"):
                active_index = index
                break
        try:
            self.vehicle_list.selection_clear(0, "end")
            self.vehicle_list.selection_set(active_index)
            self.vehicle_list.activate(active_index)
        except tk.TclError:
            return

    def _selected_log(self) -> dict:
        if not hasattr(self, "log_tree"):
            return {}
        selected = self.log_tree.selection()
        if selected:
            return self._log_rows.get(selected[0]) or {}
        children = self.log_tree.get_children("")
        if children:
            return self._log_rows.get(children[0]) or {}
        return {}

    def _chart_selected_log(self) -> None:
        item = self._selected_log()
        path = item.get("path") or ""
        if not path:
            messagebox.showinfo("Logs", "Record a drive first.")
            return
        self.show_tab("Charts")
        self.charts.load(path)

    def _push_logs(self) -> None:
        selected = self.log_tree.selection() if hasattr(self, "log_tree") else ()
        paths = []
        if selected:
            paths = [self._log_rows[iid]["path"] for iid in selected if iid in self._log_rows]
        else:
            paths = [item["path"] for item in self._log_rows.values()]
        if not paths:
            messagebox.showinfo("Push logs", "Record a drive first.")
            return
        note = self.log_note.get().strip() if hasattr(self, "log_note") else ""
        self.status.configure(text="Pushing drive logs to the drive-logs branch...")

        def run() -> None:
            try:
                result = push_logs(paths, note=note)
                self.events.put(("status", f"{result['message']} {result['url']}  {result['commit'][:8]}"))
            except GitLogError as exc:
                self.events.put(("status", str(exc)))
            except Exception as exc:
                self.events.put(("status", f"Drive logs were not pushed. {exc}"))

        threading.Thread(target=run, daemon=True).start()

    def _apply_preset_choice(self, _event=None) -> None:
        label = self.preset_var.get()
        key = next((item for item, name in preset_choices() if name == label), "")
        self.preset_var.set("Add a starter profile")
        if not key:
            return
        spec = starter_vehicle(key)
        existing = next((item for item in self.data["vehicles"] if item.get("id") == spec["id"] or item.get("preset") == key), None)
        if existing is None:
            spec["dashboard"] = list(garage.DEFAULT_DASH)
            spec["dashboard_custom"] = False
            self.data["vehicles"].append(spec)
            self.data["active"] = spec["id"]
        else:
            apply_preset(existing, key)
            self.data["active"] = existing["id"]
        garage.save(self.data)
        self.refresh_vehicles()
        self._load_vehicle_units()
        self._rebuild_gauges()
        self.status.configure(text=f"Garage profile set to {spec['name']}.")

    def _refresh_tft_helper(self) -> None:
        if not hasattr(self, "tft_helper"):
            return
        vehicle = self._selected()
        reading = self.latest.get(TFT_PID)
        show = looks_like_liberty(vehicle) or (reading is not None and reading.number is not None)
        if not show:
            self.tft_helper.configure(text="")
            return
        temp_f = None
        if reading is not None:
            temp_f = temp_f_from_reading(reading.number, self.unit_name)
        self.tft_helper.configure(text=format_target(temp_f))

    def _refresh_live_chart(self) -> None:
        if not hasattr(self, "live_chart"):
            return
        labels = {pid: (self.latest[pid].label if pid in self.latest else label_for(pid)) for pid in self._channel_list()}
        pids = list(dict.fromkeys([*self.live_history.pids(), *self._channel_list()]))
        self.live_chart.set_channels(pids, labels)
        self.live_chart.draw()

    def _send_console(self, text: str) -> None:
        if not self.connected:
            self.console.append("Connect to the vehicle first.")
            return

        def run() -> None:
            self.link.stop.set()
            if self.live_thread and self.live_thread.is_alive():
                self.live_thread.join(timeout=8)
            self.live_thread = None
            self.link.stop.clear()
            try:
                lines = self.link.raw_command(text)
                reply = "\n".join(lines) if lines else "(no data)"
                self.events.put(("console", reply))
            except ScanError as exc:
                self.events.put(("console", str(exc)))
            self.events.put(("resume-live", None))

        threading.Thread(target=run, daemon=True).start()

    def close(self) -> None:
        try:
            self._save_notes()
        except Exception:
            pass
        self._finish_log()
        self.link.stop.set()
        if self.live_thread and self.live_thread.is_alive():
            self.live_thread.join(timeout=2)
        self.link.close()
        self.root.destroy()


def link_ports() -> list[tuple[str, str]]:
    from serial.tools import list_ports

    found = []
    for port in list_ports.comports():
        label = port.device if not port.description or port.description == port.device else f"{port.device}  {port.description}"
        found.append((port.device, label))
    return found


def run() -> None:
    App().run()
