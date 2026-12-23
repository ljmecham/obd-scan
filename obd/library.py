"""Index saved drive logs and summarize the channels a wrench cares about."""

from __future__ import annotations

import json
import os
from typing import Optional

from obd.logbook import load_csv
from obd.paths import logs_dir
from obd.vin import profile_slug

KEY_CHANNELS = (
    ("coolant", ("coolant",)),
    ("tft", ("transmission fluid", "tft")),
    ("rpm", ("engine speed", "rpm")),
    ("battery", ("battery", "module voltage")),
)


def _sidecar_duration(meta: dict) -> float:
    try:
        return float(meta.get("duration_s") or 0)
    except (TypeError, ValueError):
        return 0.0


def format_duration(seconds: float) -> str:
    try:
        value = float(seconds or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value < 60:
        return f"{value:.1f}s" if value < 10 else f"{value:.0f}s"
    minutes = int(value // 60)
    rest = int(value % 60)
    return f"{minutes}:{rest:02d}"


def sidecar_path(csv_path: str) -> str:
    return os.path.splitext(csv_path)[0] + ".json"


def write_sidecar(csv_path: str, meta: dict) -> str:
    path = sidecar_path(csv_path)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(meta, handle, indent=2)
    return path


def read_sidecar(csv_path: str) -> dict:
    path = sidecar_path(csv_path)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _column(fields: list[str], needles: tuple[str, ...]) -> str:
    lowered = [(name, name.lower()) for name in fields]
    for needle in needles:
        for name, low in lowered:
            if needle in low:
                return name
    return ""


def channel_stats(rows: list[dict], field: str) -> Optional[dict]:
    values = []
    for row in rows:
        try:
            values.append(float(row.get(field) or ""))
        except (TypeError, ValueError):
            continue
    if not values:
        return None
    return {
        "min": min(values),
        "max": max(values),
        "avg": sum(values) / len(values),
        "count": len(values),
    }


def summarize_log(path: str) -> dict:
    fields, rows = load_csv(path)
    meta = read_sidecar(path)
    duration = 0.0
    if rows:
        try:
            duration = float(rows[-1].get("time_s") or 0)
        except ValueError:
            duration = 0.0
    stats = {}
    for key, needles in KEY_CHANNELS:
        column = _column(fields, needles)
        if column:
            item = channel_stats(rows, column)
            if item:
                stats[key] = item
    vehicle = meta.get("vehicle") or meta.get("profile") or _vehicle_from_name(path)
    return {
        "path": path,
        "name": os.path.basename(path),
        "vehicle": vehicle,
        "vin": meta.get("vin") or "",
        "year": meta.get("year") or "",
        "make": meta.get("make") or "",
        "model": meta.get("model") or "",
        "started": meta.get("started") or _started_from_name(path),
        "duration_s": max(duration, _sidecar_duration(meta)),
        "samples": len(rows),
        "stats": stats,
        "note": meta.get("note") or "",
    }


def _vehicle_from_name(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    if "_" in stem:
        return stem.split("_", 1)[0].replace("-", " ")
    if "-" in stem:
        return stem.rsplit("-", 2)[0].replace("_", " ")
    return stem


def _started_from_name(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    parts = stem.split("_")
    if len(parts) >= 3:
        return f"{parts[-2]} {parts[-1].replace('-', ':')}"
    return ""


def list_logs(directory: Optional[str] = None) -> list[dict]:
    folder = directory or logs_dir()
    if not os.path.isdir(folder):
        return []
    found = []
    for name in os.listdir(folder):
        if not name.lower().endswith(".csv"):
            continue
        path = os.path.join(folder, name)
        try:
            found.append(summarize_log(path))
        except (OSError, ValueError):
            continue
    found.sort(key=lambda item: item.get("started") or item["name"], reverse=True)
    return found


def group_by_vehicle(entries: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for item in entries:
        grouped.setdefault(item.get("vehicle") or "Unknown", []).append(item)
    return grouped


def format_stat(stats: dict, key: str) -> str:
    item = (stats or {}).get(key)
    if not item:
        return ""
    return f"{item['min']:.0f}/{item['avg']:.0f}/{item['max']:.0f}"


def log_filename(vehicle_name: str, stamp: str) -> str:
    return f"{profile_slug(vehicle_name)}_{stamp}.csv"
