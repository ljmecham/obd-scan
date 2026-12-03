"""Plain-language checks over a recorded drive log."""

from __future__ import annotations

import statistics
from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    code: str
    title: str
    detail: str
    severity: str
    at: str

    def line(self) -> str:
        return f"{self.title} ({self.at}): {self.detail}"


def _column(fields: list[str], *needles: str) -> str:
    """First column whose name contains every needle, case-insensitive."""
    lowered = [(name, name.lower()) for name in fields]
    for name, low in lowered:
        if all(needle.lower() in low for needle in needles):
            return name
    return ""


def _float(row: dict, name: str):
    if not name:
        return None
    try:
        return float(row[name])
    except (KeyError, TypeError, ValueError):
        return None


def _time(row: dict) -> float:
    try:
        return float(row.get("time_s") or 0)
    except (TypeError, ValueError):
        return 0.0


def _clock(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _span(rows: list[dict], start: float, end: float) -> str:
    return f"{_clock(start)}–{_clock(end)}"


def _is_us(fields: list[str]) -> bool:
    blob = " ".join(fields).lower()
    return "(f)" in blob or "(mph)" in blob or "(psi)" in blob


def analyze(rows: list[dict], fields: list[str] | None = None) -> list[Finding]:
    """Flag vacuum-leak, warmup, charging, and flat oxygen patterns.

    ``rows`` are CSV dicts. Missing columns skip that check instead of guessing.
    """
    if not rows:
        return []
    names = list(fields or rows[0].keys())
    us = _is_us(names)
    findings: list[Finding] = []
    findings.extend(_vacuum(rows, names, us))
    findings.extend(_thermostat(rows, names, us))
    findings.extend(_voltage(rows, names))
    findings.extend(_oxygen(rows, names, us))
    return findings


def _trim_column(names: list[str]) -> str:
    total = _column(names, "total fuel trim", "bank 1")
    if total:
        return total
    return _column(names, "short trim", "bank 1")


def _vacuum(rows, names, us: bool) -> list[Finding]:
    trim_name = _trim_column(names)
    speed_name = _column(names, "vehicle speed")
    coolant_name = _column(names, "coolant")
    rpm_name = _column(names, "engine speed")
    load_name = _column(names, "engine load")
    if not trim_name or not speed_name:
        return []
    warm = 170.0 if us else 77.0
    idle_speed = 3.0 if us else 5.0
    cruise_speed = 35.0 if us else 55.0
    idle = []
    cruise = []
    for row in rows:
        trim = _float(row, trim_name)
        speed = _float(row, speed_name)
        coolant = _float(row, coolant_name)
        rpm = _float(row, rpm_name)
        load = _float(row, load_name)
        if trim is None or speed is None:
            continue
        if coolant_name and (coolant is None or coolant < warm):
            continue
        moment = _time(row)
        if speed <= idle_speed and (rpm is None or rpm >= 500):
            idle.append((moment, trim))
        elif speed >= cruise_speed or (load is not None and load >= 45 and speed >= idle_speed):
            cruise.append((moment, trim))
    if len(idle) < 5 or len(cruise) < 5:
        return []
    idle_mean = sum(item[1] for item in idle) / len(idle)
    cruise_mean = sum(item[1] for item in cruise) / len(cruise)
    if idle_mean >= 10 and cruise_mean <= 6 and (idle_mean - cruise_mean) >= 8:
        return [Finding(
            "vacuum-leak",
            "Unmetered air / vacuum leak pattern",
            (
                f"Warm-idle {trim_name} averaged {idle_mean:+.1f}% "
                f"and fell to {cruise_mean:+.1f}% in cruise or under load. "
                "Extra air the sensor does not measure is a typical cause."
            ),
            "watch",
            f"idle {_span(rows, idle[0][0], idle[-1][0])}, cruise {_span(rows, cruise[0][0], cruise[-1][0])}",
        )]
    return []


def _thermostat(rows, names, us: bool) -> list[Finding]:
    coolant_name = _column(names, "coolant")
    speed_name = _column(names, "vehicle speed")
    if not coolant_name:
        return []
    samples = [( _time(row), _float(row, coolant_name), _float(row, speed_name) if speed_name else None) for row in rows]
    samples = [item for item in samples if item[1] is not None]
    if len(samples) < 8:
        return []
    cold = 140.0 if us else 60.0
    hot = 180.0 if us else 82.0
    unit = "F" if us else "C"
    findings = []
    start = samples[0][1]
    end_t = samples[-1][0]
    peak = max(item[1] for item in samples)
    if start < cold and end_t >= 8 * 60 and peak < hot:
        findings.append(Finding(
            "slow-warmup",
            "Thermostat / warmup issue",
            (
                f"Coolant started at {start:.0f} {unit} and only reached {peak:.0f} {unit} "
                f"after {_clock(end_t)}. A thermostat that stays open warms up this slowly."
            ),
            "watch",
            f"{_clock(samples[0][0])}–{_clock(end_t)}",
        ))
    # A warm engine that cools off while the car is moving.
    drop = 15.0 if us else 8.0
    cruise_speed = 25.0 if us else 40.0
    warm_cut = 185.0 if us else 85.0
    warm_points = [item for item in samples if item[1] >= warm_cut]
    if warm_points:
        peak_after = max(warm_points, key=lambda item: item[1])
        later = [item for item in samples if item[0] >= peak_after[0] + 30 and item[1] <= peak_after[1] - drop]
        if speed_name:
            later = [item for item in later if item[2] is not None and item[2] >= cruise_speed]
        if later:
            lowest = min(later, key=lambda item: item[1])
            findings.append(Finding(
                "coolant-drop",
                "Thermostat / warmup issue",
                (
                    f"Coolant fell from {peak_after[1]:.0f} {unit} at {_clock(peak_after[0])} "
                    f"to {lowest[1]:.0f} {unit} at {_clock(lowest[0])} while the vehicle was moving."
                ),
                "watch",
                f"{_clock(peak_after[0])}–{_clock(lowest[0])}",
            ))
    return findings


def _voltage(rows, names) -> list[Finding]:
    names_v = _column(names, "battery") or _column(names, "module voltage")
    rpm_name = _column(names, "engine speed")
    if not names_v:
        return []
    running = []
    cranking = []
    for row in rows:
        volts = _float(row, names_v)
        if volts is None:
            continue
        rpm = _float(row, rpm_name) if rpm_name else None
        moment = _time(row)
        if rpm is not None and 40 <= rpm < 450:
            cranking.append((moment, volts))
        elif rpm is None or rpm >= 500:
            if rpm is not None and rpm >= 500:
                running.append((moment, volts))
    findings = []
    if len(running) >= 8:
        values = [item[1] for item in running]
        mid = statistics.median(values)
        if mid < 13.2:
            low = min(running, key=lambda item: item[1])
            findings.append(Finding(
                "low-charge",
                "Charging voltage low",
                (
                    f"Running {names_v} median was {mid:.2f} V "
                    f"(lowest {low[1]:.2f} V at {_clock(low[0])}). "
                    "A charging system that is keeping up is usually above 13.2 V."
                ),
                "alert",
                _span(rows, running[0][0], running[-1][0]),
            ))
        elif mid > 15.2:
            high = max(running, key=lambda item: item[1])
            findings.append(Finding(
                "high-charge",
                "Charging voltage high",
                (
                    f"Running {names_v} median was {mid:.2f} V "
                    f"(highest {high[1]:.2f} V at {_clock(high[0])}). "
                    "Above 15.2 V can overcharge the battery."
                ),
                "alert",
                _span(rows, running[0][0], running[-1][0]),
            ))
    if cranking:
        deepest = min(cranking, key=lambda item: item[1])
        if deepest[1] < 9.6:
            findings.append(Finding(
                "crank-sag",
                "Cranking voltage sag",
                (
                    f"{names_v} fell to {deepest[1]:.2f} V at {_clock(deepest[0])} while the engine was cranking. "
                    "A deep sag points at the battery, the cables, or the starter."
                ),
                "alert",
                _clock(deepest[0]),
            ))
    return findings


def _oxygen(rows, names, us: bool) -> list[Finding]:
    o2_name = ""
    for name in names:
        low = name.lower()
        if "o2 bank 1 sensor 1" in low and "(v)" in low and "trim" not in low:
            o2_name = name
            break
    if not o2_name:
        o2_name = _column(names, "o2 bank 1 sensor 1")
        if o2_name and "trim" in o2_name.lower():
            o2_name = ""
    coolant_name = _column(names, "coolant")
    rpm_name = _column(names, "engine speed")
    if not o2_name:
        return []
    warm = 170.0 if us else 77.0
    window = []
    for row in rows:
        volts = _float(row, o2_name)
        if volts is None:
            continue
        coolant = _float(row, coolant_name) if coolant_name else None
        rpm = _float(row, rpm_name) if rpm_name else None
        if coolant_name and (coolant is None or coolant < warm):
            continue
        if rpm is not None and rpm < 500:
            continue
        window.append((_time(row), volts))
    if len(window) < 20:
        return []
    values = [item[1] for item in window]
    spread = max(values) - min(values)
    spread_std = statistics.pstdev(values) if len(values) > 1 else 0.0
    if spread < 0.08 and spread_std < 0.02:
        return [Finding(
            "flat-o2",
            "Sluggish / stuck O2 sensor",
            (
                f"{o2_name} stayed between {min(values):.3f} V and {max(values):.3f} V "
                f"across {len(values)} warm samples (spread {spread:.3f} V). "
                "A working upstream sensor switches above and below about 0.45 V in closed loop."
            ),
            "watch",
            _span(rows, window[0][0], window[-1][0]),
        )]
    return []
