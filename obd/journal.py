"""Per-vehicle repair log and the timeline that mixes repairs with code scans."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Optional

from obd.history import entry_codes, format_entry
from obd.paths import data_dir

_LOCK = threading.Lock()
SCAN_KINDS = {"scan", "pre-clear", "cleared"}
KIND_TITLE = {
    "scan": "Code scan",
    "pre-clear": "Pre-clear backup",
    "cleared": "Codes cleared",
    "repair": "Repair",
}


def journal_path() -> str:
    return os.path.join(data_dir(), "journal.json")


def empty_store() -> dict:
    return {"entries": []}


def load(path: Optional[str] = None) -> dict:
    target = path or journal_path()
    if not os.path.exists(target):
        return empty_store()
    with open(target, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return empty_store()
    return {"entries": data["entries"]}


def save(data: dict, path: Optional[str] = None) -> None:
    target = path or journal_path()
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    temporary = target + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.replace(temporary, target)


def normalize_when(date_text: str, now: str = "") -> tuple[str, str]:
    """Return (date, timestamp). A date-only value is stored at midday local time."""
    text = " ".join((date_text or "").split())
    if "T" in text and len(text) >= 19:
        return text[:10], text[:19]
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        day = text[:10]
        return day, day + "T12:00:00"
    stamp = now or time.strftime("%Y-%m-%dT%H:%M:%S")
    return stamp[:10], stamp


def _clean(fields: dict, vehicle: Optional[dict], previous: Optional[dict] = None) -> dict:
    vehicle = vehicle or {}
    date, stamp = normalize_when(fields.get("date") or (previous or {}).get("date") or "")
    title = " ".join((fields.get("title") or "").split())
    if not title:
        raise ValueError("A repair needs a title.")
    entry = {
        "id": (previous or {}).get("id") or uuid.uuid4().hex[:12],
        "vehicle_id": (previous or {}).get("vehicle_id") or (vehicle.get("id") or ""),
        "vehicle_name": vehicle.get("name") or (previous or {}).get("vehicle_name") or "",
        "date": date,
        "timestamp": stamp,
        "mileage": " ".join(str(fields.get("mileage") or "").split()),
        "title": title,
        "notes": (fields.get("notes") or "").strip(),
        "kind": "repair",
    }
    if previous and (previous.get("date") or "") == date and previous.get("timestamp"):
        entry["timestamp"] = previous["timestamp"]
    return entry


def add_entry(fields: dict, vehicle: Optional[dict] = None, path: Optional[str] = None) -> dict:
    entry = _clean(fields, vehicle)
    with _LOCK:
        data = load(path)
        data["entries"].append(entry)
        save(data, path)
    return entry


def update_entry(entry_id: str, fields: dict, vehicle: Optional[dict] = None, path: Optional[str] = None) -> Optional[dict]:
    with _LOCK:
        data = load(path)
        for index, current in enumerate(data["entries"]):
            if current.get("id") != entry_id:
                continue
            updated = _clean(fields, vehicle, current)
            data["entries"][index] = updated
            save(data, path)
            return updated
    return None


def delete_entry(entry_id: str, path: Optional[str] = None) -> bool:
    with _LOCK:
        data = load(path)
        kept = [item for item in data["entries"] if item.get("id") != entry_id]
        if len(kept) == len(data["entries"]):
            return False
        data["entries"] = kept
        save(data, path)
        return True


def for_vehicle(entries: list[dict], vehicle_id: str = "", vehicle_name: str = "") -> list[dict]:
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


def recent(vehicle_id: str = "", limit: int = 8, path: Optional[str] = None, vehicle_name: str = "") -> list[dict]:
    rows = for_vehicle(load(path)["entries"], vehicle_id, vehicle_name)
    rows.sort(key=lambda item: item.get("timestamp") or "")
    if limit <= 0:
        return rows
    return rows[-limit:]


def _scan_item(entry: dict) -> dict:
    codes = entry_codes(entry)
    kind = entry.get("event") or "scan"
    title = KIND_TITLE.get(kind, "Code scan")
    if codes:
        title = f"{title}: {', '.join(codes)}"
    return {
        "id": entry.get("id") or "",
        "kind": kind,
        "timestamp": entry.get("timestamp") or "",
        "title": title,
        "codes": codes,
        "detail": format_entry(entry),
        "change": "",
        "repair": None,
        "source": entry,
    }


def _repair_item(entry: dict) -> dict:
    mileage = f" · {entry['mileage']}" if entry.get("mileage") else ""
    notes = (entry.get("notes") or "").strip()
    detail = f"{entry.get('date') or ''}  {entry.get('title') or 'Repair'}{mileage}"
    if notes:
        detail = f"{detail}\n{notes}"
    return {
        "id": entry.get("id") or "",
        "kind": "repair",
        "timestamp": entry.get("timestamp") or "",
        "title": entry.get("title") or "Repair",
        "codes": [],
        "detail": detail,
        "change": "",
        "repair": entry,
        "source": entry,
    }


def build_timeline(history: list[dict], repairs: list[dict], vehicle_id: str = "", vehicle_name: str = "") -> list[dict]:
    """Chronological scans, clears, and repairs for one vehicle."""
    items = [_scan_item(entry) for entry in for_vehicle(history, vehicle_id, vehicle_name)]
    items.extend(_repair_item(entry) for entry in for_vehicle(repairs, vehicle_id, vehicle_name))
    items.sort(key=lambda item: (item.get("timestamp") or "", 1 if item.get("kind") == "repair" else 0, str(item.get("id") or "")))
    return annotate_repairs(items)


def _codes_near(items: list[dict], index: int, step: int):
    cursor = index + step
    while 0 <= cursor < len(items):
        item = items[cursor]
        if item["kind"] in SCAN_KINDS:
            return list(item.get("codes") or [])
        cursor += step
    return None


def annotate_repairs(items: list[dict]) -> list[dict]:
    """Note which stored codes stopped, stayed, or came back after each repair."""
    for index, item in enumerate(items):
        if item["kind"] != "repair":
            continue
        before = _codes_near(items, index, -1)
        after = _codes_near(items, index, 1)
        item["change"] = repair_change(before, after)
        if item["change"]:
            item["detail"] = f"{item['detail']}\n{item['change']}"
    return items


def repair_change(before, after) -> str:
    if before is None:
        return ""
    if after is None:
        return "No code scan since this repair."
    stopped = [code for code in before if code not in after]
    returned = [code for code in after if code not in before]
    still = [code for code in after if code in before]
    parts = []
    if stopped:
        parts.append("stopped " + ", ".join(stopped))
    if returned:
        parts.append("came back " + ", ".join(returned))
    if still:
        parts.append("still present " + ", ".join(still))
    if not parts:
        return "No codes before or after this repair."
    return "; ".join(parts)
