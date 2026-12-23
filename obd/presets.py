"""Built-in vehicle profiles for the garage."""

from __future__ import annotations

from copy import deepcopy
from typing import Optional

PRESETS = {
    "liberty-2012": {
        "id": "liberty",
        "name": "2012 Jeep Liberty 3.7L 42RLE",
        "protocol": "6",
        "displacement_l": "3.7",
        "units": "us",
        "tft_helper": "42rle",
        "notes": (
            "2012 Jeep Liberty KK 3.7L with the 42RLE. "
            "Transmission fluid temp is probed on connect (Mode 22 B010 on 7E0). "
            "For a dipstick check, park level, idle in Reverse or Drive, and match "
            "the Chrysler 9336 / Dorman 917-327 stick to the live temperature."
        ),
        "sample_hz": "1",
    },
    "sonoma-2001": {
        "id": "sonoma",
        "name": "2001 GMC Sonoma 4.3L 4L60E",
        "protocol": "2",
        "displacement_l": "4.3",
        "units": "us",
        "tft_helper": "",
        "notes": (
            "2001 GMC Sonoma 4.3L with the 4L60E. "
            "This truck speaks SAE J1850 VPW. VIN is often not supported. "
            "Leave Protocol on Auto, or pick SAE J1850 VPW (GM) if Auto misses it."
        ),
        "sample_hz": "sweep",
    },
    "generic": {
        "id": "generic",
        "name": "Generic OBD-II",
        "protocol": "",
        "displacement_l": "",
        "units": "us",
        "tft_helper": "",
        "notes": "Any OBD-II vehicle. Leave Protocol on Auto unless the bus is known.",
        "sample_hz": "1",
    },
}

PRESET_ORDER = ("liberty-2012", "sonoma-2001", "generic")


def preset(key: str) -> Optional[dict]:
    item = PRESETS.get(key)
    return deepcopy(item) if item else None


def preset_choices() -> list[tuple[str, str]]:
    return [(key, PRESETS[key]["name"]) for key in PRESET_ORDER]


def looks_like_liberty(vehicle: dict) -> bool:
    if (vehicle or {}).get("tft_helper") == "42rle":
        return True
    if (vehicle or {}).get("preset") == "liberty-2012":
        return True
    name = ((vehicle or {}).get("name") or "").lower()
    vin = ((vehicle or {}).get("vin") or "").upper()
    return "liberty" in name or vin.startswith("1C4PJ")


def apply_preset(vehicle: dict, key: str) -> dict:
    """Copy protocol, displacement, units, and helper flags onto a garage vehicle."""
    spec = preset(key)
    if spec is None:
        return vehicle
    vehicle["preset"] = key
    vehicle["name"] = spec["name"]
    vehicle["protocol"] = spec["protocol"]
    vehicle["displacement_l"] = spec["displacement_l"]
    vehicle["units"] = spec["units"]
    vehicle["tft_helper"] = spec["tft_helper"]
    vehicle["sample_hz"] = spec["sample_hz"]
    if not (vehicle.get("notes") or "").strip():
        vehicle["notes"] = spec["notes"]
    return vehicle


def starter_vehicle(key: str) -> dict:
    spec = preset(key) or preset("generic")
    return {
        "id": spec["id"],
        "name": spec["name"],
        "vin": "",
        "notes": spec["notes"],
        "dashboard": [],
        "dashboard_custom": False,
        "protocol": spec["protocol"],
        "detected_protocol": "",
        "fingerprint": "",
        "sample_hz": spec["sample_hz"],
        "displacement_l": spec["displacement_l"],
        "packs": [],
        "custom_pids": [],
        "speed": {},
        "preset": key if key in PRESETS else "generic",
        "units": spec["units"],
        "tft_helper": spec["tft_helper"],
    }
