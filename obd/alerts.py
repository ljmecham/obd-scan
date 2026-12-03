"""Rate-limited driving chimes. Windows uses winsound; everywhere else uses the Tk bell."""

from __future__ import annotations

import time
from typing import Callable, Optional


def play_tone(root=None, frequency: int = 880, duration_ms: int = 160) -> str:
    """Play one short tone. Never raises, including on headless Linux."""
    try:
        import winsound

        winsound.Beep(int(frequency), int(duration_ms))
        return "winsound"
    except Exception:
        pass
    if root is not None:
        try:
            root.bell()
            return "bell"
        except Exception:
            return "silent"
    return "silent"


class AlertChime:
    """Play at most one tone per condition during the cooldown window."""

    def __init__(self, cooldown: float = 45.0, player: Optional[Callable[[], object]] = None, clock: Optional[Callable[[], float]] = None):
        self.cooldown = float(cooldown)
        self.player = player or (lambda: play_tone(None))
        self.clock = clock or time.monotonic
        self.last: dict[str, float] = {}

    def due(self, key: str, now: Optional[float] = None) -> bool:
        moment = self.clock() if now is None else now
        previous = self.last.get(key)
        if previous is None:
            return True
        return (moment - previous) >= self.cooldown

    def notify(self, key: str, now: Optional[float] = None) -> bool:
        moment = self.clock() if now is None else now
        if not self.due(key, moment):
            return False
        self.last[key] = moment
        try:
            self.player()
        except Exception:
            return False
        return True


def _number(readings: dict, pid: str):
    value = readings.get(pid)
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    number = getattr(value, "number", None)
    if isinstance(number, (int, float)):
        return float(number)
    return None


def live_alert_keys(readings: dict, system: str, *, recording: bool = False, dropped: bool = False) -> list[str]:
    """Condition names that should chime for this sample.

    Coolant uses the red gauge limit. Charging chimes only while the engine is
    running and voltage is in the red band. Fuel trim chimes at ±20% or more.
    An adapter dropout chimes only during a recording.
    """
    from obd.derived import alert_level

    readings = readings or {}
    rpm = _number(readings, "0C")
    keys: list[str] = []
    coolant = _number(readings, "05")
    if coolant is not None and alert_level("05", coolant, system, rpm) == "alert":
        keys.append("coolant")
    if rpm is not None and rpm >= 400:
        for pid in ("RV", "42"):
            volts = _number(readings, pid)
            if volts is not None and alert_level(pid, volts, system, rpm) == "alert":
                keys.append("charging")
                break
    for pid in ("DT1", "DT2", "06", "07", "08", "09"):
        trim = _number(readings, pid)
        if trim is not None and abs(trim) >= 20:
            keys.append("fuel-trim")
            break
    if dropped and recording:
        keys.append("dropout")
    return keys
