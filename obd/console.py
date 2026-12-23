"""Raw ELM327 / OBD command console for OEM PID troubleshooting."""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from obd.theme import BG, CARD, FONT, MONO, MUTED, TEXT, TRACK

BLOCKED = {"04", "04\r"}


def normalize_command(text: str) -> str:
    return "".join(ch for ch in (text or "").upper() if ch.isalnum())


def blocked_reason(text: str) -> str:
    command = normalize_command(text)
    if not command:
        return "Type a command such as ATI, 0100, or 22B010."
    if command == "04" or command.startswith("04") and len(command) <= 4:
        return "Clear codes from the Codes tab so a pre-clear snapshot is saved first."
    return ""


class ConsolePage:
    def __init__(self, page: tk.Frame, button, send: Callable[[str], None]):
        self.page = page
        self.send = send
        tools = tk.Frame(page, bg=BG)
        tools.pack(fill="x", padx=16, pady=(8, 4))
        tk.Label(
            tools,
            text="Send a raw adapter or OBD command. Live gauges pause for that one request.",
            bg=BG, fg=MUTED, font=(FONT, 10),
        ).pack(side="left")
        self.log = tk.Text(
            page, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=(MONO, 11),
            wrap="word", padx=12, pady=10, highlightthickness=1, highlightbackground=TRACK,
        )
        self.log.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        row = tk.Frame(page, bg=BG)
        row.pack(fill="x", padx=16, pady=(0, 12))
        self.entry = tk.Entry(
            row, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=(MONO, 12),
            highlightthickness=1, highlightbackground=TRACK,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.entry.bind("<Return>", lambda _e: self._submit())
        button(row, "Send", self._submit, "primary").pack(side="left", padx=(8, 0))
        button(row, "Clear log", self.clear).pack(side="left", padx=(8, 0))
        self.append("Ready. Examples: ATI    0100    010C    22B010    ATSH7E0")

    def _submit(self) -> None:
        text = self.entry.get().strip()
        reason = blocked_reason(text)
        if reason:
            self.append(reason)
            return
        self.entry.delete(0, "end")
        self.append(f"> {text}")
        self.send(text)

    def append(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", (text or "").rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="normal")

    def clear(self) -> None:
        self.log.delete("1.0", "end")
