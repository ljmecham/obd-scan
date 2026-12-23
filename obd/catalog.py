"""PID categories and search for the dashboard gauge picker."""

from __future__ import annotations

from typing import Iterable, Optional

from obd.derived import DERIVED
from obd.link import PIDS
from obd.tft import TFT_PID, catalog_entry as tft_catalog

CATEGORIES = (
    "Engine",
    "Transmission",
    "Fuel & Air",
    "Electrical",
    "Emissions / Temp",
    "Oxygen",
    "Derived",
    "Other",
)

_ENGINE = {
    "04", "0C", "0D", "0E", "11", "1E", "1F", "43", "45", "47", "48", "49",
    "4A", "4B", "4C", "5A", "5D", "61", "62", "63", "64", "8D", "8E",
}
_TRANSMISSION = {TFT_PID, "A4"}
_FUEL_AIR = {
    "03", "06", "07", "08", "09", "0A", "0B", "10", "22", "23", "2F", "33",
    "44", "50", "51", "52", "59", "5E", "66", "6D", "6E", "A2",
}
_ELECTRICAL = {"42", "RV", "5B"}
_EMISSIONS = {
    "01", "05", "0F", "12", "1C", "2C", "2D", "2E", "30", "31", "32", "3C",
    "3D", "3E", "3F", "41", "46", "4D", "4E", "53", "54", "5C", "5F", "67",
    "68", "69", "6A", "6B", "6C", "6F", "70", "71", "72", "73", "74", "75",
    "76", "77", "78", "79", "7A", "7B", "7C", "7F", "83", "84", "85", "86",
    "87", "8B", "8F", "98", "99", "A5", "A6",
}
_OXYGEN = {
    "13", "14", "15", "16", "17", "18", "19", "1A", "1B", "1D",
    "24", "25", "26", "27", "28", "29", "2A", "2B",
    "34", "35", "36", "37", "38", "39", "3A", "3B", "8C",
}
_DERIVED = set(DERIVED)

GAUGE_PRESETS = {
    "warmup": {
        "label": "Warmup",
        "pids": ("TFT", "05", "0F", "0C", "06", "07", "42", "RV", "DT1", "1F"),
    },
    "fuel": {
        "label": "Fuel & air",
        "pids": ("0C", "04", "06", "07", "08", "09", "0B", "10", "11", "0A", "22", "DT1", "DT2", "DBO", "DFE"),
    },
    "electrical": {
        "label": "Electrical",
        "pids": ("42", "RV", "0C", "05"),
    },
    "drive": {
        "label": "Drive",
        "pids": ("0C", "0D", "04", "11", "05", "0F", "10", "0B", "42", "RV", "TFT"),
    },
}


def bus_id(pid: str) -> str:
    return (pid or "").split(".", 1)[0]


def category_for(pid: str) -> str:
    if pid in _DERIVED:
        return "Derived"
    if pid in _TRANSMISSION:
        return "Transmission"
    key = bus_id(pid)
    if pid in _ENGINE or key in _ENGINE:
        return "Engine"
    if pid in _FUEL_AIR or key in _FUEL_AIR:
        return "Fuel & Air"
    if pid in _ELECTRICAL or key in _ELECTRICAL:
        return "Electrical"
    if pid in _OXYGEN or key in _OXYGEN:
        return "Oxygen"
    if pid in _EMISSIONS or key in _EMISSIONS:
        return "Emissions / Temp"
    return "Other"


def label_for(pid: str) -> str:
    if pid == TFT_PID:
        return tft_catalog()["label"]
    if pid in DERIVED:
        return DERIVED[pid]["label"]
    spec = PIDS.get(pid)
    if spec:
        return spec.get("label") or pid
    return pid


def matches(pid: str, query: str, category: str = "") -> bool:
    if category and category != "All" and category_for(pid) != category:
        return False
    needle = (query or "").strip().lower()
    if not needle:
        return True
    hay = f"{pid} {label_for(pid)} {category_for(pid)}".lower()
    return needle in hay


def grouped(pids: Iterable[str], query: str = "", category: str = "") -> list[tuple[str, list[str]]]:
    """Visible PIDs grouped in category order."""
    buckets: dict[str, list[str]] = {name: [] for name in CATEGORIES}
    for pid in pids:
        if matches(pid, query, category):
            buckets[category_for(pid)].append(pid)
    return [(name, buckets[name]) for name in CATEGORIES if buckets[name]]


def preset_pids(name: str, available: Iterable[str]) -> list[str]:
    have = set(available)
    spec = GAUGE_PRESETS.get(name) or {}
    return [pid for pid in spec.get("pids") or () if pid in have]


def catalog_pids(supported: Optional[set] = None, extra: Iterable[str] = ()) -> list[str]:
    """Picker order: TFT first when present, then Mode 01, derived, extras."""
    from obd.link import channels_for, is_available

    ordered: list[str] = []
    seen: set[str] = set()

    def add(pid: str) -> None:
        if pid and pid not in seen:
            ordered.append(pid)
            seen.add(pid)

    extras = list(extra)
    if TFT_PID in extras or (supported and TFT_PID in supported):
        add(TFT_PID)
    if supported:
        for pid in channels_for(supported, list(PIDS)):
            if is_available(pid, supported) or pid == "RV":
                add(pid)
        for pid in DERIVED:
            add(pid)
    else:
        for pid in PIDS:
            add(pid)
        for pid in DERIVED:
            add(pid)
    for pid in extras:
        add(pid)
    return ordered
