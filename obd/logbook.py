"""CSV drive logs. One row per sample, written as it happens."""

from __future__ import annotations

import csv
import os
import time
from typing import Iterable, Optional

from obd.link import PIDS, Reading, convert
from obd.paths import logs_dir

SKIP = {"time_s", "iso"}


def column_name(pid: str, system: str) -> str:
    if pid == "RV":
        return "Battery (V)"
    spec = PIDS.get(pid)
    if spec is None:
        return pid
    _value, unit = convert(0.0, spec["unit"], system) if spec["unit"] else (0.0, "")
    if spec["unit"] == "s":
        unit = "s"
    return f"{spec['label']} ({unit})" if unit else spec["label"]


class DriveLog:
    def __init__(self, vehicle: str, units: str, pids: Iterable[str], directory: Optional[str] = None):
        folder = directory or logs_dir()
        os.makedirs(folder, exist_ok=True)
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in vehicle).strip("_") or "vehicle"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.path = os.path.join(folder, f"{safe}-{stamp}.csv")
        self.pids = [pid for pid in pids if pid == "RV" or (pid in PIDS and PIDS[pid]["decode"] is not None)]
        self.names = {pid: column_name(pid, units) for pid in self.pids}
        self.started = time.time()
        self.count = 0
        self._handle = open(self.path, "w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._handle, fieldnames=["time_s", "iso", *self.names.values()])
        self._writer.writeheader()
        self._handle.flush()

    def add(self, readings: list[Reading]) -> None:
        by_pid = {reading.pid: reading for reading in readings}
        if not any(reading.number is not None and reading.pid != "RV" for reading in readings):
            return
        row = {
            "time_s": f"{time.time() - self.started:.2f}",
            "iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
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
