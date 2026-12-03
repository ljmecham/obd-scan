"""Saved vehicles, dashboard layouts, and unit preference."""

from __future__ import annotations

import json
import os
import uuid

from obd.link import channels_for
from obd.paths import data_dir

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
    return {
        "units": "us",
        "port": "COM3",
        "active": "liberty",
        "vehicles": [
            {
                "id": "liberty",
                "name": "Jeep Liberty",
                "vin": "",
                "notes": "Gas cap o-ring has cracked before. Check it when an EVAP leak code is stored.",
                "dashboard": list(DEFAULT_DASH),
                "dashboard_custom": False,
                "protocol": "",
                "detected_protocol": "",
            }
        ],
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
    }
    data["vehicles"].append(item)
    data["active"] = item["id"]
    save(data)
    return item


def remove_vehicle(data: dict, vehicle_id: str) -> None:
    data["vehicles"] = [item for item in data["vehicles"] if item["id"] != vehicle_id]
    if not data["vehicles"]:
        fresh = _empty()
        data.clear()
        data.update(fresh)
    elif data.get("active") not in {item["id"] for item in data["vehicles"]}:
        data["active"] = data["vehicles"][0]["id"]
    save(data)
