"""VIN cleanup, offline WMI/year decode, and optional NHTSA vPIC enrichment."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Callable, Optional

from obd.garage import VIN_YEAR, model_year
from obd.paths import data_dir

NHTSA_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{vin}?format=json"
NHTSA_TIMEOUT = 3.0

# World Manufacturer Identifier -> make. Offline driveway fallback.
WMI_MAKE = {
    "1C4": "Jeep", "1J4": "Jeep", "1J8": "Jeep", "1C3": "Chrysler", "2C3": "Chrysler",
    "1B3": "Dodge", "2B3": "Dodge", "1D3": "Dodge", "2D3": "Dodge",
    "1G1": "Chevrolet", "1GC": "Chevrolet", "2GC": "Chevrolet", "3GC": "Chevrolet",
    "1GT": "GMC", "1GK": "GMC", "2GT": "GMC", "3GT": "GMC",
    "1G6": "Cadillac", "1GY": "Cadillac",
    "1FA": "Ford", "1FT": "Ford", "1FM": "Ford", "1ZV": "Ford",
    "1HG": "Honda", "2HG": "Honda", "5J6": "Honda", "19X": "Honda",
    "1NX": "Toyota", "2T1": "Toyota", "4T1": "Toyota", "5TD": "Toyota", "JT2": "Toyota",
    "WAU": "Audi", "WA1": "Audi", "TRU": "Audi",
    "WBA": "BMW", "WBS": "BMW", "5UX": "BMW",
    "WDD": "Mercedes-Benz", "WDC": "Mercedes-Benz", "4JG": "Mercedes-Benz",
    "1VW": "Volkswagen", "3VW": "Volkswagen", "WVW": "Volkswagen",
    "JF1": "Subaru", "JF2": "Subaru", "4S3": "Subaru", "4S4": "Subaru",
    "JM1": "Mazda", "JM3": "Mazda",
    "KMH": "Hyundai", "5NP": "Hyundai", "KNA": "Kia", "5XY": "Kia",
    "1N4": "Nissan", "1N6": "Nissan", "JN1": "Nissan", "JN8": "Nissan",
}

# A few VDS prefixes Logan actually owns, so a driveway decode can name them
# before NHTSA answers.
VDS_HINTS = (
    ("1C4PJ", "Jeep", "Liberty", "3.7"),
    ("1J4GL", "Jeep", "Liberty", ""),
    ("1GTDT", "GMC", "Sonoma", ""),
    ("1GTCS", "GMC", "Sonoma", ""),
    ("1GTCS19", "GMC", "Sonoma", "4.3"),
)


def cache_path() -> str:
    return os.path.join(data_dir(), "vin-cache.json")


def clean_vin(raw: str) -> str:
    """17-character VIN, or '' when the payload is not a VIN."""
    text = "".join(ch for ch in (raw or "").upper() if ch.isalnum())
    if text.startswith("VIN"):
        text = text[3:]
    if len(text) >= 17:
        text = text[:17]
    if len(text) != 17:
        return ""
    if any(ch in text for ch in "IOQ"):
        return ""
    return text


def wmi_make(vin: str) -> str:
    key = clean_vin(vin)[:3]
    return WMI_MAKE.get(key, "")


def offline_decode(vin: str) -> dict:
    """Year, make, and a best-effort model from the VIN alone. Works with no Wi-Fi."""
    cleaned = clean_vin(vin)
    result = {
        "vin": cleaned,
        "year": model_year(cleaned) if cleaned else "",
        "make": "",
        "model": "",
        "engine": "",
        "displacement_l": "",
        "source": "offline",
        "name": "",
    }
    if not cleaned:
        return result
    result["make"] = wmi_make(cleaned)
    for prefix, make, model, displacement in VDS_HINTS:
        if cleaned.startswith(prefix):
            result["make"] = make
            result["model"] = model
            result["displacement_l"] = displacement
            if displacement:
                result["engine"] = f"{displacement}L"
            break
    result["name"] = profile_name(result)
    return result


def profile_name(info: dict) -> str:
    parts = [info.get("year") or "", info.get("make") or "", info.get("model") or ""]
    engine = (info.get("engine") or "").strip()
    displacement = (info.get("displacement_l") or "").strip()
    if displacement and not engine:
        engine = f"{displacement}L"
    if engine:
        parts.append(engine if engine.upper().endswith("L") else engine)
    name = " ".join(part for part in parts if part).strip()
    if name:
        return name
    vin = info.get("vin") or ""
    return f"Vehicle {vin[-6:]}" if vin else "Vehicle"


def profile_slug(name: str) -> str:
    chars = []
    for ch in (name or "").lower():
        if ch.isalnum():
            chars.append(ch)
        elif ch in " ._":
            chars.append("-")
    slug = "".join(chars).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "vehicle"


def load_cache() -> dict:
    path = cache_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(data: dict) -> None:
    with open(cache_path(), "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def parse_nhtsa(payload: dict, vin: str) -> dict:
    rows = payload.get("Results") if isinstance(payload, dict) else None
    row = rows[0] if isinstance(rows, list) and rows else {}
    if not isinstance(row, dict):
        row = {}
    make = (row.get("Make") or "").strip().title()
    model = (row.get("Model") or "").strip()
    year = str(row.get("ModelYear") or "").strip()
    displacement = str(row.get("DisplacementL") or "").strip()
    if displacement.endswith(".0"):
        displacement = displacement[:-2]
    engine_bits = []
    if displacement:
        engine_bits.append(f"{displacement}L")
    cylinders = str(row.get("EngineCylinders") or "").strip()
    if cylinders:
        engine_bits.append(f"{cylinders} cyl")
    info = {
        "vin": clean_vin(vin) or vin,
        "year": year or model_year(vin),
        "make": make or wmi_make(vin),
        "model": model,
        "engine": " ".join(engine_bits),
        "displacement_l": displacement,
        "source": "nhtsa",
        "name": "",
    }
    info["name"] = profile_name(info)
    return info


def fetch_nhtsa(vin: str, opener: Optional[Callable] = None, timeout: float = NHTSA_TIMEOUT) -> dict:
    cleaned = clean_vin(vin)
    if not cleaned:
        raise ValueError("VIN is not 17 characters")
    url = NHTSA_URL.format(vin=cleaned)
    request = urllib.request.Request(url, headers={"User-Agent": "OBD-Scan"})
    open_url = opener or urllib.request.urlopen
    with open_url(request, timeout=timeout) as response:
        raw = response.read()
    payload = json.loads(raw.decode("utf-8"))
    return parse_nhtsa(payload, cleaned)


def decode_vin(
    vin: str,
    *,
    online: bool = True,
    opener: Optional[Callable] = None,
    cache: Optional[dict] = None,
) -> dict:
    """Offline decode first, then cache, then NHTSA when online."""
    offline = offline_decode(vin)
    cleaned = offline.get("vin") or ""
    if not cleaned:
        return offline
    store = load_cache() if cache is None else cache
    cached = store.get(cleaned)
    if isinstance(cached, dict) and cached.get("make"):
        merged = dict(offline)
        merged.update({key: cached.get(key) or merged.get(key) for key in cached})
        merged["source"] = cached.get("source") or "cache"
        merged["name"] = profile_name(merged)
        return merged
    if not online:
        return offline
    try:
        remote = fetch_nhtsa(cleaned, opener=opener)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError):
        return offline
    if remote.get("make") or remote.get("model"):
        store[cleaned] = remote
        if cache is None:
            try:
                save_cache(store)
            except OSError:
                pass
        return remote
    return offline


def looks_like_profile(vehicle: dict, info: dict) -> bool:
    """True when an empty-VIN garage entry is the same kind of vehicle as this decode."""
    if not vehicle or vehicle.get("vin"):
        return False
    preset = (vehicle.get("preset") or "").lower()
    name = (vehicle.get("name") or "").lower()
    make = (info.get("make") or "").lower()
    model = (info.get("model") or "").lower()
    vin = info.get("vin") or ""
    if preset == "liberty-2012" or "liberty" in name:
        return vin.startswith(("1C4", "1J4", "1J8")) or make == "jeep"
    if preset == "sonoma-2001" or "sonoma" in name:
        return vin.startswith(("1GT", "1GK")) or make == "gmc"
    if preset == "generic" or name in ("generic obd-ii", "vehicle"):
        return True
    if make and make in name:
        return True
    if model and model in name:
        return True
    return False
