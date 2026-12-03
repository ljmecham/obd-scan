"""Dark dashboard for live OBD data, codes, and a multi-vehicle garage."""

from __future__ import annotations

import csv
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from obd import garage, link
from obd.chart import ChartPage
from obd.dtcs import explain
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
from obd.logbook import DriveLog
from obd.paths import logs_dir

BG = "#10141a"
PANEL = "#181e27"
CARD = "#1e2631"
TRACK = "#2c3644"
TEXT = "#eef2f6"
MUTED = "#93a0b0"
ACCENT = "#7eb6ff"
OK = "#3dd68c"
WARN = "#e8a838"
BAD = "#ff5c5c"


class Gauge(tk.Frame):
    def __init__(self, master: tk.Widget):
        super().__init__(master, bg=CARD, highlightbackground=TRACK, highlightthickness=1)
        self.canvas = tk.Canvas(self, width=200, height=156, bg=CARD, highlightthickness=0)
        self.canvas.pack()

    def show(self, reading: Reading) -> None:
        canvas = self.canvas
        canvas.delete("all")
        color = _color(reading)
        span = reading.high - reading.low
        fraction = 0.0
        if reading.number is not None and span > 0:
            fraction = max(0.0, min(1.0, (reading.number - reading.low) / span))
        canvas.create_arc(18, 8, 182, 172, start=225, extent=-270, style="arc", outline=TRACK, width=11)
        if fraction > 0:
            canvas.create_arc(18, 8, 182, 172, start=225, extent=-270 * fraction, style="arc", outline=color, width=11)
        size = 18 if len(reading.text) < 14 else 11
        canvas.create_text(100, 78, text=reading.text, fill=TEXT, font=("Segoe UI", size, "bold"))
        canvas.create_text(100, 138, text=reading.label, fill=MUTED, font=("Segoe UI", 10))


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


