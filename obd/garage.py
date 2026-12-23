"""Saved vehicles, dashboard layouts, and unit preference."""

from __future__ import annotations

import json
import os
import uuid
from typing import Optional

from obd.link import channels_for
from obd.paths import data_dir
from obd.presets import starter_vehicle

def garage_path() -> str:
    return os.path.join(data_dir(), "garage.json")

DEFAULT_DASH = [
    "0C", "0D", "05", "0F", "0B", "10", "04", "11", "0E",
    "06", "07", "08", "09", "14", "15", "18", "19",
    "0A", "22", "23", "42", "2F", "2E", "33", "46", "1F", "RV",
]

VIN_YEAR = {
    **{str(n): 2000 + n for n in range(1, 10)},
    "A": 2010, "B": 2011, "C": 2012, "D": 2013, "E": 2014, "F": 2015,
    "G": 2016, "H": 2017, "J": 2018, "K": 2019, "L": 2020, "M": 2021,
    "N": 2022, "P": 2023, "R": 2024, "S": 2025, "T": 2026, "V": 2027,
    "W": 2028, "X": 2029, "Y": 2030,
}


def model_year(vin: str) -> str:
    if len(vin) < 10:
        return ""
    year = VIN_YEAR.get(vin[9].upper())
    return str(year) if year else ""


def _empty() -> dict:
    liberty = starter_vehicle("liberty-2012")
    liberty["dashboard"] = list(DEFAULT_DASH)
    sonoma = starter_vehicle("sonoma-2001")
    sonoma["dashboard"] = list(DEFAULT_DASH)
    return {
        "units": "us",
        "port": "COM3",
        "sound_alerts": False,
        "active": "liberty",
        "vehicles": [liberty, sonoma],
    }


def load() -> dict:
    path = garage_path()
    if not os.path.exists(path):
        data = _empty()
        save(data)
        return data
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    data.setdefault("units", "us")
    data.setdefault("port", "COM3")
    data.setdefault("sound_alerts", False)
    data.setdefault("vehicles", [])
    if not data["vehicles"]:
        data = _empty()
    if data.get("active") not in {item["id"] for item in data["vehicles"]}:
        data["active"] = data["vehicles"][0]["id"]
    for item in data["vehicles"]:
        item.setdefault("vin", "")
        item.setdefault("notes", "")
        item.setdefault("dashboard", list(DEFAULT_DASH))
        item.setdefault("protocol", "")
        item.setdefault("detected_protocol", "")
        item.setdefault("fingerprint", "")
        item.setdefault("sample_hz", "1")
        item.setdefault("displacement_l", "")
        item.setdefault("packs", [])
        item.setdefault("custom_pids", [])
        item.setdefault("speed", {})
        item.setdefault("preset", "")
        item.setdefault("units", "")
        item.setdefault("tft_helper", "")
        item.setdefault("year", "")
        item.setdefault("make", "")
        item.setdefault("model", "")
        item.setdefault("engine", "")
    return data


def save(data: dict) -> None:
    with open(garage_path(), "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def layout_is_automatic(vehicle: dict) -> bool:
    """True when this vehicle should show every PID it supports.

    A saved list counts as a manual choice once the user has edited it.
    An empty list, or the old 27-gauge default, is not a choice: connecting
    replaces it with every channel this vehicle actually has.
    """
    if vehicle.get("dashboard_custom"):
        return False
    if "dashboard_custom" not in vehicle:
        dash = list(vehicle.get("dashboard") or [])
        return not dash or dash == list(DEFAULT_DASH)
    return True


def assign_dashboard(vehicle: dict, supported: set) -> list[str]:
    """Point an automatic layout at every supported channel. Leave a custom one alone."""
    if layout_is_automatic(vehicle):
        vehicle["dashboard"] = channels_for(supported, DEFAULT_DASH)
        vehicle["dashboard_custom"] = False
    return list(vehicle.get("dashboard") or [])


def active(data: dict) -> dict:
    for item in data["vehicles"]:
        if item["id"] == data.get("active"):
            return item
    return data["vehicles"][0]


def add_vehicle(data: dict, name: str) -> dict:
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": name.strip() or "Vehicle",
        "vin": "",
        "notes": "",
        "dashboard": list(DEFAULT_DASH),
        "dashboard_custom": False,
        "protocol": "",
        "detected_protocol": "",
        "fingerprint": "",
        "sample_hz": "1",
        "displacement_l": "",
        "packs": [],
        "custom_pids": [],
        "speed": {},
        "preset": "",
        "units": "",
        "tft_helper": "",
        "year": "",
        "make": "",
        "model": "",
        "engine": "",
    }
    data["vehicles"].append(item)
    data["active"] = item["id"]
    save(data)
    return item


def _norm_vin(vin: str) -> str:
    return "".join(ch for ch in (vin or "").upper() if ch.isalnum())


def pid_fingerprint(protocol_id: str, supported: set) -> str:
    """Stable id for a pre-VIN vehicle: the bus plus the Mode 01 PIDs it reports."""
    pids = ",".join(sorted(pid for pid in supported if pid))
    return f"{(protocol_id or '').upper()}|{pids}"


