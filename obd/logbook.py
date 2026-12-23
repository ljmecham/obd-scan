"""CSV drive logs. One row per sample, written as it happens."""

from __future__ import annotations

import csv
import os
import time
from typing import Iterable, Optional

from obd.derived import DERIVED
from obd.link import PIDS, Reading, convert
from obd.packs import ACTIVE
from obd.paths import logs_dir
from obd.tft import TFT_PID, catalog_entry as tft_catalog

SKIP = {"time_s", "iso", "Event"}


def _spec(pid: str) -> Optional[dict]:
    if pid == TFT_PID:
        return tft_catalog()
    if pid in DERIVED:
        return DERIVED[pid]
    if pid in ACTIVE:
        return ACTIVE[pid]
    return PIDS.get(pid)


def column_name(pid: str, system: str) -> str:
    if pid == "RV":
        return "Battery (V)"
    spec = _spec(pid)
    if spec is None:
        return pid
    unit = spec.get("unit") or ""
    if pid == "DFE":
        unit = "mpg" if system == "us" else "L/100km"
    elif unit:
        _value, unit = convert(0.0, unit, system)
        if spec.get("unit") == "s":
            unit = "s"
    return f"{spec['label']} ({unit})" if unit else spec["label"]


def _loggable(pid: str) -> bool:
    if pid == "RV" or pid == TFT_PID or pid in DERIVED or pid in ACTIVE:
        return True
    spec = PIDS.get(pid)
    return bool(spec and spec.get("decode") is not None)


