"""Local code-scan history. One JSON file in the app data directory, never in git."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Optional

from obd.paths import data_dir

_LOCK = threading.Lock()
EVENTS = ("scan", "pre-clear", "cleared")


def history_path() -> str:
    return os.path.join(data_dir(), "history.json")


def empty_store() -> dict:
    return {"entries": []}


def load(path: Optional[str] = None) -> dict:
    target = path or history_path()
    if not os.path.exists(target):
        return empty_store()
    with open(target, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return empty_store()
    entries = data.get("entries")
    if not isinstance(entries, list):
        entries = []
    return {"entries": entries}


def save(data: dict, path: Optional[str] = None) -> None:
    target = path or history_path()
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    temporary = target + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.replace(temporary, target)


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def hit_code(hit) -> str:
    if isinstance(hit, dict):
        return _text(hit.get("code"))
    return _text(getattr(hit, "code", ""))


def hit_meaning(hit) -> str:
    if isinstance(hit, dict):
        return _text(hit.get("description") or hit.get("meaning"))
    return _text(getattr(hit, "meaning", ""))


def hit_to_dict(hit) -> dict:
    if isinstance(hit, dict):
        return {
            "code": hit_code(hit),
            "description": hit_meaning(hit),
            "category": _text(hit.get("category")),
            "ecu": _text(hit.get("ecu")),
        }
    return {
        "code": hit_code(hit),
        "description": hit_meaning(hit),
        "category": _text(getattr(hit, "category", "")),
        "ecu": _text(getattr(hit, "ecu", "")),
    }


def reading_to_dict(reading) -> dict:
    if isinstance(reading, dict):
        number = reading.get("number")
        return {
            "pid": _text(reading.get("pid")),
            "label": _text(reading.get("label")),
            "text": _text(reading.get("text")),
            "number": number if isinstance(number, (int, float)) else None,
        }
    number = getattr(reading, "number", None)
    return {
        "pid": _text(getattr(reading, "pid", "")),
        "label": _text(getattr(reading, "label", "")),
        "text": _text(getattr(reading, "text", "")),
        "number": number if isinstance(number, (int, float)) else None,
    }


def _reading_text(latest: dict, pid: str) -> str:
    reading = (latest or {}).get(pid)
    if reading is None:
        return ""
    if isinstance(reading, dict):
        return _text(reading.get("text"))
    return _text(getattr(reading, "text", ""))


def distance_fields(latest: Optional[dict]) -> dict:
    """Odometer and run time when those PIDs were in the last live sample."""
    latest = latest or {}
    odometer = _reading_text(latest, "A6")
    runtime = _reading_text(latest, "1F")
    since_clear = _reading_text(latest, "31")
    return {
        "odometer": odometer,
        "runtime": runtime,
        "distance_since_clear": since_clear,
    }


def local_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def make_entry(
    *,
    event: str,
    vehicle: Optional[dict] = None,
    vin: str = "",
    protocol: str = "",
    codes: Optional[dict] = None,
    freeze_code: str = "",
    freeze: Optional[list] = None,
    latest: Optional[dict] = None,
    timestamp: str = "",
) -> dict:
    """Build one history record. ``codes`` uses the live report shape."""
    vehicle = vehicle or {}
    codes = codes or {}
    mil = codes.get("mil") or {}
    if not isinstance(mil, dict):
        mil = {"on": bool(getattr(mil, "on", False)), "count": int(getattr(mil, "count", 0) or 0)}
    kind = event if event in EVENTS else "scan"
    distances = distance_fields(latest)
    return {
        "id": uuid.uuid4().hex[:12],
        "timestamp": timestamp or local_now(),
        "event": kind,
        "vehicle_id": _text(vehicle.get("id")),
        "vehicle_name": _text(vehicle.get("name")),
        "vin": _text(vin or vehicle.get("vin")),
        "protocol": _text(protocol or vehicle.get("detected_protocol") or vehicle.get("protocol")),
        "mil": {"on": bool(mil.get("on")), "count": int(mil.get("count") or 0)},
        "stored": [hit_to_dict(hit) for hit in (codes.get("stored") or [])],
        "pending": [hit_to_dict(hit) for hit in (codes.get("pending") or [])],
        "permanent": [hit_to_dict(hit) for hit in (codes.get("permanent") or [])],
        "freeze_code": _text(freeze_code),
        "freeze": [reading_to_dict(item) for item in (freeze or [])],
        "odometer": distances["odometer"],
        "runtime": distances["runtime"],
        "distance_since_clear": distances["distance_since_clear"],
    }


def append_entry(entry: dict, path: Optional[str] = None) -> dict:
    with _LOCK:
        data = load(path)
        stored = dict(entry)
        stored.setdefault("id", uuid.uuid4().hex[:12])
        data["entries"].append(stored)
        save(data, path)
        return stored


def record_clear(before: dict, clear, path: Optional[str] = None) -> tuple[dict, dict]:
    """Archive a pre-clear snapshot, run ``clear``, then archive what it returns.

    ``clear`` is called only after the pre-clear record is on disk. It must
    return the post-clear history entry.
    """
    pre = dict(before)
    pre["event"] = "pre-clear"
    pre = append_entry(pre, path)
    produced = clear()
    done = dict(produced or {})
    done["event"] = "cleared"
    done = append_entry(done, path)
    return pre, done


def _parse_local(stamp: str) -> Optional[float]:
    try:
        return time.mktime(time.strptime(stamp, "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def attach_freeze(
    vehicle_id: str,
    freeze_code: str,
    freeze: list,
    path: Optional[str] = None,
    within_s: float = 180,
    now: Optional[float] = None,
) -> bool:
    """Fill the freeze frame on the newest scan that does not have one yet."""
    if not freeze_code and not freeze:
        return False
    moment = time.time() if now is None else now
    with _LOCK:
        data = load(path)
        for entry in reversed(data["entries"]):
            if not isinstance(entry, dict):
                continue
            if vehicle_id and entry.get("vehicle_id") != vehicle_id:
                continue
            if entry.get("event") != "scan":
                continue
            stamp = _parse_local(entry.get("timestamp") or "")
            if stamp is None or abs(moment - stamp) > within_s:
                return False
            if entry.get("freeze_code") or entry.get("freeze"):
                return False
            entry["freeze_code"] = _text(freeze_code)
            entry["freeze"] = [reading_to_dict(item) for item in freeze]
            save(data, path)
            return True
    return False


def filter_entries(entries: list[dict], vehicle_id: str = "", vehicle_name: str = "") -> list[dict]:
    rows = [entry for entry in (entries or []) if isinstance(entry, dict)]
    if not vehicle_id and not vehicle_name:
        return rows
    found = []
    for entry in rows:
        if vehicle_id and entry.get("vehicle_id") == vehicle_id:
            found.append(entry)
        elif vehicle_name and entry.get("vehicle_name") == vehicle_name:
            found.append(entry)
    return found


def entry_codes(entry: dict) -> list[str]:
    """Stored codes, or pending codes when nothing is stored yet."""
    stored = [hit_code(hit) for hit in (entry.get("stored") or [])]
    stored = [code for code in stored if code]
    if stored:
        return stored
    pending = [hit_code(hit) for hit in (entry.get("pending") or [])]
    return [code for code in pending if code]


def code_counts(entries: list[dict], vehicle_id: str = "", vehicle_name: str = "") -> dict[str, int]:
    """How many scan or pre-clear records contain each code. A clear is not a sighting."""
    counts: dict[str, int] = {}
    for entry in filter_entries(entries, vehicle_id, vehicle_name):
        if entry.get("event") == "cleared":
            continue
        seen = set()
        for key in ("stored", "pending", "permanent"):
            hits = entry.get(key) or []
            if isinstance(hits, (str, bytes)) or not isinstance(hits, (list, tuple)):
                continue
            for hit in hits:
                code = hit_code(hit)
                if code and code not in seen:
                    seen.add(code)
        for code in seen:
            counts[code] = counts.get(code, 0) + 1
    return counts


def seen_label(count: int) -> str:
    if count >= 2:
        return f"seen {count}x"
    return ""


def format_entry(entry: dict) -> str:
    """Plain-text view of one history record, including freeze frame."""
    lines = [
        f"{entry.get('timestamp') or ''}  {entry.get('event') or 'scan'}",
        f"Vehicle: {entry.get('vehicle_name') or 'Vehicle'}",
    ]
    if entry.get("vehicle_id"):
        lines[-1] += f" ({entry['vehicle_id']})"
    lines.append(f"VIN: {entry.get('vin') or 'not reported'}")
    lines.append(f"Protocol: {entry.get('protocol') or 'not reported'}")
    mil = entry.get("mil") or {}
    state = "on" if mil.get("on") else "off"
    lines.append(f"Check engine light: {state}. Count: {mil.get('count', 0)}.")
    for title, key in (("Stored", "stored"), ("Pending", "pending"), ("Permanent", "permanent")):
        hits = entry.get(key) or []
        if not hits:
            lines.append(f"{title}: none")
            continue
        lines.append(f"{title}:")
        for hit in hits:
            code = hit_code(hit)
            meaning = hit_meaning(hit)
            lines.append(f"  {code}  {meaning}".rstrip())
    freeze_code = entry.get("freeze_code") or ""
    lines.append(f"Freeze frame: {freeze_code or 'none'}")
    for reading in entry.get("freeze") or []:
        label = reading.get("label") or reading.get("pid") or "Reading"
        lines.append(f"  {label}: {reading.get('text') or ''}")
    if entry.get("odometer"):
        lines.append(f"Odometer: {entry['odometer']}")
    if entry.get("distance_since_clear"):
        lines.append(f"Distance since clear: {entry['distance_since_clear']}")
    if entry.get("runtime"):
        lines.append(f"Run time: {entry['runtime']}")
    return "\n".join(lines)


def format_entries(entries: list[dict]) -> str:
    if not entries:
        return "No code history saved."
    return "\n\n".join(format_entry(entry) for entry in entries)