def match_vehicle(data: dict, vin: str = "", protocol_id: str = "", supported: Optional[set] = None) -> str:
    """Return the garage id that this connection belongs to, or '' to stay put.

    A VIN match wins. A vehicle with no VIN is matched on the protocol and the
    supported-PID fingerprint saved the last time it connected. Two profiles
    with the same fingerprint are left alone so one car cannot overwrite the other.
    """
    supported = supported or set()
    vin_key = _norm_vin(vin)
    if len(vin_key) >= 11:
        hits = [item["id"] for item in data["vehicles"] if _norm_vin(item.get("vin", "")) == vin_key]
        if len(hits) == 1:
            return hits[0]
        return ""
    fingerprint = pid_fingerprint(protocol_id, supported)
    if not protocol_id or not supported:
        return ""
    hits = [
        item["id"]
        for item in data["vehicles"]
        if item.get("fingerprint") == fingerprint and not _norm_vin(item.get("vin", ""))
    ]
    if len(hits) == 1:
        return hits[0]
    return ""


def apply_identity(vehicle: dict, vin: str, protocol_id: str, supported: set) -> str:
    """Store VIN or fingerprint when this profile does not already belong to another car.

    Returns '' when the identity was saved, 'vin-mismatch' or 'fingerprint-mismatch'
    when saving would overwrite a different vehicle.
    """
    vin_key = _norm_vin(vin)
    have = _norm_vin(vehicle.get("vin", ""))
    if len(vin_key) >= 11:
        if not have:
            vehicle["vin"] = vin.strip().upper()
            return ""
        if have != vin_key:
            return "vin-mismatch"
        return ""
    if have:
        return ""
    fingerprint = pid_fingerprint(protocol_id, supported)
    if not protocol_id or not supported:
        return ""
    old = vehicle.get("fingerprint") or ""
    if not old:
        vehicle["fingerprint"] = fingerprint
        return ""
    if old != fingerprint:
        return "fingerprint-mismatch"
    return ""


def apply_decode(vehicle: dict, info: dict) -> None:
    """Copy decoded year/make/model onto a profile without wiping a custom name."""
    if not info:
        return
    for key in ("year", "make", "model", "engine"):
        if info.get(key):
            vehicle[key] = info[key]
    if info.get("displacement_l") and not (vehicle.get("displacement_l") or "").strip():
        vehicle["displacement_l"] = str(info["displacement_l"])
    vin = info.get("vin") or ""
    if vin.startswith(("1C4", "1J4", "1J8")) and "liberty" in (info.get("model") or vehicle.get("name") or "").lower():
        vehicle["tft_helper"] = vehicle.get("tft_helper") or "42rle"
        if not vehicle.get("protocol"):
            vehicle["protocol"] = "6"
    decoded_name = (info.get("name") or "").strip()
    current = (vehicle.get("name") or "").strip()
    generic = current.lower() in ("", "vehicle", "generic obd-ii", "jeep liberty", "gmc sonoma")
    offline_name = ""
    vin = info.get("vin") or vehicle.get("vin") or ""
    if vin:
        from obd.vin import offline_decode, profile_name

        offline_name = profile_name(offline_decode(vin))
    auto_named = current in (decoded_name, offline_name)
    if decoded_name and (generic or auto_named):
        vehicle["name"] = decoded_name


def create_from_decode(data: dict, info: dict) -> dict:
    from obd.vin import profile_name

    item = add_vehicle(data, profile_name(info) if info else "Vehicle")
    if info.get("vin"):
        item["vin"] = info["vin"]
    apply_decode(item, info or {})
    save(data)
    return item


def adopt_vehicle(data: dict, vin: str, protocol_id: str, supported: set) -> tuple[dict, str]:
    """Switch the active profile when VIN or fingerprint matches, then remember identity."""
    target = match_vehicle(data, vin, protocol_id, supported)
    note = ""
    if target and target != data.get("active"):
        data["active"] = target
        note = "switched"
    vehicle = active(data)
    conflict = apply_identity(vehicle, vin, protocol_id, supported)
    return vehicle, conflict or note


def adopt_or_create(data: dict, vin: str, protocol_id: str, supported: set, info: Optional[dict] = None) -> tuple[dict, str]:
    """Match a VIN, attach it to a compatible empty profile, or create a new one.

    Vehicles that do not report a VIN still use the fingerprint matcher, and
    manual garage selection stays available.
    """
    from obd.vin import clean_vin, looks_like_profile, offline_decode

    info = dict(info or {})
    cleaned = clean_vin(vin) or clean_vin(info.get("vin") or "")
    if cleaned:
        info["vin"] = cleaned
        if not info.get("year"):
            info.update({key: value for key, value in offline_decode(cleaned).items() if value and not info.get(key)})
        hits = [item for item in data["vehicles"] if _norm_vin(item.get("vin", "")) == cleaned]
        if len(hits) == 1:
            note = ""
            if hits[0]["id"] != data.get("active"):
                data["active"] = hits[0]["id"]
                note = "switched"
            apply_identity(hits[0], cleaned, protocol_id, supported)
            apply_decode(hits[0], info)
            return hits[0], note
        current = active(data)
        ordered = [current] + [item for item in data["vehicles"] if item is not current]
        for item in ordered:
            if looks_like_profile(item, info):
                note = "identified"
                if item["id"] != data.get("active"):
                    data["active"] = item["id"]
                    note = "switched"
                apply_identity(item, cleaned, protocol_id, supported)
                apply_decode(item, info)
                return item, note
        created = create_from_decode(data, info)
        data["active"] = created["id"]
        return created, "created"
    return adopt_vehicle(data, vin, protocol_id, supported)


def remove_vehicle(data: dict, vehicle_id: str) -> None:
    data["vehicles"] = [item for item in data["vehicles"] if item["id"] != vehicle_id]
    if not data["vehicles"]:
        fresh = _empty()
        data.clear()
        data.update(fresh)
    elif data.get("active") not in {item["id"] for item in data["vehicles"]}:
        data["active"] = data["vehicles"][0]["id"]
    save(data)
