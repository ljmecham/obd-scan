"""Channels computed from Mode 01 readings. They are never requested on the bus."""

from __future__ import annotations

from typing import Optional

from obd.link import Reading, convert

# pid -> catalog entry. Units are the metric form; display conversion uses obd.link.convert.
DERIVED = {
    "DT1": {
        "label": "Total fuel trim, bank 1",
        "unit": "%",
        "low": -40,
        "high": 40,
        "places": 1,
    },
    "DT2": {
        "label": "Total fuel trim, bank 2",
        "unit": "%",
        "low": -40,
        "high": 40,
        "places": 1,
    },
    "DBO": {
        "label": "Boost / Vacuum",
        "unit": "kPa",
        "low": -80,
        "high": 150,
        "places": 1,
    },
    "DVE": {
        "label": "Volumetric efficiency",
        "unit": "%",
        "low": 0,
        "high": 120,
        "places": 0,
    },
    "DFE": {
        "label": "Instant fuel economy",
        "unit": "",
        "low": 0,
        "high": 60,
        "places": 1,
    },
}

# Standard atmosphere used only when baro (PID 33) is not in the sample.
# The reading is labeled so it is not mistaken for a measured baro.
STD_BARO_KPA = 101.3
AFR = 14.7
FUEL_G_PER_L = 745.0
R_AIR = 287.05


def alert_level(pid: str, number: Optional[float], system: str, rpm: Optional[float] = None) -> str:
    """Return '', 'warn', or 'alert' for a gauge that is already in display units."""
    if number is None:
        return ""
    if pid in ("05", "84") or pid.startswith("67"):
        warn = 220.0 if system == "us" else 105.0
        alert = 240.0 if system == "us" else 115.0
        if number >= alert:
            return "alert"
        if number >= warn:
            return "warn"
        return ""
    if pid == "5C":
        alert = 275.0 if system == "us" else 135.0
        warn = 250.0 if system == "us" else 121.0
        if number >= alert:
            return "alert"
        if number >= warn:
            return "warn"
        return ""
    if pid == "TFT":
        alert = 250.0 if system == "us" else 121.0
        warn = 230.0 if system == "us" else 110.0
        if number >= alert:
            return "alert"
        if number >= warn:
            return "warn"
        return ""
    if pid in ("DT1", "DT2"):
        magnitude = abs(number)
        if magnitude >= 20:
            return "alert"
        if magnitude >= 10:
            return "warn"
        return ""
    if pid in ("RV", "42"):
        running = rpm is not None and rpm >= 400
        if not running:
            return "alert" if number < 11.0 else ""
        if number < 12.0 or number > 16.0:
            return "alert"
        if number < 13.2 or number > 15.2:
            return "warn"
    return ""


def volumetric_efficiency(
    maf_gps: float,
    rpm: float,
    iat_c: float,
    map_kpa: float,
    displacement_l: float,
) -> Optional[float]:
    """Estimated VE for a 4-stroke engine, percent.

    Theoretical air mass uses the ideal-gas density at the measured MAP and
    intake temperature, times displacement, times intake events (rpm / 120).
    """
    if min(rpm, map_kpa, displacement_l, maf_gps) <= 0:
        return None
    if rpm < 200:
        return None
    temp_k = iat_c + 273.15
    if temp_k < 220:
        return None
    theoretical = (
        (map_kpa * 1000.0)
        * (displacement_l / 1000.0)
        * (rpm / 120.0)
        / (R_AIR * temp_k)
        * 1000.0
    )
    if theoretical <= 0:
        return None
    return maf_gps / theoretical * 100.0


def fuel_economy(speed_kmh: float, fuel_l_h: float) -> Optional[tuple[float, float]]:
    """Return (mpg, L/100km) or None when the car is stopped or not using fuel."""
    if speed_kmh < 2 or fuel_l_h <= 0.05:
        return None
    liters_per_100 = fuel_l_h / speed_kmh * 100.0
    gallons_per_hour = fuel_l_h / 3.785411784
    mph = speed_kmh * 0.621371
    if gallons_per_hour <= 0:
        return None
    return mph / gallons_per_hour, liters_per_100


def fuel_liters_per_hour_from_maf(maf_gps: float) -> Optional[float]:
    """Stoich gasoline estimate. Used when the ECU does not report fuel rate."""
    if maf_gps <= 0:
        return None
    return maf_gps / AFR * 3600.0 / FUEL_G_PER_L


def _num(readings: dict, pid: str) -> Optional[float]:
    reading = readings.get(pid)
    if reading is None:
        return None
    return reading.number


def _metric(number: Optional[float], unit: str, system: str) -> Optional[float]:
    """Undo display conversion so the formulas can stay in metric units."""
    if number is None:
        return None
    if system != "us":
        return number
    if unit == "C":
        return (number - 32.0) * 5.0 / 9.0
    if unit == "kPa":
        return number / 0.145038
    if unit == "km/h":
        return number / 0.621371
    if unit == "g/s":
        return number / 0.132277
    if unit == "L/h":
        return number * 3.78541
    return number