def _color(reading: Reading) -> str:
    if reading.number is None:
        return ACCENT
    if PIDS.get(reading.pid, {}).get("kind") == "temp":
        hot = 230 if reading.high > 180 else 110
        cold = 140 if reading.high > 180 else 60
        if reading.number >= hot:
            return BAD
        if reading.number < cold:
            return ACCENT
        return OK
    if reading.pid == "RV" and reading.number < 11.0:
        return BAD
    return OK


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
        self.root = tk.Tk()
        self.root.title("OBD dashboard")
        self.root.geometry("1180x760")
        self.root.minsize(980, 640)
        self.root.configure(bg=BG)
        self._style_tree()
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(120, self._drain)
        self.root.after(400, self.connect)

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
        style.map("Dark.Treeview", background=[("selected", "#27405f")], foreground=[("selected", TEXT)])

    def _build(self) -> None:
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        side = tk.Frame(body, bg=PANEL, width=250)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Label(side, text="GARAGE", bg=PANEL, fg=MUTED, font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=14, pady=(16, 6))
        self.vehicle_list = tk.Listbox(
            side, bg=CARD, fg=TEXT, selectbackground="#27405f", selectforeground=TEXT,
            highlightthickness=0, activestyle="none", font=("Segoe UI", 11), bd=0,
        )
        self.vehicle_list.pack(fill="x", padx=12, pady=4)
        self.vehicle_list.bind("<<ListboxSelect>>", self._select_vehicle)
        row = tk.Frame(side, bg=PANEL)
        row.pack(fill="x", padx=12, pady=6)
        self._button(row, "Add", self.add_vehicle).pack(side="left")
        self._button(row, "Rename", self.rename_vehicle).pack(side="left", padx=6)
        self._button(row, "Remove", self.remove_vehicle).pack(side="left")

        tk.Label(side, text="UNITS", bg=PANEL, fg=MUTED, font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=14, pady=(16, 4))
        self.units = tk.StringVar(value=self.data.get("units", "us"))
        unit_row = tk.Frame(side, bg=PANEL)
        unit_row.pack(anchor="w", padx=14)
        for value, label in (("us", "mph / °F"), ("metric", "km/h / °C")):
            tk.Radiobutton(
                unit_row, text=label, variable=self.units, value=value, command=self._save_units,
                bg=PANEL, fg=TEXT, selectcolor=CARD, activebackground=PANEL, activeforeground=TEXT,
                font=("Segoe UI", 10),
            ).pack(anchor="w")

        tk.Label(side, text="NOTES", bg=PANEL, fg=MUTED, font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=14, pady=(16, 4))
        self.notes = tk.Text(side, height=7, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=("Segoe UI", 10), wrap="word")
        self.notes.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.notes.bind("<FocusOut>", lambda _event: self._save_notes())
        self._button(side, "Save notes", self._save_notes).pack(anchor="w", padx=12, pady=(0, 14))

        main = tk.Frame(body, bg=BG)
        main.pack(side="left", fill="both", expand=True)

        bar = tk.Frame(main, bg=BG)
        bar.pack(fill="x", padx=16, pady=(14, 6))
        self.port = tk.StringVar(value=self.data.get("port", "COM3"))
        self.port_box = ttk.Combobox(bar, textvariable=self.port, width=36, state="readonly")
        self.port_box.pack(side="left")
        self._button(bar, "Refresh", self.refresh_ports).pack(side="left", padx=8)
        tk.Label(bar, text="Protocol", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left", padx=(8, 4))
        self.protocol = tk.StringVar(value=protocol_label(self._selected().get("protocol", "")))
        self.protocol_box = ttk.Combobox(
            bar, textvariable=self.protocol, width=22, state="readonly",
            values=[label for _code, label in PROTOCOL_OPTIONS],
        )
        self.protocol_box.pack(side="left")
        self.protocol_box.bind("<<ComboboxSelected>>", self._save_protocol)
        self.connect_button = self._button(bar, "Connect", self.connect)
        self.connect_button.pack(side="left", padx=(8, 0))
        self._button(bar, "Disconnect", self.disconnect).pack(side="left", padx=8)

        self.alert = tk.Label(main, text="", bg=BG, fg=BAD, font=("Segoe UI", 14, "bold"), anchor="w")
        self.alert.pack(fill="x", padx=16)
        self.status = tk.Label(main, text="Choose a cable and connect.", bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w")
        self.status.pack(fill="x", padx=16, pady=(2, 8))

        tabs = tk.Frame(main, bg=BG)
        tabs.pack(fill="x", padx=16)
        self.tab_buttons = {}
        self.pages = {}
        for name in ("Dashboard", "Codes", "Readiness", "Freeze frame", "Monitors", "Vehicle", "Charts"):
            button = tk.Button(
                tabs, text=name, command=lambda n=name: self.show_tab(n),
                bg=PANEL, fg=MUTED, activebackground=CARD, activeforeground=TEXT,
                bd=0, padx=12, pady=6, font=("Segoe UI", 10),
            )
            button.pack(side="left", padx=(0, 4))
            self.tab_buttons[name] = button
            page = tk.Frame(main, bg=BG)
            self.pages[name] = page
        self._build_dashboard(self.pages["Dashboard"])
        self._build_codes(self.pages["Codes"])
        self._build_readiness(self.pages["Readiness"])
        self._build_freeze(self.pages["Freeze frame"])
        self._build_monitors(self.pages["Monitors"])
        self._build_vehicle(self.pages["Vehicle"])
        self.charts = ChartPage(self.pages["Charts"], self._button)
        self.show_tab("Dashboard")
        self.refresh_ports()
        self.refresh_vehicles()

    def _build_dashboard(self, page: tk.Frame) -> None:
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=(8, 0))
        self._button(tools, "Choose gauges", self.choose_gauges).pack(side="left")
        self.engine_note = tk.Label(tools, text="", bg=BG, fg=WARN, font=("Segoe UI", 10))
        self.engine_note.pack(side="left", padx=12)

        log_bar = tk.Frame(page, bg=BG)
        log_bar.pack(fill="x", padx=16, pady=(8, 0))
        self.start_button = tk.Button(
            log_bar, text="Start recording", command=self._start_record,
            bg="#1d6b45", fg=TEXT, activebackground="#2e8b5a", activeforeground=TEXT,
            bd=0, padx=12, pady=6, font=("Segoe UI", 10, "bold"),
        )
        self.start_button.pack(side="left")
        self.stop_button = tk.Button(
            log_bar, text="Stop recording", command=self._stop_record,
            bg="#7a3030", fg=TEXT, activebackground="#9a4040", activeforeground=TEXT,
            bd=0, padx=12, pady=6, font=("Segoe UI", 10, "bold"), state="disabled",
        )
        self.stop_button.pack(side="left", padx=8)
        self._button(log_bar, "Chart the last log", self._chart_last).pack(side="left", padx=(8, 0))
        self._button(log_bar, "Open logs folder", self._open_logs).pack(side="left", padx=8)
        tk.Label(log_bar, text="Samples per second", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left", padx=(16, 6))
        self.rate_var = tk.StringVar(value="1")
        rate_box = ttk.Combobox(
            log_bar, textvariable=self.rate_var, width=6, state="readonly",
            values=("0.2", "0.5", "1", "2", "5", "10"),
        )
        rate_box.pack(side="left")
        self.log_label = tk.Label(
            page, text="Not recording. One sample per second is a good default for a drive.",
            bg=BG, fg=MUTED, font=("Segoe UI", 10), justify="left", anchor="w",
        )
        self.log_label.pack(fill="x", padx=16, pady=(6, 0))

        self.dash_canvas = tk.Canvas(page, bg=BG, highlightthickness=0)
        scroll = tk.Scrollbar(page, command=self.dash_canvas.yview)
        self.dash_canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.dash_canvas.pack(side="left", fill="both", expand=True, padx=(16, 0), pady=8)
        self.gauge_host = tk.Frame(self.dash_canvas, bg=BG)
        self.dash_window = self.dash_canvas.create_window((0, 0), window=self.gauge_host, anchor="nw")
        self.gauge_host.bind("<Configure>", lambda _e: self.dash_canvas.configure(scrollregion=self.dash_canvas.bbox("all")))
        self.dash_canvas.bind("<Configure>", lambda event: self.dash_canvas.itemconfigure(self.dash_window, width=event.width))
        self.dash_canvas.bind_all("<MouseWheel>", self._wheel)

    def _build_codes(self, page: tk.Frame) -> None:
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=8)
        self._button(tools, "Read codes", self.read_codes).pack(side="left")
        self._button(tools, "Clear codes", self.clear_codes).pack(side="left", padx=8)
        self.code_text = self._text(page)
        self.code_text.pack(fill="both", expand=True, padx=16, pady=(0, 12))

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

    def _text(self, page: tk.Frame) -> tk.Text:
        widget = tk.Text(page, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=("Consolas", 11), wrap="word", padx=12, pady=10)
        return widget

    def _tree(self, page: tk.Frame, columns: tuple[str, ...], headings: tuple[str, ...]) -> ttk.Treeview:
        tree = ttk.Treeview(page, columns=columns, show="headings", style="Dark.Treeview")
        for column, heading in zip(columns, headings):
            tree.heading(column, text=heading)
            tree.column(column, width=160, anchor="w")
        return tree

    def _button(self, parent: tk.Widget, text: str, command) -> tk.Button:
        return tk.Button(
            parent, text=text, command=command, bg="#243044", fg=TEXT, activebackground="#34506f",
            activeforeground=TEXT, bd=0, padx=12, pady=6, font=("Segoe UI", 10),
        )

    def show_tab(self, name: str) -> None:
        for key, page in self.pages.items():
            if key == name:
                page.pack(fill="both", expand=True)
                self.tab_buttons[key].configure(fg=TEXT, bg=CARD)
            else:
                page.pack_forget()
                self.tab_buttons[key].configure(fg=MUTED, bg=PANEL)

    def _wheel(self, event) -> None:
        if self.pages["Dashboard"].winfo_ismapped():
            self.dash_canvas.yview_scroll(int(-event.delta / 120), "units")

    def refresh_ports(self) -> None:
        ports = link_ports()
        labels = [label for _device, label in ports]
        self.port_map = {label: device for device, label in ports}
        self.port_box["values"] = labels
        current = self.port.get()
        if current not in labels:
            preferred = next((label for label in labels if "COM3" in label or "USB SERIAL" in label.upper() or "FTDI" in label.upper()), labels[0] if labels else "")
            self.port.set(preferred)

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
        self._rebuild_gauges()

    def _load_notes(self) -> None:
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", self._selected().get("notes", ""))

    def _save_notes(self) -> None:
        self._selected()["notes"] = self.notes.get("1.0", "end").strip()
        garage.save(self.data)

    def _save_units(self) -> None:
        self.unit_name = self.units.get()
        self.data["units"] = self.unit_name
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
            self.link.open(port)
            facts = self.link.initialize(prefer)
            garage.assign_dashboard(self._selected(), facts.supported)
            garage.save(self.data)
            self.events.put(("facts", facts))
            # Codes, readiness, and the freeze frame are useful, but a 2001
            # PCM can reject the newer requests. Live data still starts.
            try:
                self.events.put(("codes", self.link.read_codes()))
            except ScanError as exc:
                self.events.put(("status", f"Connected. Trouble codes were not read. {exc}"))
            try:
                self.events.put(("ready", self.link.read_readiness()))
            except ScanError:
                pass
            try:
                self.events.put(("freeze", self.link.read_freeze(system)))
            except ScanError:
                pass
            self.events.put(("connected", port))
            self._start_live()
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
                lambda: list(self._selected().get("dashboard") or garage.DEFAULT_DASH),
                lambda: self.unit_name,
                lambda batch: self.events.put(("live", batch)),
                lambda msg: self.events.put(("link-lost", msg)),
                lambda msg: self.events.put(("wait", msg)),
                period=lambda: self.rate_var.get(),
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
        self._finish_log()
        self.connect_button.configure(state="normal")
        self.status.configure(text="Disconnected.")
        self.engine_note.configure(text="")

    def read_codes(self) -> None:
        if not self.connected:
            return
        threading.Thread(target=self._codes_worker, daemon=True).start()

    def _codes_worker(self) -> None:
        try:
            self.events.put(("codes", self.link.read_codes()))
            self.events.put(("ready", self.link.read_readiness()))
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
            f"Clear stored and pending codes on {name}?\n\nThe freeze frame is erased with them. "
            "A permanent code stays until the car completes that monitor and it passes.",
        ):
            return

        def run() -> None:
            try:
                self.link.clear_codes()
                self.events.put(("codes", self.link.read_codes()))
                self.events.put(("status", "Codes cleared. Permanent codes can remain."))
            except ScanError as exc:
                self.events.put(("error", str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def choose_gauges(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("Dashboard gauges")
        window.configure(bg=PANEL)
        window.geometry("480x640")
        selected = set(self._selected().get("dashboard") or [])
        variables = {}
        snap = {"on": False}
        bar = tk.Frame(window, bg=PANEL)
        bar.pack(side="bottom", fill="x")
        holder = tk.Frame(window, bg=PANEL)
        canvas = tk.Canvas(window, bg=PANEL, highlightthickness=0)
        scroll = tk.Scrollbar(window, command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.create_window((0, 0), window=holder, anchor="nw")
        holder.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        supported = self.link.facts.supported
        for pid, spec in PIDS.items():
            if supported and not is_available(pid, supported):
                continue
            var = tk.BooleanVar(value=pid in selected)
            variables[pid] = var
            tk.Checkbutton(
                holder, text=spec["label"], variable=var, bg=PANEL, fg=TEXT, selectcolor=CARD,
                activebackground=PANEL, activeforeground=TEXT, font=("Segoe UI", 10), anchor="w",
            ).pack(fill="x", padx=12, pady=1)

        def select_all() -> None:
            for var in variables.values():
                var.set(True)
            snap["on"] = True

        def save() -> None:
            all_checked = bool(variables) and all(var.get() for var in variables.values())
            # Every box checked means "show whatever this vehicle supports",
            # which is also what Select all supported does. A partial selection
            # is a manual layout and stays put on the next connection.
            if all_checked and (snap["on"] or garage.layout_is_automatic(self._selected())):
                if supported:
                    order = [pid for pid in channels_for(supported, garage.DEFAULT_DASH) if pid in variables]
                else:
                    order = [pid for pid, var in variables.items() if var.get()]
                self._selected()["dashboard_custom"] = False
            else:
                order = [pid for pid in (self._selected().get("dashboard") or []) if variables.get(pid) and variables[pid].get()]
                for pid, var in variables.items():
                    if var.get() and pid not in order:
                        order.append(pid)
                self._selected()["dashboard_custom"] = True
            self._selected()["dashboard"] = order
            garage.save(self.data)
            self._rebuild_gauges()
            if self.connected:
                self.disconnect()
                self.connect()
            window.destroy()

        tk.Button(
            bar, text="Select all supported", command=select_all, bg="#243044", fg=TEXT,
            bd=0, padx=12, pady=6, font=("Segoe UI", 10),
        ).pack(side="left", padx=12, pady=12)
        tk.Button(
            bar, text="Save", command=save, bg="#243044", fg=TEXT,
            bd=0, padx=12, pady=6, font=("Segoe UI", 10),
        ).pack(side="left", pady=12)

    def _visible_pids(self) -> list[str]:
        supported = self.link.facts.supported
        chosen = self._selected().get("dashboard") or garage.DEFAULT_DASH
        return [pid for pid in chosen if is_available(pid, supported)]

    def _sample_rate_text(self) -> str:
        try:
            rate = float(self.rate_var.get())
        except ValueError:
            rate = 1.0
        if rate == 1:
            return "1 sample per second"
        return f"{rate:g} samples per second"

    def _start_record(self) -> None:
        if self.drive is not None:
            return
        if not self.connected:
            messagebox.showinfo("Record", "Connect to the car first, then start the recording.")
            return
        self._finish_log()
        self.drive = DriveLog(self._selected()["name"], self.unit_name, self._visible_pids())
        self.recording = True
        self._set_record_buttons()
        self.log_label.configure(text=f"Recording at {self._sample_rate_text()}\n{self.drive.path}")

    def _stop_record(self) -> None:
        path = self._finish_log()
        if path:
            self.log_label.configure(text=f"Saved\n{path}")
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

    def _open_logs(self) -> None:
        os.startfile(logs_dir())

    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "facts":
                    self._show_facts(payload)
                elif kind == "codes":
                    self.codes = payload
                    self._show_codes(payload)
                elif kind == "ready":
                    self._show_ready(payload)
                elif kind == "freeze":
                    self._show_freeze(*payload)
                elif kind == "connected":
                    self.connected = True
                    self.connect_button.configure(state="normal")
                    self._rebuild_gauges()
                    extra = getattr(self, "channel_summary", "")
                    text = f"Connected on {payload}. Live data is running."
                    if extra:
                        text = f"{text} {extra}"
                    self.status.configure(text=text)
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
                elif kind == "status":
                    self.status.configure(text=payload)
                elif kind == "link-lost":
                    self.status.configure(text=payload)
                    self.connected = False
                elif kind == "connect-error":
                    self.connected = False
                    self.connect_button.configure(state="normal")
                    self.status.configure(text="Not connected.")
                    self.alert.configure(text="")
                    messagebox.showwarning("OBD", payload)
                elif kind == "error":
                    self.status.configure(text=payload)
                    messagebox.showwarning("OBD", payload)
        except queue.Empty:
            pass
        self.root.after(100, self._drain)

    def _show_facts(self, facts) -> None:
        vehicle = self._selected()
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
        lines = [
            f"Adapter     {facts.adapter}",
            f"Protocol    {facts.protocol}  ({how})",
            f"Voltage     {facts.voltage:.1f} V" if facts.voltage is not None else "Voltage     not reported",
            f"VIN         {vin_line}",
            f"Model year  {year or 'not in the VIN'}",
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
        stored = report["stored"]
        mil = "ON" if report["mil"]["on"] else "OFF"
        if stored:
            self.alert.configure(text="Check engine  " + "   ".join(hit.code for hit in stored))
        elif report["mil"]["on"]:
            self.alert.configure(text="Check engine light is on")
        else:
            self.alert.configure(text="No stored codes", fg=OK)
            self.alert.configure(fg=BAD if report["mil"]["on"] or stored else OK)
        if stored or report["mil"]["on"]:
            self.alert.configure(fg=BAD)
        blocks = [f"Check engine light: {mil}", f"Count reported by the computer: {report['mil']['count']}", ""]
        for title, key in (("Stored codes. These turned the light on.", "stored"),
                           ("Pending codes. Seen, but not stored yet.", "pending"),
                           ("Permanent codes. They stay until the monitor passes.", "permanent")):
            blocks.append(title)
            hits = report[key]
            if not hits:
                blocks.append("  (none)")
            for hit in hits:
                blocks.append(f"  {hit.code}   {hit.category}")
                blocks.append(f"  {hit.meaning}")
                blocks.append(f"  module {hit.ecu}")
                blocks.append("")
        blocks.append("Clearing codes also clears the freeze frame. A permanent code can remain.")
        self._set_text(self.code_text, "\n".join(blocks))

    def _show_ready(self, rows) -> None:
        for item in self.ready_tree.get_children():
            self.ready_tree.delete(item)
        grouped: dict[str, dict] = {}
        for row in rows:
            slot = grouped.setdefault(row.name, {})
            if not row.supported:
                slot[row.cycle] = "not supported"
            elif row.complete:
                slot[row.cycle] = "complete"
            else:
                slot[row.cycle] = "not complete"
        for name, slot in grouped.items():
            since = slot.get("since codes cleared", "")
            cycle = slot.get("this drive cycle", "")
            tag = "bad" if "not complete" in (since, cycle) and since != "not supported" else ""
            if since == "not complete":
                tag = "bad"
            self.ready_tree.insert("", "end", values=(name, since, cycle), tags=(tag,))

    def _show_freeze(self, code, readings) -> None:
        lines = ["Snapshot saved when the fault was stored.", ""]
        if code:
            lines.append(f"Code    {code}")
            lines.append(explain(code))
            lines.append("")
        else:
            lines.append("No freeze frame is stored.")
            lines.append("")
        for reading in readings:
            lines.append(f"{reading.label:<24} {reading.text}")
        if code and not readings:
            lines.append("The computer did not send the sensor snapshot with this code.")
        self._set_text(self.freeze_text, "\n".join(lines))

    def _show_monitors(self, rows) -> None:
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

    def _rebuild_gauges(self) -> None:
        for child in self.gauge_host.winfo_children():
            child.destroy()
        self.gauges.clear()
        supported = self.link.facts.supported
        chosen = self._selected().get("dashboard") or garage.DEFAULT_DASH
        visible = [pid for pid in chosen if is_available(pid, supported)]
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
                bg=BG, fg=MUTED, font=("Segoe UI", 12),
            ).pack(anchor="w", pady=20)
            return
        for index, pid in enumerate(visible):
            gauge = Gauge(self.gauge_host)
            gauge.grid(row=index // 4, column=index % 4, padx=8, pady=8, sticky="nsew")
            self.gauges[pid] = gauge
            if pid in self.latest:
                gauge.show(self.latest[pid])
            else:
                spec = PIDS[pid]
                gauge.show(Reading(pid, spec["label"], "--", None, spec["low"] or 0, spec["high"] or 1))

    def _apply_live(self, batch: list[Reading], record: bool = False) -> None:
        rpm = next((reading.number for reading in batch if reading.pid == "0C"), None)
        if rpm is None and "0C" in self.latest and self.latest["0C"].number is not None:
            rpm = self.latest["0C"].number
        for reading in batch:
            reading = _while_engine_off(reading, rpm)
            self.latest[reading.pid] = reading
            gauge = self.gauges.get(reading.pid)
            if gauge is not None:
                gauge.show(reading)
        has_engine_data = any(reading.pid != "RV" for reading in batch)
        if not has_engine_data:
            self._mark_stale()
            return
        if rpm is not None and rpm < 1:
            self.engine_note.configure(text="Engine is off, key is on. Temperatures and pressures keep updating.")
        elif rpm is not None:
            self.engine_note.configure(text="Engine is running.")
        # A slow pre-CAN sweep updates gauges as each PID arrives. The CSV gets
        # one row when that sweep finishes, so a long cycle is still one sample.
        if record and self.drive is not None:
            self.drive.add(batch)
            self.log_label.configure(
                text=f"Recording  {self.drive.count} samples at {self._sample_rate_text()}\n{self.drive.path}"
            )

    def _mark_stale(self) -> None:
        for pid, gauge in self.gauges.items():
            old = self.latest.get(pid)
            label = old.label if old else PIDS.get(pid, {}).get("label", pid)
            low = old.low if old else 0
            high = old.high if old else 1
            gauge.show(Reading(pid, label, "no data", None, low, high))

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