class DriveLog:
    def __init__(
        self,
        vehicle: str,
        units: str,
        pids: Iterable[str],
        directory: Optional[str] = None,
        meta: Optional[dict] = None,
    ):
        from obd.library import log_filename, write_sidecar

        folder = directory or logs_dir()
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        self.path = os.path.join(folder, log_filename(vehicle, stamp))
        self.pids = [pid for pid in pids if _loggable(pid)]
        self.names = {pid: column_name(pid, units) for pid in self.pids}
        self.started = time.time()
        self.count = 0
        self._pending: list[str] = []
        self.meta = dict(meta or {})
        self.meta.setdefault("vehicle", vehicle)
        self.meta.setdefault("units", units)
        self.meta.setdefault("started", time.strftime("%Y-%m-%d %H:%M:%S"))
        self._handle = open(self.path, "w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._handle, fieldnames=["time_s", "iso", *self.names.values(), "Event"])
        self._writer.writeheader()
        self._handle.flush()
        try:
            write_sidecar(self.path, self.meta)
        except OSError:
            pass

    def mark(self, text: str) -> None:
        """Attach a note to the next sample row so it lines up with that timestamp."""
        cleaned = " ".join((text or "").split())
        if cleaned:
            self._pending.append(cleaned)

    def add(self, readings: list[Reading]) -> None:
        by_pid = {reading.pid: reading for reading in readings}
        if not any(reading.number is not None and reading.pid != "RV" for reading in readings):
            return
        row = {
            "time_s": f"{time.time() - self.started:.2f}",
            "iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "Event": "; ".join(self._pending),
        }
        self._pending.clear()
        for pid, name in self.names.items():
            reading = by_pid.get(pid)
            if reading is None or reading.number is None:
                row[name] = ""
            else:
                row[name] = f"{reading.number:.4f}".rstrip("0").rstrip(".")
        self._writer.writerow(row)
        self.count += 1
        self._handle.flush()

    def close(self) -> str:
        try:
            self._handle.close()
        except OSError:
            pass
        try:
            from obd.library import write_sidecar

            self.meta["samples"] = self.count
            self.meta["duration_s"] = round(time.time() - self.started, 2)
            write_sidecar(self.path, self.meta)
        except OSError:
            pass
        return self.path


def load_csv(path: str) -> tuple[list[str], list[dict[str, str]]]:
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fields = [name for name in (reader.fieldnames or []) if name]
        rows = list(reader)
    return fields, rows


def series_points(rows: list[dict[str, str]], name: str) -> list[tuple[float, float]]:
    points = []
    for row in rows:
        try:
            points.append((float(row["time_s"]), float(row[name])))
        except (KeyError, TypeError, ValueError):
            continue
    return points


def compare_logs(
    before_rows: list[dict],
    before_fields: list[str],
    after_rows: list[dict],
    after_fields: list[str],
) -> dict:
    """Side-by-side drive stats. A metric is included only when both logs have that channel."""
    from obd.health import analyze

    before_fields = list(before_fields or (before_rows[0].keys() if before_rows else []))
    after_fields = list(after_fields or (after_rows[0].keys() if after_rows else []))
    rows: list[dict] = []
    duration_before = _duration(before_rows)
    duration_after = _duration(after_rows)
    rows.append(_delta_row(
        "Duration",
        duration_before,
        duration_after,
        _clock(duration_before) if duration_before is not None else "n/a",
        _clock(duration_after) if duration_after is not None else "n/a",
        "{:+.0f} s",
    ))

    idle_before = _mask(before_rows, before_fields, "idle")
    idle_after = _mask(after_rows, after_fields, "idle")
    load_before = _mask(before_rows, before_fields, "load")
    load_after = _mask(after_rows, after_fields, "load")

    short_b, short_a = _shared(before_fields, after_fields, "short trim", "bank 1")
    long_b, long_a = _shared(before_fields, after_fields, "long trim", "bank 1")
    total_b, total_a = _shared(before_fields, after_fields, "total fuel trim", "bank 1")
    _add_trim(rows, "Warm idle STFT", before_rows, short_b, idle_before, after_rows, short_a, idle_after)
    _add_trim(rows, "Warm idle LTFT", before_rows, long_b, idle_before, after_rows, long_a, idle_after)
    if total_b and total_a:
        _add_trim(rows, "Warm idle total fuel trim", before_rows, total_b, idle_before, after_rows, total_a, idle_after)
        cruise_pair = (total_b, total_a)
    elif short_b and long_b and short_a and long_a:
        _add_computed_trim(rows, "Warm idle total fuel trim", before_rows, short_b, long_b, idle_before, after_rows, short_a, long_a, idle_after)
        cruise_pair = None
    else:
        cruise_pair = (short_b, short_a) if short_b and short_a else ("", "")
    if cruise_pair and cruise_pair[0]:
        _add_trim(rows, "Cruise / load fuel trim", before_rows, cruise_pair[0], load_before, after_rows, cruise_pair[1], load_after)
    elif short_b and long_b and short_a and long_a:
        _add_computed_trim(rows, "Cruise / load fuel trim", before_rows, short_b, long_b, load_before, after_rows, short_a, long_a, load_after)

    cool_b, cool_a = _shared_coolant(before_fields, after_fields)
    if cool_b and cool_a:
        rows.append(_warmup_row(before_rows, before_fields, cool_b, after_rows, after_fields, cool_a))
        rows.append(_extreme_row(
            "Coolant max",
            _numbers(before_rows, cool_b),
            _numbers(after_rows, cool_a),
            "max",
            "{:.0f}",
            "{:+.0f}",
        ))

    rail_b, rail_a = _shared_rail(before_fields, after_fields)
    if rail_b and rail_a:
        _add_trim(
            rows, "Fuel rail pressure, idle", before_rows, rail_b, idle_before, after_rows, rail_a, idle_after,
            signed=False, stats=("median",),
        )
        _add_trim(
            rows, "Fuel rail pressure, load", before_rows, rail_b, load_before, after_rows, rail_a, load_after,
            signed=False, stats=("median",),
        )

    volt_b, volt_a = _shared_voltage(before_fields, after_fields)
    if volt_b and volt_a:
        before_volts = _numbers(before_rows, volt_b)
        after_volts = _numbers(after_rows, volt_a)
        for label, how in (("min", "min"), ("median", "median"), ("max", "max")):
            rows.append(_extreme_row(
                f"Battery / charging voltage, {label}",
                before_volts,
                after_volts,
                how,
                "{:.2f}",
                "{:+.2f}",
            ))

    health_before = analyze(before_rows, before_fields)
    health_after = analyze(after_rows, after_fields)
    rows.append({
        "metric": "Health checks",
        "before": _health_text(health_before),
        "after": _health_text(health_after),
        "delta": _health_delta(health_before, health_after),
    })
    return {"rows": rows, "health_before": health_before, "health_after": health_after}


def format_comparison(result: dict) -> str:
    lines = ["Before vs after"]
    for row in result.get("rows") or []:
        lines.append(f"{row['metric']}: {row['before']} -> {row['after']} ({row['delta']})")
    return "\n".join(lines)


def _column(fields: list[str], *needles: str) -> str:
    for name in fields:
        low = name.lower()
        if all(needle.lower() in low for needle in needles):
            return name
    return ""


def _shared(before: list[str], after: list[str], *needles: str) -> tuple[str, str]:
    left = _column(before, *needles)
    right = _column(after, *needles)
    if left and right:
        return left, right
    return "", ""


def _shared_coolant(before: list[str], after: list[str]) -> tuple[str, str]:
    left = next((name for name in before if "coolant" in name.lower() and "sensor 2" not in name.lower()), "")
    right = next((name for name in after if "coolant" in name.lower() and "sensor 2" not in name.lower()), "")
    if left and right:
        return left, right
    return "", ""


def _shared_rail(before: list[str], after: list[str]) -> tuple[str, str]:
    def pick(fields: list[str]) -> str:
        rails = [name for name in fields if "fuel rail" in name.lower()]
        gauge = next((name for name in rails if "gauge" in name.lower()), "")
        return gauge or (rails[0] if rails else "")

    left, right = pick(before), pick(after)
    if left and right:
        return left, right
    return "", ""


def _shared_voltage(before: list[str], after: list[str]) -> tuple[str, str]:
    for needles in (("battery",), ("module voltage",)):
        pair = _shared(before, after, *needles)
        if pair[0]:
            return pair
    return "", ""


def _is_us(fields: list[str]) -> bool:
    blob = " ".join(fields).lower()
    return "(f)" in blob or "(mph)" in blob or "(psi)" in blob


def _numbers(rows: list[dict], name: str) -> list[float]:
    found = []
    if not name:
        return found
    for row in rows:
        try:
            found.append(float(row[name]))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def _duration(rows: list[dict]):
    if not rows:
        return None
    try:
        return max(0.0, float(rows[-1].get("time_s") or 0) - float(rows[0].get("time_s") or 0))
    except (TypeError, ValueError):
        return None


def _clock(seconds) -> str:
    if seconds is None:
        return "n/a"
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _float_row(row: dict, name: str):
    if not name:
        return None
    try:
        return float(row[name])
    except (KeyError, TypeError, ValueError):
        return None


def _mask(rows: list[dict], fields: list[str], regime: str) -> list[bool]:
    us = _is_us(fields)
    warm = 170.0 if us else 77.0
    idle_speed = 3.0 if us else 5.0
    cruise_speed = 35.0 if us else 55.0
    coolant = _shared_coolant(fields, fields)[0]
    speed = _column(fields, "vehicle speed")
    rpm = _column(fields, "engine speed")
    load = _column(fields, "engine load")
    flags = []
    for row in rows:
        temp = _float_row(row, coolant) if coolant else None
        if coolant and (temp is None or temp < warm):
            flags.append(False)
            continue
        speed_value = _float_row(row, speed) if speed else None
        rpm_value = _float_row(row, rpm) if rpm else None
        load_value = _float_row(row, load) if load else None
        if regime == "idle":
            if speed:
                flags.append(speed_value is not None and speed_value <= idle_speed and (rpm_value is None or rpm_value >= 500))
            else:
                flags.append(rpm_value is not None and 500 <= rpm_value <= 1100)
        else:
            moving = speed_value is not None and speed_value >= cruise_speed
            loaded = load_value is not None and load_value >= 45 and (speed_value is None or speed_value > idle_speed)
            flags.append(bool(moving or loaded))
    return flags


def _masked(rows: list[dict], name: str, flags: list[bool]) -> list[float]:
    values = []
    for row, keep in zip(rows, flags):
        if not keep:
            continue
        number = _float_row(row, name)
        if number is not None:
            values.append(number)
    return values


def _stat(values: list[float], how: str):
    if not values:
        return None
    if how == "min":
        return min(values)
    if how == "max":
        return max(values)
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _fmt(value, template: str) -> str:
    if value is None:
        return "n/a"
    return template.format(value)


def _delta_row(metric: str, before, after, before_text: str, after_text: str, delta_template: str) -> dict:
    if before is None or after is None:
        delta = "n/a"
    else:
        delta = delta_template.format(after - before)
    return {"metric": metric, "before": before_text, "after": after_text, "delta": delta}


def _add_trim(
    rows,
    label,
    before_rows,
    before_name,
    before_flags,
    after_rows,
    after_name,
    after_flags,
    places: int = 1,
    signed: bool = True,
    stats: tuple[str, ...] = ("median", "max"),
) -> None:
    if not before_name or not after_name:
        return
    before_values = _masked(before_rows, before_name, before_flags)
    after_values = _masked(after_rows, after_name, after_flags)
    pattern = "{:+.1f}" if signed else "{:.1f}"
    if places != 1:
        pattern = "{:+.2f}" if signed else "{:.2f}"
    delta = "{:+.1f}" if places == 1 else "{:+.2f}"
    for how in stats:
        before = _stat(before_values, how)
        after = _stat(after_values, how)
        rows.append(_delta_row(
            f"{label}, {how}",
            before,
            after,
            _fmt(before, pattern),
            _fmt(after, pattern),
            delta,
        ))


def _computed_values(rows, short_name, long_name, flags) -> list[float]:
    values = []
    for row, keep in zip(rows, flags):
        if not keep:
            continue
        short = _float_row(row, short_name)
        long = _float_row(row, long_name)
        if short is None or long is None:
            continue
        values.append(short + long)
    return values


def _add_computed_trim(rows, label, before_rows, short_b, long_b, before_flags, after_rows, short_a, long_a, after_flags) -> None:
    before_values = _computed_values(before_rows, short_b, long_b, before_flags)
    after_values = _computed_values(after_rows, short_a, long_a, after_flags)
    for how, suffix in (("median", "median"), ("max", "max")):
        before = _stat(before_values, how)
        after = _stat(after_values, how)
        rows.append(_delta_row(
            f"{label}, {suffix}",
            before,
            after,
            _fmt(before, "{:+.1f}"),
            _fmt(after, "{:+.1f}"),
            "{:+.1f}",
        ))


def _warmup_seconds(rows: list[dict], fields: list[str], coolant: str):
    us = _is_us(fields)
    goal = 170.0 if us else 77.0
    start = None
    for row in rows:
        try:
            moment = float(row.get("time_s") or 0)
            temp = float(row[coolant])
        except (KeyError, TypeError, ValueError):
            continue
        if start is None:
            start = moment
        if temp >= goal:
            return max(0.0, moment - start)
    return None


def _warmup_row(before_rows, before_fields, before_name, after_rows, after_fields, after_name) -> dict:
    before = _warmup_seconds(before_rows, before_fields, before_name)
    after = _warmup_seconds(after_rows, after_fields, after_name)
    return _delta_row(
        "Coolant warmup",
        before,
        after,
        _clock(before) if before is not None else "not reached",
        _clock(after) if after is not None else "not reached",
        "{:+.0f} s",
    )


def _extreme_row(metric: str, before_values: list[float], after_values: list[float], how: str, pattern: str, delta_pattern: str) -> dict:
    before = _stat(before_values, how)
    after = _stat(after_values, how)
    return _delta_row(metric, before, after, _fmt(before, pattern), _fmt(after, pattern), delta_pattern)


def _health_text(findings) -> str:
    if not findings:
        return "none"
    return ", ".join(item.title for item in findings)


def _health_delta(before, after) -> str:
    before_codes = {item.code for item in before}
    after_codes = {item.code for item in after}
    cleared = sorted(before_codes - after_codes)
    fresh = sorted(after_codes - before_codes)
    parts = []
    if cleared:
        parts.append("cleared " + ", ".join(cleared))
    if fresh:
        parts.append("new " + ", ".join(fresh))
    if not parts:
        return "same" if before_codes else "none"
    return "; ".join(parts)


def decimate(points: list[tuple[float, float]], buckets: int = 900) -> list[tuple[float, float]]:
    """Keep peaks when a long drive is drawn on screen."""
    if len(points) <= buckets:
        return points
    start, end = points[0][0], points[-1][0]
    if end <= start:
        return points[:buckets]
    width = (end - start) / buckets
    reduced: list[tuple[float, float]] = []
    index = 0
    for bucket in range(buckets):
        right = start + (bucket + 1) * width
        chunk = []
        while index < len(points) and points[index][0] < right:
            chunk.append(points[index])
            index += 1
        if not chunk:
            continue
        low = min(chunk, key=lambda item: item[1])
        high = max(chunk, key=lambda item: item[1])
        ordered = (low, high) if low[0] <= high[0] else (high, low)
        for item in ordered:
            if not reduced or item != reduced[-1]:
                reduced.append(item)
    if points[-1] != reduced[-1]:
        reduced.append(points[-1])
    return reduced