def _reading(pid: str, metric_value: float, system: str, label: Optional[str] = None) -> Reading:
    spec = DERIVED[pid]
    unit = spec["unit"]
    if pid == "DFE":
        # metric_value is mpg when system is us, else L/100km. Already display-ready.
        display_unit = "mpg" if system == "us" else "L/100km"
        number = metric_value
        low, high = (0.0, 80.0) if system == "us" else (0.0, 30.0)
        text = f"{number:.1f} {display_unit}"
        return Reading(pid, label or spec["label"], text, number, low, high)
    number, display = convert(metric_value, unit, system) if unit else (metric_value, "")
    low, _ = convert(spec["low"], unit, system) if unit else (spec["low"], "")
    high, _ = convert(spec["high"], unit, system) if unit else (spec["high"], "")
    places = spec["places"]
    text = f"{number:.{places}f} {display}".strip()
    return Reading(pid, label or spec["label"], text, number, low, high)


def available_derived(supported: set) -> list[str]:
    """Derived channels whose inputs this vehicle can supply."""
    found = []
    if "06" in supported and "07" in supported:
        found.append("DT1")
    if "08" in supported and "09" in supported:
        found.append("DT2")
    if "0B" in supported:
        found.append("DBO")
    if "43" in supported or "04" in supported or ({"10", "0C", "0F", "0B"} <= set(supported)):
        found.append("DVE")
    if "0D" in supported and ("5E" in supported or "10" in supported):
        found.append("DFE")
    return found


def derive(
    readings: dict,
    system: str,
    displacement_l: Optional[float] = None,
    supported: Optional[set] = None,
) -> list[Reading]:
    """Build derived readings from the latest display-unit samples.

    Boost uses manifold pressure minus measured baro when PID 33 is present.
    The 101.3 kPa standard atmosphere is used only when baro is missing, and
    the label says so.
    """
    out: list[Reading] = []
    short_1 = _metric(_num(readings, "06"), "%", system)
    long_1 = _metric(_num(readings, "07"), "%", system)
    if short_1 is not None and long_1 is not None:
        out.append(_reading("DT1", short_1 + long_1, system))
    short_2 = _metric(_num(readings, "08"), "%", system)
    long_2 = _metric(_num(readings, "09"), "%", system)
    if short_2 is not None and long_2 is not None:
        out.append(_reading("DT2", short_2 + long_2, system))

    map_kpa = _metric(_num(readings, "0B"), "kPa", system)
    if map_kpa is not None:
        baro = _metric(_num(readings, "33"), "kPa", system)
        if baro is not None:
            out.append(_reading("DBO", map_kpa - baro, system, "Boost / Vacuum"))
        elif supported is None or "33" not in supported:
            out.append(_reading("DBO", map_kpa - STD_BARO_KPA, system, "Boost / Vacuum (std baro)"))

    ve = _ve_from(readings, system, displacement_l)
    if ve is not None:
        value, label = ve
        out.append(_reading("DVE", value, system, label))

    economy = _economy_from(readings, system)
    if economy is not None:
        mpg, per_100, source = economy
        number = mpg if system == "us" else per_100
        label = "Instant fuel economy" if source == "rate" else "Instant fuel economy (from airflow)"
        out.append(_reading("DFE", number, system, label))
    return out


def _ve_from(readings: dict, system: str, displacement_l: Optional[float]) -> Optional[tuple[float, str]]:
    maf = _metric(_num(readings, "10"), "g/s", system)
    rpm = _num(readings, "0C")
    iat = _metric(_num(readings, "0F"), "C", system)
    map_kpa = _metric(_num(readings, "0B"), "kPa", system)
    if displacement_l and maf is not None and rpm is not None and iat is not None and map_kpa is not None:
        value = volumetric_efficiency(maf, rpm, iat, map_kpa, displacement_l)
        if value is not None:
            return value, "Volumetric efficiency"
    absolute = _num(readings, "43")
    if absolute is not None:
        return absolute, "Volumetric efficiency"
    load = _num(readings, "04")
    if load is not None:
        return load, "Volumetric efficiency (load)"
    return None


def _economy_from(readings: dict, system: str) -> Optional[tuple[float, float, str]]:
    speed = _metric(_num(readings, "0D"), "km/h", system)
    if speed is None:
        return None
    rate = _metric(_num(readings, "5E"), "L/h", system)
    source = "rate"
    if rate is None:
        maf = _metric(_num(readings, "10"), "g/s", system)
        if maf is None:
            return None
        rate = fuel_liters_per_hour_from_maf(maf)
        source = "maf"
    if rate is None:
        return None
    pair = fuel_economy(speed, rate)
    if pair is None:
        return None
    return pair[0], pair[1], source
