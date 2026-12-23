"""Resizable, searchable, categorized dashboard gauge picker."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Iterable

from obd.catalog import CATEGORIES, GAUGE_PRESETS, grouped, label_for, preset_pids
from obd.layout import ScrollRegion, picker_columns
from obd.theme import ACCENT, BG, CARD, FONT, MUTED, PANEL, RAISED, TEXT, TRACK


class GaugePicker:
    """Modal window. ``on_save(order, automatic)`` receives the chosen PID order."""

    def __init__(
        self,
        master: tk.Misc,
        pids: Iterable[str],
        selected: Iterable[str],
        on_save: Callable[[list[str], bool], None],
        *,
        automatic: bool = False,
    ):
        self.pids = list(pids)
        self.selected = set(selected)
        self.on_save = on_save
        self.automatic = automatic
        self.variables: dict[str, tk.BooleanVar] = {}
        self._cols = 0
        self.window = tk.Toplevel(master)
        self.window.title("Dashboard gauges")
        self.window.configure(bg=BG)
        self.window.geometry("980x700")
        self.window.minsize(720, 520)
        self.window.transient(master)
        try:
            self.window.grab_set()
        except tk.TclError:
            pass

        header = tk.Frame(self.window, bg=PANEL, highlightbackground=TRACK, highlightthickness=1)
        header.pack(fill="x", padx=12, pady=(12, 8))
        tk.Label(header, text="Choose gauges", bg=PANEL, fg=TEXT, font=(FONT, 14, "bold")).pack(
            anchor="w", padx=12, pady=(10, 2)
        )
        tk.Label(
            header,
            text="Search or pick a category. The list fills the window and scrolls with the wheel.",
            bg=PANEL, fg=MUTED, font=(FONT, 10),
        ).pack(anchor="w", padx=12, pady=(0, 8))

        filters = tk.Frame(header, bg=PANEL)
        filters.pack(fill="x", padx=12, pady=(0, 10))
        tk.Label(filters, text="Search", bg=PANEL, fg=MUTED, font=(FONT, 10)).pack(side="left")
        self.query = tk.StringVar()
        entry = tk.Entry(
            filters, textvariable=self.query, bg=CARD, fg=TEXT, insertbackground=TEXT,
            bd=0, font=(FONT, 11), highlightthickness=1, highlightbackground=TRACK,
        )
        entry.pack(side="left", fill="x", expand=True, padx=(8, 12), ipady=4)
        self.query.trace_add("write", lambda *_a: self._rebuild())
        tk.Label(filters, text="Category", bg=PANEL, fg=MUTED, font=(FONT, 10)).pack(side="left")
        self.category = tk.StringVar(value="All")
        box = ttk.Combobox(
            filters, textvariable=self.category, width=18, state="readonly",
            values=("All", *CATEGORIES),
        )
        box.pack(side="left", padx=(8, 0))
        box.bind("<<ComboboxSelected>>", lambda _e: self._rebuild())

        self.region = ScrollRegion(self.window, bg=BG, stretch=True, on_resize=self._resized)
        self.region.frame.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        bar = tk.Frame(self.window, bg=PANEL, highlightbackground=TRACK, highlightthickness=1)
        bar.pack(fill="x", side="bottom")
        self.count = tk.Label(bar, text="", bg=PANEL, fg=MUTED, font=(FONT, 10))
        self.count.pack(side="left", padx=12, pady=12)
        self._button(bar, "Select all", self.select_all).pack(side="left", padx=(0, 6), pady=10)
        self._button(bar, "Clear", self.clear).pack(side="left", padx=(0, 6), pady=10)
        for key, spec in GAUGE_PRESETS.items():
            self._button(bar, spec["label"], lambda k=key: self.apply_preset(k)).pack(side="left", padx=(0, 6), pady=10)
        self._button(bar, "Cancel", self.window.destroy).pack(side="right", padx=12, pady=10)
        self._button(bar, "Save", self.save, primary=True).pack(side="right", pady=10)

        for pid in self.pids:
            self.variables[pid] = tk.BooleanVar(value=pid in self.selected or (automatic and not self.selected))
        if automatic and not selected:
            for var in self.variables.values():
                var.set(True)
        self._rebuild()
        entry.focus_set()
        self.window.bind("<Escape>", lambda _e: self.window.destroy())
        self.window.protocol("WM_DELETE_WINDOW", self.window.destroy)

    def _button(self, parent, text, command, primary: bool = False) -> tk.Button:
        bg, fg = (ACCENT, "#0b1220") if primary else (RAISED, TEXT)
        return tk.Button(
            parent, text=text, command=command, bg=bg, fg=fg, activebackground=bg,
            activeforeground=fg, bd=0, padx=12, pady=6, font=(FONT, 10),
            highlightthickness=0, cursor="hand2",
        )

    def _resized(self, width: int) -> None:
        cols = picker_columns(width)
        if cols != self._cols:
            self._rebuild()

    def _rebuild(self) -> None:
        inner = self.region.inner
        for child in inner.winfo_children():
            child.destroy()
        width = max(self.region.canvas.winfo_width(), 680)
        cols = picker_columns(width)
        self._cols = cols
        groups = grouped(self.pids, self.query.get(), self.category.get())
        if not groups:
            tk.Label(inner, text="No gauges match that search.", bg=BG, fg=MUTED, font=(FONT, 11)).pack(
                anchor="w", padx=12, pady=16
            )
            self._refresh_count()
            self.region.refresh_wheel()
            return
        for name, pids in groups:
            tk.Label(inner, text=name.upper(), bg=BG, fg=MUTED, font=(FONT, 9, "bold")).pack(
                anchor="w", padx=8, pady=(12, 4)
            )
            grid = tk.Frame(inner, bg=BG)
            grid.pack(fill="x", padx=4)
            for index, pid in enumerate(pids):
                card = tk.Frame(grid, bg=CARD, highlightbackground=TRACK, highlightthickness=1)
                card.grid(row=index // cols, column=index % cols, padx=6, pady=4, sticky="nsew")
                tk.Checkbutton(
                    card, text=label_for(pid), variable=self.variables[pid],
                    command=self._refresh_count, bg=CARD, fg=TEXT, selectcolor=PANEL,
                    activebackground=CARD, activeforeground=TEXT, font=(FONT, 10),
                    anchor="w", justify="left", wraplength=max(160, width // cols - 48),
                ).pack(fill="x", padx=8, pady=6)
            for column in range(cols):
                grid.columnconfigure(column, weight=1)
        self._refresh_count()
        self.region.refresh_wheel()
        self.region.scroll_to_top()

    def _refresh_count(self) -> None:
        chosen = sum(1 for var in self.variables.values() if var.get())
        self.count.configure(text=f"{chosen} of {len(self.variables)} selected")

    def select_all(self) -> None:
        for var in self.variables.values():
            var.set(True)
        self.automatic = True
        self._refresh_count()

    def clear(self) -> None:
        for var in self.variables.values():
            var.set(False)
        self.automatic = False
        self._refresh_count()

    def apply_preset(self, key: str) -> None:
        wanted = set(preset_pids(key, self.pids))
        for pid, var in self.variables.items():
            var.set(pid in wanted)
        self.automatic = False
        self._refresh_count()

    def chosen_order(self) -> list[str]:
        previous = [pid for pid in self.selected if self.variables.get(pid) and self.variables[pid].get()]
        for pid in self.pids:
            if self.variables[pid].get() and pid not in previous:
                previous.append(pid)
        return previous

    def save(self) -> None:
        order = self.chosen_order()
        all_checked = bool(self.variables) and all(var.get() for var in self.variables.values())
        self.on_save(order, all_checked)
        self.window.destroy()
