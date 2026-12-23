"""Talk to an OBDLink / ELM327 adapter and turn the bytes into readings."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import serial

from obd.dtcs import category, dtc_code, explain

BAUD = 115200
CAN = set("6789A")

PROTOCOL_NAMES = {
    "1": "SAE J1850 PWM",
    "2": "SAE J1850 VPW",
    "3": "ISO 9141-2",
    "4": "ISO 14230-4 KWP (5-baud)",
    "5": "ISO 14230-4 KWP (fast)",
    "6": "ISO 15765-4 CAN 11-bit 500k",
    "7": "ISO 15765-4 CAN 29-bit 500k",
    "8": "ISO 15765-4 CAN 11-bit 250k",
    "9": "ISO 15765-4 CAN 29-bit 250k",
    "A": "SAE J1939",
}

# Shown in the protocol menu. Automatic is the default.
PROTOCOL_OPTIONS = (
    ("", "Auto"),
    ("6", "CAN 11-bit 500k"),
    ("2", "SAE J1850 VPW (GM)"),
    ("1", "SAE J1850 PWM (Ford)"),
    ("3", "ISO 9141-2"),
    ("5", "KWP2000 fast"),
    ("4", "KWP2000 5-baud"),
    ("7", "CAN 29-bit 500k"),
    ("8", "CAN 11-bit 250k"),
    ("9", "CAN 29-bit 250k"),
)

# After automatic search fails, try the buses a light-duty OBD-II car can use.
# CAN 11/500 and J1850 VPW are first so a 2005 Audi and a 2001 GM truck are
# not stuck behind a slow 5-baud K-line init.
FALLBACK_ORDER = ("6", "2", "1", "3", "5", "4", "7", "8", "9")

# Seconds to wait for the first 0100 on that bus. The adapter returns as soon
# as a module answers; these are the give-up times.
PROTOCOL_TIMEOUTS = {
    "0": 35.0,
    "1": 6.0,
    "2": 6.0,
    "3": 11.0,
    "4": 13.0,
    "5": 7.0,
    "6": 5.0,
    "7": 5.0,
    "8": 5.0,
    "9": 5.0,
}

# K-line protocols may legally exceed 7 data bytes. J1850 must not.
KLINE = set("345")
J1850 = set("12")


class ScanError(Exception):
    pass


@dataclass
class Reading:
    pid: str
    label: str
    text: str
    number: Optional[float]
    low: float
    high: float


@dataclass
class CodeHit:
    ecu: str
    code: str
    category: str
    meaning: str


@dataclass
class MonitorRow:
    name: str
    supported: bool
    complete: bool
    cycle: str


@dataclass
class TestRow:
    monitor: str
    tid: str
    value: str
    minimum: str
    maximum: str
    result: str


@dataclass
class VehicleFacts:
    vin: str = ""
    calibration: str = ""
    cvn: str = ""
    module: str = ""
    protocol: str = ""
    protocol_id: str = ""
    voltage: Optional[float] = None
    supported: set[str] = field(default_factory=set)
    adapter: str = ""
    # Mode 09 (VIN and calibration) is optional. A 2001 GM PCM does not have it.
    info_supported: bool = False
    # "auto", "selected" (the protocol we asked for answered), or "fallback".
    detected_how: str = ""
    attempts: tuple[str, ...] = ()


# --- mode 06 unit and scaling (SAE J1979) ---------------------------------

# id -> (signed, scale, offset, unit)
_UAS = {
    0x01: (False, 1.0, 0.0, ""),
    0x02: (False, 0.1, 0.0, ""),
    0x03: (False, 0.01, 0.0, ""),
    0x04: (False, 0.001, 0.0, ""),
    0x05: (False, 0.0000305, 0.0, ""),
    0x06: (False, 0.000305, 0.0, ""),
    0x07: (False, 0.25, 0.0, "rpm"),
    0x08: (False, 0.01, 0.0, "km/h"),
    0x09: (False, 1.0, 0.0, "km/h"),
    0x0A: (False, 0.122, 0.0, "mV"),
    0x0B: (False, 0.001, 0.0, "V"),
    0x0C: (False, 0.01, 0.0, "V"),
    0x0D: (False, 0.00390625, 0.0, "mA"),
    0x0E: (False, 0.001, 0.0, "A"),
    0x0F: (False, 0.01, 0.0, "A"),
    0x10: (False, 1.0, 0.0, "ms"),
    0x11: (False, 100.0, 0.0, "ms"),
    0x12: (False, 1.0, 0.0, "s"),
    0x13: (False, 1.0, 0.0, "mOhm"),
    0x14: (False, 1.0, 0.0, "ohm"),
    0x15: (False, 1.0, 0.0, "kOhm"),
    0x16: (False, 0.1, -40.0, "C"),
    0x17: (False, 0.01, 0.0, "kPa"),
    0x18: (False, 0.0117, 0.0, "kPa"),
    0x19: (False, 0.079, 0.0, "kPa"),
    0x1A: (False, 1.0, 0.0, "kPa"),
    0x1B: (False, 10.0, 0.0, "kPa"),
    0x1C: (False, 0.01, 0.0, "deg"),
    0x1D: (False, 0.5, 0.0, "deg"),
    0x1E: (False, 0.0000305, 0.0, ""),
    0x1F: (False, 0.05, 0.0, ""),
    0x20: (False, 0.00390625, 0.0, ""),
    0x21: (False, 1.0, 0.0, "mHz"),
    0x22: (False, 1.0, 0.0, "Hz"),
    0x23: (False, 1.0, 0.0, "kHz"),
    0x24: (False, 1.0, 0.0, "count"),
    0x25: (False, 1.0, 0.0, "km"),
    0x27: (False, 0.01, 0.0, "g/s"),
    0x28: (False, 1.0, 0.0, "g/s"),
    0x29: (False, 0.25, 0.0, "Pa/s"),
    0x2A: (False, 0.001, 0.0, "kg/h"),
    0x2C: (False, 0.01, 0.0, "g"),
    0x2F: (False, 0.01, 0.0, "%"),
    0x30: (False, 0.001526, 0.0, "%"),
    0x31: (False, 0.001, 0.0, "L"),
    0x33: (False, 0.00024414, 0.0, ""),
    0x34: (False, 1.0, 0.0, "min"),
    0x35: (False, 10.0, 0.0, "ms"),
    0x39: (False, 0.01, -327.68, "%"),
    0x81: (True, 1.0, 0.0, ""),
    0x82: (True, 0.1, 0.0, ""),
    0x83: (True, 0.01, 0.0, ""),
    0x8A: (True, 0.122, 0.0, "mV"),
    0x8B: (True, 0.001, 0.0, "V"),
    0x8C: (True, 0.01, 0.0, "V"),
    0x8E: (True, 0.001, 0.0, "A"),
    0x96: (True, 0.1, 0.0, "C"),
    0x99: (True, 0.1, 0.0, "kPa"),
    0x9C: (True, 0.01, 0.0, "deg"),
    0x9D: (True, 0.5, 0.0, "deg"),
    0xA8: (True, 1.0, 0.0, "g/s"),
    0xAF: (True, 0.01, 0.0, "%"),
    0xB0: (True, 0.003052, 0.0, "%"),
    0xFC: (True, 0.01, 0.0, "kPa"),
    0xFD: (True, 0.001, 0.0, "kPa"),
    0xFE: (True, 0.25, 0.0, "Pa"),
}

MID_NAMES = {
    0x01: "Oxygen sensor, bank 1 sensor 1",
    0x02: "Oxygen sensor, bank 1 sensor 2",
    0x03: "Oxygen sensor, bank 1 sensor 3",
    0x04: "Oxygen sensor, bank 1 sensor 4",
    0x05: "Oxygen sensor, bank 2 sensor 1",
    0x06: "Oxygen sensor, bank 2 sensor 2",
    0x07: "Oxygen sensor, bank 2 sensor 3",
    0x08: "Oxygen sensor, bank 2 sensor 4",
    0x21: "Catalyst, bank 1",
    0x22: "Catalyst, bank 2",
    0x31: "EGR monitor, bank 1",
    0x32: "EGR monitor, bank 2",
    0x39: "EVAP leak monitor, 0.150 in",
    0x3A: "EVAP leak monitor, 0.090 in",
    0x3B: "EVAP leak monitor, 0.040 in",
    0x3C: "EVAP leak monitor, 0.020 in",
    0x3D: "EVAP purge flow",
    0x3F: "EVAP monitor",
    0x41: "Oxygen heater, bank 1 sensor 1",
    0x42: "Oxygen heater, bank 1 sensor 2",
    0x45: "Oxygen heater, bank 2 sensor 1",
    0x46: "Oxygen heater, bank 2 sensor 2",
}

SPARK_MONITORS = [
    (0, "Catalyst"),
    (1, "Heated catalyst"),
    (2, "Evaporative system"),
    (3, "Secondary air"),
    (4, "A/C refrigerant"),
    (5, "Oxygen sensor"),
    (6, "Oxygen sensor heater"),
    (7, "EGR system"),
]
DIESEL_MONITORS = [
    (0, "NMHC catalyst"),
    (1, "NOx/SCR"),
    (3, "Boost pressure"),
    (5, "Exhaust gas sensor"),
    (6, "Particulate filter"),
    (7, "EGR and VVT"),
]


def _u16(hi: int, lo: int, signed: bool) -> int:
    raw = (hi << 8) | lo
    if signed and raw >= 0x8000:
        raw -= 0x10000
    return raw


def scale_test(usid: int, raw: int) -> tuple[Optional[float], str]:
    spec = _UAS.get(usid)
    if spec is None:
        return None, f"0x{raw & 0xFFFF:04X}"
    _signed, scale, offset, unit = spec
    value = raw * scale + offset
    return value, _fmt_number(value, unit)


def _fmt_number(value: float, unit: str) -> str:
    if unit in ("rpm", "km/h", "km", "count", "min"):
        text = f"{value:.0f}"
    elif unit in ("V", "kPa"):
        text = f"{value:.3f}" if unit == "V" else f"{value:.2f}"
    elif unit == "mV":
        text = f"{value:.1f}"
    elif unit == "%":
        text = f"{value:.2f}"
    elif abs(value) >= 100:
        text = f"{value:.1f}"
    elif abs(value) >= 1:
        text = f"{value:.3f}"
    else:
        text = f"{value:.4f}"
    return f"{text} {unit}".strip()


# --- live PID catalog -------------------------------------------------------
# SAE J1979 / J1979DA Mode 01. One bus PID can feed several channels
# (narrowband volts and trim, wideband lambda and current, per-sensor bytes).
# Channel ids that are not themselves PIDs set "bus" to the PID to request.
# Formulas are the standard power-of-two scales (2/65536, 8/65536, 100/255,
# signed 16-bit). Display low/high are gauge ranges, not the legal maximum.

def _trim(data: bytes) -> float:
    return (data[0] - 128) * 100.0 / 128.0


def _pct(data: bytes) -> float:
    return data[0] * 100.0 / 255.0


def _temp(data: bytes) -> float:
    return data[0] - 40


def _rpm(data: bytes) -> float:
    return ((data[0] << 8) | data[1]) / 4.0


def _maf(data: bytes) -> float:
    return ((data[0] << 8) | data[1]) / 100.0


def _u16b(data: bytes) -> float:
    return float((data[0] << 8) | data[1])


def _o2_volts(data: bytes) -> float:
    return data[0] / 200.0


def _o2_trim(data: bytes):
    if len(data) < 2 or data[1] == 0xFF:
        return None
    return _trim(data[1:2])


def _lambda_ab(data: bytes) -> float:
    return ((data[0] << 8) | data[1]) / 32768.0


def _wide_volts(data: bytes) -> float:
    return ((data[2] << 8) | data[3]) / 8192.0


def _wide_current(data: bytes) -> float:
    return ((data[2] << 8) | data[3]) / 256.0 - 128.0


def _byte(index: int, scale: float = 1.0, offset: float = 0.0):
    def decode(data: bytes, index: int = index, scale: float = scale, offset: float = offset) -> float:
        return data[index] * scale + offset
    return decode


def _word(index: int, scale: float = 1.0, offset: float = 0.0, signed: bool = False):
    def decode(data: bytes, index: int = index, scale: float = scale, offset: float = offset, signed: bool = signed) -> float:
        raw = (data[index] << 8) | data[index + 1]
        if signed and raw >= 0x8000:
            raw -= 0x10000
        return raw * scale + offset
    return decode


def _dword(index: int, scale: float = 1.0):
    def decode(data: bytes, index: int = index, scale: float = scale) -> float:
        raw = (data[index] << 24) | (data[index + 1] << 16) | (data[index + 2] << 8) | data[index + 3]
        return raw * scale
    return decode


def _mask(mask: int, inner):
    def decode(data: bytes, mask: int = mask, inner=inner):
        if not data or not (data[0] & mask):
            return None
        return inner(data)
    return decode


def _egr_temp(index: int, normal_bit: int, wide_bit: int):
    def decode(data: bytes, index: int = index, normal_bit: int = normal_bit, wide_bit: int = wide_bit):
        if data[0] & (1 << wide_bit):
            return data[index] * 4 - 40
        if data[0] & (1 << normal_bit):
            return float(data[index] - 40)
        return None
    return decode


def _inlet_kpa(index: int, normal_bit: int, wide_bit: int):
    def decode(data: bytes, index: int = index, normal_bit: int = normal_bit, wide_bit: int = wide_bit):
        if data[0] & (1 << wide_bit):
            return data[index] * 8.0
        if data[0] & (1 << normal_bit):
            return float(data[index])
        return None
    return decode


def _fuel_byte(flags: int) -> str:
    names = [
        (0x01, "open loop, cold"),
        (0x02, "closed loop"),
        (0x04, "open loop, load"),
        (0x08, "open loop, fault"),
        (0x10, "closed loop, fault"),
    ]
    hits = [label for bit, label in names if flags & bit]
    return ", ".join(hits) if hits else f"status 0x{flags:02X}"


def _fuel_status(data: bytes) -> str:
    if len(data) > 1 and data[1] not in (0, 0xFF):
        parts = []
        for index, byte in enumerate(data[:2]):
            if byte:
                parts.append(f"{index + 1}: {_fuel_byte(byte)}")
        return ", ".join(parts) if parts else "motor off"
    return _fuel_byte(data[0]) if data else "motor off"


def _mil(data: bytes):
    count = data[0] & 0x7F
    state = "MIL on" if data[0] & 0x80 else "MIL off"
    return float(count), f"{state}, {count} stored"


def _cycle_monitors(data: bytes):
    rows = readiness_rows(bytes(data[:4]), "this drive cycle")
    missing = [row for row in rows if row.supported and not row.complete]
    return float(len(missing)), f"{len(missing)} not complete"


def _named_bits(data: bytes, names: tuple[str, ...]):
    hits = [name for bit, name in enumerate(names) if data[0] & (1 << bit)]
    text = ", ".join(hits) if hits else "none"
    return float(len(hits)), text


_AIR = {
    0x01: "upstream",
    0x02: "downstream of catalyst",
    0x04: "atmosphere or off",
    0x08: "pump on for diagnostics",
}

_OBD_STANDARD = {
    1: "OBD-II (CARB)",
    2: "OBD (EPA)",
    3: "OBD and OBD-II",
    4: "OBD-I",
    5: "Not OBD compliant",
    6: "EOBD",
    7: "EOBD and OBD-II",
    8: "EOBD and OBD",
    9: "EOBD, OBD and OBD-II",
    10: "JOBD",
    11: "JOBD and OBD-II",
    12: "JOBD and EOBD",
    13: "JOBD, EOBD, and OBD-II",
    14: "OBD, EOBD, and KOBD",
    15: "OBD, OBD-II, EOBD, and KOBD",
    17: "EMD",
    18: "EMD+",
    19: "HD OBD-C",
    20: "HD OBD",
    21: "WWH-OBD",
    23: "HD EOBD-I",
    24: "HD EOBD-I N",
    25: "HD EOBD-II",
    26: "HD EOBD-II N",
    27: "HD ZEV",
    28: "OBDBr-1",
    29: "OBDBr-2",
    30: "KOBD",
    31: "IOBD I",
    32: "IOBD II",
    33: "HD EOBD-IV",
    34: "OBD, OBD-II, and HD OBD",
    35: "OBDBr-3",
}

_FUEL_TYPE = {
    0: "Not available",
    1: "Gasoline",
    2: "Methanol",
    3: "Ethanol",
    4: "Diesel",
    5: "LPG",
    6: "CNG",
    7: "Propane",
    8: "Electric",
    9: "Bifuel, gasoline",
    10: "Bifuel, methanol",
    11: "Bifuel, ethanol",
    12: "Bifuel, LPG",
    13: "Bifuel, CNG",
    14: "Bifuel, propane",
    15: "Bifuel, electricity",
    16: "Bifuel, electric and combustion",
    17: "Hybrid gasoline",
    18: "Hybrid ethanol",
    19: "Hybrid diesel",
    20: "Hybrid electric",
    21: "Hybrid, electric and combustion",
    22: "Hybrid regenerative",
    23: "Bifuel, diesel",
}

_EMISSION = {
    0x0E: "HD Euro IV B1",
    0x0F: "HD Euro V B2",
    0x10: "HD Euro EEV C",
}

# Polled ahead of slow channels so rpm, load, and O2 stay fresh on a slow bus.
FAST_BUSES = frozenset({
    "04", "06", "07", "08", "09", "0B", "0C", "0D", "0E", "10", "11",
    "14", "15", "16", "17", "18", "19", "1A", "1B",
    "24", "25", "26", "27", "28", "29", "2A", "2B",
    "34", "35", "36", "37", "38", "39", "3A", "3B",
    "43", "44", "45", "47", "48", "49", "4A", "4B", "4C",
    "52", "5A", "61", "62",
})
_CORE_BUSES = ("0C", "0D", "11", "04")


def _enum_byte(table: dict, prefix: str):
    def decode(data: bytes, table: dict = table, prefix: str = prefix) -> str:
        return table.get(data[0], f"{prefix} 0x{data[0]:02X}")
    return decode


def _pto(data: bytes):
    on = bool(data[0] & 0x01)
    return (1.0 if on else 0.0), ("PTO on" if on else "PTO off")


def _aux_io(data: bytes) -> str:
    rows = (
        (0x01, "PTO", "on", "off"),
        (0x02, "Auto trans", "in gear", "park/neutral"),
        (0x04, "Manual trans", "in gear", "neutral"),
        (0x08, "Glow plug", "on", "off"),
    )
    parts = []
    for mask, label, yes, no in rows:
        if data[0] & mask:
            parts.append(f"{label} {yes if data[1] & mask else no}")
    return ", ".join(parts) if parts else "no auxiliary status"


def _regen(data: bytes):
    if not (data[0] & 0x01):
        return None
    active = bool(data[1] & 0x01)
    return (1.0 if active else 0.0), ("regenerating" if active else "not regenerating")


def _specs() -> dict:
    table: dict[str, dict] = {}

    def add(pid, label, nbytes, unit, decode, low, high, places, bus=None, kind=""):
        item = {
            "label": label, "nbytes": nbytes, "unit": unit, "decode": decode,
            "low": low, "high": high, "places": places,
        }
        if bus:
            item["bus"] = bus
        if kind:
            item["kind"] = kind
        table[pid] = item

    def group(pid, nbytes, rows):
        """rows: (suffix, label, unit, decode, low, high, places, kind). First owns the bus id."""
        for index, (suffix, label, unit, decode, low, high, places, kind) in enumerate(rows):
            if index == 0:
                add(pid, label, nbytes, unit, decode, low, high, places, kind=kind)
            else:
                add(f"{pid}.{suffix}", label, nbytes, unit, decode, low, high, places, bus=pid, kind=kind)

    pct = 100.0 / 255.0
    trim_scale = 100.0 / 128.0
    add("01", "MIL and codes", 4, "", _mil, 0, 10, 0)
    add("03", "Fuel system", 2, "", _fuel_status, None, None, 0)
    add("04", "Engine load", 1, "%", _pct, 0, 100, 0)
    add("05", "Coolant", 1, "C", _temp, -20, 130, 0, kind="temp")
    add("06", "Short trim, bank 1", 1, "%", _trim, -30, 30, 1, kind="trim")
    add("07", "Long trim, bank 1", 1, "%", _trim, -30, 30, 1, kind="trim")
    add("08", "Short trim, bank 2", 1, "%", _trim, -30, 30, 1, kind="trim")
    add("09", "Long trim, bank 2", 1, "%", _trim, -30, 30, 1, kind="trim")
    add("0A", "Fuel pressure", 1, "kPa", _byte(0, 3), 0, 700, 0)
    add("0B", "Manifold pressure", 1, "kPa", _byte(0), 0, 120, 1)
    add("0C", "Engine speed", 2, "rpm", _rpm, 0, 6000, 0)
    add("0D", "Vehicle speed", 1, "km/h", _byte(0), 0, 160, 0)
    add("0E", "Timing advance", 1, "deg", _byte(0, 0.5, -64), -20, 60, 1)
    add("0F", "Intake air", 1, "C", _temp, -40, 80, 0, kind="temp")
    add("10", "Airflow", 2, "g/s", _maf, 0, 250, 1)
    add("11", "Throttle", 1, "%", _pct, 0, 100, 0)
    add("12", "Secondary air", 1, "", _enum_byte(_AIR, "secondary air"), None, None, 0)
    add("13", "O2 sensors present", 1, "", lambda d: _named_bits(d, (
        "B1S1", "B1S2", "B1S3", "B1S4", "B2S1", "B2S2", "B2S3", "B2S4")), 0, 8, 0)
    narrow = (
        ("14", "O2 bank 1 sensor 1"), ("15", "O2 bank 1 sensor 2"),
        ("16", "O2 bank 1 sensor 3"), ("17", "O2 bank 1 sensor 4"),
        ("18", "O2 bank 2 sensor 1"), ("19", "O2 bank 2 sensor 2"),
        ("1A", "O2 bank 2 sensor 3"), ("1B", "O2 bank 2 sensor 4"),
    )
    for pid, label in narrow:
        add(pid, label, 2, "V", _o2_volts, 0, 1, 3)
        add(f"{pid}.T", f"{label} trim", 2, "%", _o2_trim, -30, 30, 1, bus=pid, kind="trim")
    add("1C", "OBD standard", 1, "", _enum_byte(_OBD_STANDARD, "OBD standard"), None, None, 0)
    add("1D", "O2 sensors present, 4 banks", 1, "", lambda d: _named_bits(d, (
        "B1S1", "B1S2", "B2S1", "B2S2", "B3S1", "B3S2", "B4S1", "B4S2")), 0, 8, 0)
    add("1E", "Auxiliary input", 1, "", _pto, 0, 1, 0)
    add("1F", "Run time", 2, "s", _u16b, 0, 3600, 0)
    add("21", "Distance with light on", 2, "km", _u16b, 0, 1000, 0)
    add("22", "Fuel rail pressure", 2, "kPa", _word(0, 0.079), 0, 1000, 1)
    add("23", "Fuel rail gauge pressure", 2, "kPa", _word(0, 10), 0, 20000, 0)
    wide = tuple((f"{pid:02X}", f"S{index}") for index, pid in enumerate(range(0x24, 0x2C), start=1))
    for pid, tag in wide:
        add(pid, f"Lambda {tag}", 4, "lambda", _lambda_ab, 0.5, 1.5, 3)
        add(f"{pid}.V", f"Wideband {tag} voltage", 4, "V", _wide_volts, 0, 5, 3, bus=pid)
    add("2C", "Commanded EGR", 1, "%", _pct, 0, 100, 0)
    add("2D", "EGR error", 1, "%", _trim, -30, 30, 1, kind="trim")
    add("2E", "EVAP purge", 1, "%", _pct, 0, 100, 0)
    add("2F", "Fuel level", 1, "%", _pct, 0, 100, 0)
    add("30", "Warm-ups since clear", 1, "", _byte(0), 0, 255, 0)
    add("31", "Distance since clear", 2, "km", _u16b, 0, 2000, 0)
    add("32", "EVAP vapor pressure", 2, "Pa", _word(0, 0.25, signed=True), -4000, 4000, 2)
    add("33", "Barometric pressure", 1, "kPa", _byte(0), 70, 110, 1)
    current = tuple((f"{pid:02X}", f"S{index}") for index, pid in enumerate(range(0x34, 0x3C), start=1))
    for pid, tag in current:
        add(pid, f"Lambda {tag} current sensor", 4, "lambda", _lambda_ab, 0.5, 1.5, 3)
        add(f"{pid}.I", f"O2 {tag} current", 4, "mA", _wide_current, -15, 15, 2, bus=pid)
    cats = (
        ("3C", "Catalyst temp, bank 1 sensor 1"),
        ("3D", "Catalyst temp, bank 2 sensor 1"),
        ("3E", "Catalyst temp, bank 1 sensor 2"),
        ("3F", "Catalyst temp, bank 2 sensor 2"),
    )
    for pid, label in cats:
        add(pid, label, 2, "C", _word(0, 0.1, -40), 0, 900, 0, kind="temp")
    add("41", "Drive-cycle monitors", 4, "", _cycle_monitors, 0, 11, 0)
    add("42", "Module voltage", 2, "V", _word(0, 0.001), 8, 16, 2)
    add("43", "Absolute load", 2, "%", _word(0, pct), 0, 400, 0)
    add("44", "Commanded equivalence", 2, "lambda", _word(0, 1 / 32768), 0.5, 1.5, 3)
    add("45", "Relative throttle", 1, "%", _pct, 0, 100, 0)
    add("46", "Outside air", 1, "C", _temp, -30, 50, 0, kind="temp")
    add("47", "Absolute throttle B", 1, "%", _pct, 0, 100, 0)
    add("48", "Absolute throttle C", 1, "%", _pct, 0, 100, 0)
    add("49", "Accelerator D", 1, "%", _pct, 0, 100, 0)
    add("4A", "Accelerator E", 1, "%", _pct, 0, 100, 0)
    add("4B", "Accelerator F", 1, "%", _pct, 0, 100, 0)
    add("4C", "Commanded throttle", 1, "%", _pct, 0, 100, 0)
    add("4D", "Time with light on", 2, "min", _u16b, 0, 10000, 0)
    add("4E", "Time since clear", 2, "min", _u16b, 0, 10000, 0)
    group("4F", 4, (
        ("", "Max equivalence", "ratio", _byte(0), 0, 255, 0, ""),
        ("V", "Max O2 voltage", "V", _byte(1), 0, 255, 0, ""),
        ("I", "Max O2 current", "mA", _byte(2), 0, 255, 0, ""),
        ("P", "Max manifold pressure", "kPa", _byte(3, 10), 0, 3000, 0, ""),
    ))
    add("50", "Max airflow", 4, "g/s", _byte(0, 10), 0, 2550, 0)
    add("51", "Fuel type", 1, "", _enum_byte(_FUEL_TYPE, "fuel type"), None, None, 0)
    add("52", "Ethanol", 1, "%", _pct, 0, 100, 0)
    add("53", "EVAP vapor pressure, absolute", 2, "kPa", _word(0, 1 / 200), 0, 120, 2)
    add("54", "EVAP vapor pressure, wide", 2, "Pa", _word(0, 1, signed=True), -8000, 8000, 0)
    trims = (
        ("55", "Secondary short trim, bank 1", "Secondary short trim, bank 3", 0, 1),
        ("56", "Secondary long trim, bank 1", "Secondary long trim, bank 3", 0, 1),
        ("57", "Secondary short trim, bank 2", "Secondary short trim, bank 4", 0, 1),
        ("58", "Secondary long trim, bank 2", "Secondary long trim, bank 4", 0, 1),
    )
    for pid, left, right, _a, _b in trims:
        add(pid, left, 2, "%", _byte(0, trim_scale, -100), -30, 30, 1, kind="trim")
        add(f"{pid}.B", right, 2, "%", _byte(1, trim_scale, -100), -30, 30, 1, bus=pid, kind="trim")
    add("59", "Fuel rail absolute pressure", 2, "kPa", _word(0, 10), 0, 20000, 0)
    add("5A", "Relative accelerator", 1, "%", _pct, 0, 100, 0)
    add("5B", "Hybrid battery life", 1, "%", _pct, 0, 100, 0)
    add("5C", "Oil temperature", 1, "C", _temp, -20, 150, 0, kind="temp")
    add("5D", "Fuel injection timing", 2, "deg", _word(0, 1 / 128, -210), -40, 40, 1)
    add("5E", "Fuel rate", 2, "L/h", _word(0, 0.05), 0, 80, 2)
    add("5F", "Emission requirement", 1, "", _enum_byte(_EMISSION, "emission requirement"), None, None, 0)
    add("61", "Driver demand torque", 1, "%", _byte(0, 1, -125), -25, 110, 0)
    add("62", "Actual engine torque", 1, "%", _byte(0, 1, -125), -25, 110, 0)
    add("63", "Engine reference torque", 2, "Nm", _u16b, 0, 1000, 0)
    torque_points = ("Idle torque", "Torque point 1", "Torque point 2", "Torque point 3", "Torque point 4")
    for index, label in enumerate(torque_points):
        if index == 0:
            add("64", label, 5, "%", _byte(index, 1, -125), -25, 110, 0)
        else:
            add(f"64.{index}", label, 5, "%", _byte(index, 1, -125), -25, 110, 0, bus="64")
    add("65", "Auxiliary outputs", 2, "", _aux_io, None, None, 0)
    group("66", 5, (
        ("A", "Airflow sensor A", "g/s", _mask(0x01, _word(1, 1 / 32)), 0, 250, 1, ""),
        ("B", "Airflow sensor B", "g/s", _mask(0x02, _word(3, 1 / 32)), 0, 250, 1, ""),
    ))
    group("67", 3, (
        ("1", "Coolant sensor 1", "C", _mask(0x01, _byte(1, 1, -40)), -20, 130, 0, "temp"),
        ("2", "Coolant sensor 2", "C", _mask(0x02, _byte(2, 1, -40)), -20, 130, 0, "temp"),
    ))
    iat = (
        (0x01, 1, "Intake bank 1 sensor 1"),
        (0x02, 2, "Intake bank 1 sensor 2"),
        (0x04, 3, "Intake bank 1 sensor 3"),
        (0x08, 4, "Intake bank 2 sensor 1"),
        (0x10, 5, "Intake bank 2 sensor 2"),
        (0x20, 6, "Intake bank 2 sensor 3"),
    )
    group("68", 7, tuple(
        (str(index), label, "C", _mask(mask, _byte(index, 1, -40)), -40, 80, 0, "temp")
        for mask, index, label in iat
    ))
    group("69", 7, (
        ("cmdA", "Commanded EGR A", "%", _mask(0x01, _byte(1, pct)), 0, 100, 0, ""),
        ("actA", "Actual EGR A", "%", _mask(0x02, _byte(2, pct)), 0, 100, 0, ""),
        ("errA", "EGR A error", "%", _mask(0x04, _byte(3, trim_scale, -100)), -30, 30, 1, "trim"),
        ("cmdB", "Commanded EGR B", "%", _mask(0x08, _byte(4, pct)), 0, 100, 0, ""),
        ("actB", "Actual EGR B", "%", _mask(0x10, _byte(5, pct)), 0, 100, 0, ""),
        ("errB", "EGR B error", "%", _mask(0x20, _byte(6, trim_scale, -100)), -30, 30, 1, "trim"),
    ))
    group("6A", 5, (
        ("cmdA", "Commanded intake flow A", "%", _mask(0x01, _byte(1, pct)), 0, 100, 0, ""),
        ("posA", "Intake flow position A", "%", _mask(0x02, _byte(2, pct)), 0, 100, 0, ""),
        ("cmdB", "Commanded intake flow B", "%", _mask(0x04, _byte(3, pct)), 0, 100, 0, ""),
        ("posB", "Intake flow position B", "%", _mask(0x08, _byte(4, pct)), 0, 100, 0, ""),
    ))
    group("6B", 5, (
        ("A", "EGR temp bank 1 sensor 1", "C", _egr_temp(1, 0, 4), 0, 500, 0, "temp"),
        ("C", "EGR temp bank 1 sensor 2", "C", _egr_temp(2, 1, 5), 0, 500, 0, "temp"),
        ("B", "EGR temp bank 2 sensor 1", "C", _egr_temp(3, 2, 6), 0, 500, 0, "temp"),
        ("D", "EGR temp bank 2 sensor 2", "C", _egr_temp(4, 3, 7), 0, 500, 0, "temp"),
    ))
    group("6C", 5, (
        ("cmdA", "Commanded throttle actuator A", "%", _mask(0x01, _byte(1, pct)), 0, 100, 0, ""),
        ("posA", "Relative throttle A", "%", _mask(0x02, _byte(2, pct)), 0, 100, 0, ""),
        ("cmdB", "Commanded throttle actuator B", "%", _mask(0x04, _byte(3, pct)), 0, 100, 0, ""),
        ("posB", "Relative throttle B", "%", _mask(0x08, _byte(4, pct)), 0, 100, 0, ""),
    ))
    group("6D", 11, (
        ("cmdA", "Commanded fuel rail A", "kPa", _mask(0x01, _word(1, 10)), 0, 20000, 0, ""),
        ("actA", "Fuel rail pressure A", "kPa", _mask(0x02, _word(3, 10)), 0, 20000, 0, ""),
        ("tempA", "Fuel rail temp A", "C", _mask(0x04, _byte(5, 1, -40)), -20, 120, 0, "temp"),
        ("cmdB", "Commanded fuel rail B", "kPa", _mask(0x08, _word(6, 10)), 0, 20000, 0, ""),
        ("actB", "Fuel rail pressure B", "kPa", _mask(0x10, _word(8, 10)), 0, 20000, 0, ""),
        ("tempB", "Fuel rail temp B", "C", _mask(0x20, _byte(10, 1, -40)), -20, 120, 0, "temp"),
    ))
    group("6E", 9, (
        ("cmdA", "Commanded injection pressure A", "kPa", _mask(0x01, _word(1, 10)), 0, 20000, 0, ""),
        ("actA", "Injection pressure A", "kPa", _mask(0x02, _word(3, 10)), 0, 20000, 0, ""),
        ("cmdB", "Commanded injection pressure B", "kPa", _mask(0x04, _word(5, 10)), 0, 20000, 0, ""),
        ("actB", "Injection pressure B", "kPa", _mask(0x08, _word(7, 10)), 0, 20000, 0, ""),
    ))
    group("6F", 3, (
        ("A", "Turbo inlet pressure A", "kPa", _inlet_kpa(1, 0, 2), 0, 300, 0, ""),
        ("B", "Turbo inlet pressure B", "kPa", _inlet_kpa(2, 1, 3), 0, 300, 0, ""),
    ))
    group("70", 10, (
        ("cmdA", "Commanded boost A", "kPa", _mask(0x01, _word(1, 1 / 32)), 0, 300, 1, ""),
        ("actA", "Boost pressure A", "kPa", _mask(0x02, _word(3, 1 / 32)), 0, 300, 1, ""),
        ("cmdB", "Commanded boost B", "kPa", _mask(0x08, _word(5, 1 / 32)), 0, 300, 1, ""),
        ("actB", "Boost pressure B", "kPa", _mask(0x10, _word(7, 1 / 32)), 0, 300, 1, ""),
    ))
    group("71", 6, (
        ("cmdA", "Commanded VGT A", "%", _mask(0x01, _byte(1, pct)), 0, 100, 0, ""),
        ("posA", "VGT position A", "%", _mask(0x02, _byte(2, pct)), 0, 100, 0, ""),
        ("cmdB", "Commanded VGT B", "%", _mask(0x08, _byte(3, pct)), 0, 100, 0, ""),
        ("posB", "VGT position B", "%", _mask(0x10, _byte(4, pct)), 0, 100, 0, ""),
    ))
    group("72", 5, (
        ("cmdA", "Commanded wastegate A", "%", _mask(0x01, _byte(1, pct)), 0, 100, 0, ""),
        ("posA", "Wastegate position A", "%", _mask(0x02, _byte(2, pct)), 0, 100, 0, ""),
        ("cmdB", "Commanded wastegate B", "%", _mask(0x04, _byte(3, pct)), 0, 100, 0, ""),
        ("posB", "Wastegate position B", "%", _mask(0x08, _byte(4, pct)), 0, 100, 0, ""),
    ))
    group("73", 5, (
        ("1", "Exhaust pressure bank 1", "kPa", _mask(0x01, _word(1, 0.01)), 0, 500, 1, ""),
        ("2", "Exhaust pressure bank 2", "kPa", _mask(0x02, _word(3, 0.01)), 0, 500, 1, ""),
    ))
    group("74", 5, (
        ("A", "Turbo speed A", "rpm", _mask(0x01, _word(1, 10)), 0, 200000, 0, ""),
        ("B", "Turbo speed B", "rpm", _mask(0x02, _word(3, 10)), 0, 200000, 0, ""),
    ))
    def _turbo_temps(bank: str):
        return (
            ("in", f"Turbo {bank} compressor inlet", "C", _mask(0x01, _byte(1, 1, -40)), -20, 200, 0, "temp"),
            ("out", f"Turbo {bank} compressor outlet", "C", _mask(0x02, _byte(2, 1, -40)), -20, 200, 0, "temp"),
            ("tin", f"Turbo {bank} turbine inlet", "C", _mask(0x04, _word(3, 0.1, -40)), 0, 900, 0, "temp"),
            ("tout", f"Turbo {bank} turbine outlet", "C", _mask(0x08, _word(5, 0.1, -40)), 0, 900, 0, "temp"),
        )
    group("75", 7, _turbo_temps("A"))
    group("76", 7, _turbo_temps("B"))
    group("77", 5, (
        ("11", "Charge air bank 1 sensor 1", "C", _mask(0x01, _byte(1, 1, -40)), -20, 200, 0, "temp"),
        ("12", "Charge air bank 1 sensor 2", "C", _mask(0x02, _byte(2, 1, -40)), -20, 200, 0, "temp"),
        ("21", "Charge air bank 2 sensor 1", "C", _mask(0x04, _byte(3, 1, -40)), -20, 200, 0, "temp"),
        ("22", "Charge air bank 2 sensor 2", "C", _mask(0x08, _byte(4, 1, -40)), -20, 200, 0, "temp"),
    ))

    def _egt(pid_count_start: int):
        rows = []
        for sensor in range(4):
            rows.append((
                str(sensor + 1),
                f"Exhaust temp sensor {pid_count_start + sensor}",
                "C",
                _mask(1 << sensor, _word(1 + sensor * 2, 0.1, -40)),
                0, 900, 0, "temp",
            ))
        return tuple(rows)

    group("78", 9, _egt(1))
    group("79", 9, _egt(1))
    group("7A", 7, (
        ("d", "DPF bank 1 delta pressure", "kPa", _mask(0x01, _word(1, 0.01, signed=True)), -30, 30, 2, ""),
        ("in", "DPF bank 1 inlet pressure", "kPa", _mask(0x02, _word(3, 0.01)), 0, 200, 1, ""),
        ("out", "DPF bank 1 outlet pressure", "kPa", _mask(0x04, _word(5, 0.01)), 0, 200, 1, ""),
    ))
    group("7B", 7, (
        ("d", "DPF bank 2 delta pressure", "kPa", _mask(0x01, _word(1, 0.01, signed=True)), -30, 30, 2, ""),
        ("in", "DPF bank 2 inlet pressure", "kPa", _mask(0x02, _word(3, 0.01)), 0, 200, 1, ""),
        ("out", "DPF bank 2 outlet pressure", "kPa", _mask(0x04, _word(5, 0.01)), 0, 200, 1, ""),
    ))
    group("7C", 9, (
        ("1in", "DPF bank 1 inlet temp", "C", _mask(0x01, _word(1, 0.1, -40)), 0, 900, 0, "temp"),
        ("1out", "DPF bank 1 outlet temp", "C", _mask(0x02, _word(3, 0.1, -40)), 0, 900, 0, "temp"),
        ("2in", "DPF bank 2 inlet temp", "C", _mask(0x04, _word(5, 0.1, -40)), 0, 900, 0, "temp"),
        ("2out", "DPF bank 2 outlet temp", "C", _mask(0x08, _word(7, 0.1, -40)), 0, 900, 0, "temp"),
    ))
    group("7F", 13, (
        ("run", "Total engine run time", "s", _mask(0x01, _dword(1)), 0, 1000000, 0, ""),
        ("idle", "Total idle run time", "s", _mask(0x02, _dword(5)), 0, 1000000, 0, ""),
        ("pto", "Run time with PTO", "s", _mask(0x04, _dword(9)), 0, 1000000, 0, ""),
    ))
    group("83", 9, (
        ("11", "NOx bank 1 sensor 1", "ppm", _mask(0x01, _word(1)), 0, 3000, 0, ""),
        ("12", "NOx bank 1 sensor 2", "ppm", _mask(0x02, _word(3)), 0, 3000, 0, ""),
        ("21", "NOx bank 2 sensor 1", "ppm", _mask(0x04, _word(5)), 0, 3000, 0, ""),
        ("22", "NOx bank 2 sensor 2", "ppm", _mask(0x08, _word(7)), 0, 3000, 0, ""),
    ))
    add("84", "Manifold surface temp", 1, "C", _temp, -20, 120, 0, kind="temp")
    group("85", 10, (
        ("use", "Reagent consumption", "L/h", _mask(0x01, _word(1, 1 / 200)), 0, 5, 3, ""),
        ("dem", "Reagent demanded", "L/h", _mask(0x02, _word(3, 1 / 200)), 0, 5, 3, ""),
        ("lvl", "Reagent tank level", "%", _mask(0x04, _byte(5, pct)), 0, 100, 0, ""),
        ("warn", "NOx warning run time", "s", _mask(0x08, _dword(6)), 0, 1000000, 0, ""),
    ))
    group("86", 5, (
        ("1", "Soot bank 1", "mg/m3", _mask(0x01, _word(1, 0.0125)), 0, 50, 2, ""),
        ("2", "Soot bank 2", "mg/m3", _mask(0x02, _word(3, 0.0125)), 0, 50, 2, ""),
    ))
    group("87", 5, (
        ("A", "Manifold pressure A", "kPa", _mask(0x01, _word(1, 1 / 32)), 0, 300, 1, ""),
        ("B", "Manifold pressure B", "kPa", _mask(0x02, _word(3, 1 / 32)), 0, 300, 1, ""),
    ))
    group("8B", 7, (
        ("regen", "DPF regeneration", "", _regen, 0, 1, 0, ""),
        ("trig", "DPF regen trigger", "%", _mask(0x10, _byte(2, pct)), 0, 100, 0, ""),
        ("time", "Average DPF regen interval", "min", _mask(0x20, _word(3)), 0, 1000, 0, ""),
        ("dist", "Average DPF regen distance", "km", _mask(0x40, _word(5)), 0, 1000, 0, ""),
    ))
    wide_ext = (
        (0x01, 1, "O2 concentration B1S1", 0.001526, "%"),
        (0x02, 3, "O2 concentration B1S2", 0.001526, "%"),
        (0x04, 5, "O2 concentration B2S1", 0.001526, "%"),
        (0x08, 7, "O2 concentration B2S2", 0.001526, "%"),
        (0x10, 9, "Wideband lambda B1S1", 0.000122, "lambda"),
        (0x20, 11, "Wideband lambda B1S2", 0.000122, "lambda"),
        (0x40, 13, "Wideband lambda B2S1", 0.000122, "lambda"),
        (0x80, 15, "Wideband lambda B2S2", 0.000122, "lambda"),
    )
    group("8C", 17, tuple(
        (str(index), label, unit, _mask(mask, _word(index, scale)), 0, 2 if unit == "lambda" else 25, 3, "")
        for mask, index, label, scale, unit in wide_ext
    ))
    add("8D", "Absolute throttle G", 1, "%", _pct, 0, 100, 0)
    add("8E", "Engine friction torque", 1, "%", _byte(0, 1, -125), -25, 110, 0)
    group("8F", 7, (
        ("1", "PM sensor bank 1", "%", _mask(0x02, _word(2, 0.01)), 0, 100, 1, ""),
        ("2", "PM sensor bank 2", "%", _mask(0x08, _word(5, 0.01)), 0, 100, 1, ""),
    ))
    group("98", 9, _egt(1))
    group("99", 9, _egt(1))
    # PID 78/79 are sensors 1-4. PID 98/99 are sensors 5-8 of the same banks.
    for pid, bank, start in (("78", "bank 1", 1), ("79", "bank 2", 1), ("98", "bank 1", 5), ("99", "bank 2", 5)):
        for offset in range(4):
            key = pid if offset == 0 else f"{pid}.{offset + 1}"
            table[key]["label"] = f"Exhaust temp {bank} sensor {start + offset}"
    add("A2", "Cylinder fuel rate", 2, "mg/stroke", _word(0, 1 / 32), 0, 80, 2)
    group("A4", 4, (
        ("", "Transmission gear ratio", "ratio", _mask(0x02, _word(2, 0.001)), 0, 12, 3, ""),
    ))
    group("A5", 4, (
        ("", "DEF dosing", "%", _mask(0x01, _byte(1, 0.5)), 0, 100, 1, ""),
    ))
    add("A6", "Odometer", 4, "km", _dword(0, 0.1), 0, 400000, 0)
    table["RV"] = {
        "label": "Battery", "nbytes": 0, "unit": "V", "decode": None,
        "low": 8, "high": 16, "places": 1,
    }
    return table


PIDS = _specs()
PID_BYTES = {
    pid: spec["nbytes"]
    for pid, spec in PIDS.items()
    if spec["nbytes"] and spec.get("bus", pid) == pid
}


def bus_of(pid: str) -> str:
    spec = PIDS.get(pid)
    if not spec:
        return pid
    return spec.get("bus", pid)


def is_available(pid: str, supported: set) -> bool:
    """True when this gauge can be read from the PIDs the vehicle reported."""
    if pid == "RV":
        return True
    spec = PIDS.get(pid)
    if spec is None or spec.get("decode") is None or not supported:
        return False
    return bus_of(pid) in supported


def channels_for(supported: set, prefer=()) -> list[str]:
    """Every catalog channel whose Mode 01 PID the vehicle supports, plus battery.

    ``prefer`` is ordered first (the historic default gauges), with any extra
    channels of those same PIDs kept beside them. Battery is last.
    """
    selected: list[str] = []
    seen: set[str] = set()

    def add(pid: str) -> None:
        if pid in seen or not is_available(pid, supported):
            return
        seen.add(pid)
        selected.append(pid)

    for pid in prefer:
        if pid == "RV":
            continue
        add(pid)
        bus = bus_of(pid)
        for extra in PIDS:
            if extra != pid and bus_of(extra) == bus:
                add(extra)
    for pid in PIDS:
        if pid != "RV":
            add(pid)
    add("RV")
    return selected


def unknown_pids(supported: set) -> list[str]:
    """Mode 01 PIDs the ECU reports that this catalog does not decode."""
    known = {bus_of(pid) for pid in PIDS if pid != "RV"}
    return sorted(pid for pid in supported if pid not in known)


def schedule_buses(buses: list[str], is_can: bool) -> list[str]:
    """Ask for fast channels first. On a slow bus, refresh them during the sweep."""
    fast = [pid for pid in buses if pid in FAST_BUSES]
    slow = [pid for pid in buses if pid not in FAST_BUSES]
    if is_can or len(buses) <= 8 or not slow:
        return fast + slow
    core = [pid for pid in _CORE_BUSES if pid in set(buses)]
    if not core:
        return fast + slow
    schedule = list(fast)
    for index, pid in enumerate(slow):
        schedule.append(pid)
        if (index + 1) % 4 == 0:
            schedule.extend(core)
    return schedule


def _bus_groups(buses: list[str], batch: bool) -> list[list[str]]:
    if not batch:
        return [[pid] for pid in buses]
    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for pid in buses:
        nbytes = PID_BYTES.get(pid, 1)
        if current and (len(current) >= 6 or size + nbytes > 20):
            groups.append(current)
            current = []
            size = 0
        current.append(pid)
        size += nbytes
    if current:
        groups.append(current)
    return groups


def convert(value: float, unit: str, system: str) -> tuple[float, str]:
    if unit == "F" and system != "us":
        return (value - 32.0) * 5.0 / 9.0, "C"
    if system == "us":
        if unit == "C":
            return value * 9.0 / 5.0 + 32.0, "F"
        if unit == "km/h":
            return value * 0.621371, "mph"
        if unit == "km":
            return value * 0.621371, "mi"
        if unit == "kPa":
            return value * 0.145038, "psi"
        if unit == "Pa":
            return value * 0.00401463077, "inH2O"
        if unit == "L/h":
            return value / 3.78541, "gal/h"
        if unit == "g/s":
            return value * 0.132277, "lb/min"
        if unit == "Nm":
            return value * 0.737562, "lb-ft"
    return value, unit


def _limits(spec: dict, system: str) -> tuple[float, float]:
    low, high = spec["low"], spec["high"]
    if low is None or high is None:
        return 0, 1
    low, _unit = convert(low, spec["unit"], system)
    high, _unit = convert(high, spec["unit"], system)
    return low, high


def reading_from(pid: str, data: bytes, system: str) -> Optional[Reading]:
    spec = PIDS.get(pid)
    if spec is None or spec["decode"] is None:
        return None
    if len(data) < spec["nbytes"]:
        return None
    decoded = spec["decode"](data[: spec["nbytes"]])
    if decoded is None:
        return None
    if isinstance(decoded, str):
        return Reading(pid, spec["label"], decoded, None, 0, 1)
    if isinstance(decoded, tuple):
        number, text = decoded
        if number is None:
            return Reading(pid, spec["label"], text, None, 0, 1)
        number, _unit = convert(float(number), spec["unit"], system)
        low, high = _limits(spec, system)
        return Reading(pid, spec["label"], text, number, low, high)
    number, unit = convert(float(decoded), spec["unit"], system)
    low, high = _limits(spec, system)
    places = spec["places"]
    if unit == "s":
        text = _clock(number)
    else:
        text = f"{number:.{places}f} {unit}".strip()
    return Reading(pid, spec["label"], text, number, low, high)


def _clock(seconds: float) -> str:
    total = int(seconds)
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


# --- framing ----------------------------------------------------------------

# Positive responses plus the negative-response service (0x7F).
# 0x61 is a positive Mode 21 reply and 0x62 is a positive Mode 22 reply.
# They are accepted so a manufacturer PID can be read, and they do not
# change how Mode 01 / 03 / 09 frames are parsed.
_SERVICE_BYTES = {0x41, 0x42, 0x43, 0x44, 0x46, 0x47, 0x49, 0x4A, 0x61, 0x62, 0x7F}
_SERVICE_TOKENS = {f"{byte:02X}" for byte in _SERVICE_BYTES}

# Whole status lines from the adapter. A line that also contains an OBD
# header is kept: some clones glue "SEARCHING..." onto the first frame.
_STATUS_MARKERS = (
    "SEARCHING",
    "BUS INIT",
    "UNABLE",
    "NO DATA",
    "ERROR",
    "STOPPED",
    "BUFFER FULL",
    "ACT ALERT",
    "LV RESET",
    "?",
)


def _tokens(line: str) -> list[str]:
    out = []
    for token in line.upper().replace(":", " ").split():
        if 1 <= len(token) <= 8 and all(ch in "0123456789ABCDEF" for ch in token):
            out.append(token)
    return out


def _legacy_bytes(tokens: list[str]) -> Optional[list[int]]:
    """J1850 / ISO / KWP lines are one byte per token. A 3-nibble CAN id is not."""
    if not tokens or any(len(token) != 2 for token in tokens):
        return None
    try:
        return [int(token, 16) for token in tokens]
    except ValueError:
        return None


def _legacy_header(tokens: list[str]) -> bool:
    raw = _legacy_bytes(tokens)
    if not raw:
        return False
    # ISO 9141 and J1850: priority, tester 0x6B, ecu, service.
    # KWP with the length in the format byte: format, tester 0xF1, ecu, service.
    if len(raw) >= 4 and raw[1] in (0x6B, 0xF1) and raw[3] in _SERVICE_BYTES:
        return True
    # KWP with a separate length byte: format (length bits clear), tester, ecu, length, service.
    if (
        len(raw) >= 5
        and (raw[0] & 0x80)
        and (raw[0] & 0x3F) == 0
        and raw[1] in (0xF1, 0x33)
        and raw[4] in _SERVICE_BYTES
    ):
        return True
    return False


def _can_header(tokens: list[str]) -> bool:
    if not tokens:
        return False
    # 11-bit ids are 3 hex digits (7E8). A packed 29-bit id is 8 (18DAF110).
    if len(tokens[0]) in (3, 8):
        return True
    # Spaced 29-bit id, the form ELM327 prints when spaces are on: 18 DA F1 10.
    if len(tokens) >= 4 and tokens[0] in ("18", "19") and tokens[1] in ("DA", "DB", "D8", "D0"):
        return True
    return False


def _status_line(line: str) -> bool:
    upper = line.upper().strip()
    if not upper or upper in ("OK", ">", "ELM327"):
        return True
    tokens = _tokens(upper)
    if _legacy_header(tokens) or _can_header(tokens):
        return False
    if tokens and tokens[0] in _SERVICE_TOKENS and len(tokens) >= 2:
        return False
    return any(marker in upper for marker in _STATUS_MARKERS)


def _legacy_message(tokens: list[str]) -> Optional[tuple[str, bytes]]:
    raw = _legacy_bytes(tokens)
    if not raw:
        return None
    if (
        len(raw) >= 5
        and (raw[0] & 0x80)
        and (raw[0] & 0x3F) == 0
        and raw[1] in (0xF1, 0x33)
        and raw[4] in _SERVICE_BYTES
    ):
        length = raw[3]
        data = raw[4:4 + length] if 0 < length <= len(raw) - 4 else raw[4:]
        if data and data[0] in _SERVICE_BYTES:
            return f"{raw[2]:02X}", bytes(data)
    # 3-byte header. Checked before the headerless form because J1850 PWM
    # uses priority 0x41, which is also the mode-01 response service.
    if len(raw) >= 4 and raw[1] in (0x6B, 0xF1) and raw[3] in _SERVICE_BYTES:
        return f"{raw[2]:02X}", bytes(raw[3:])
    if raw[0] in _SERVICE_BYTES:
        return "ECU", bytes(raw)
    return None


def _split_can(tokens: list[str]) -> Optional[tuple[str, list[int]]]:
    if len(tokens) >= 2 and len(tokens[0]) in (3, 8):
        try:
            return tokens[0], [int(token, 16) for token in tokens[1:]]
        except ValueError:
            return None
    if (
        len(tokens) >= 5
        and tokens[0] in ("18", "19")
        and tokens[1] in ("DA", "DB", "D8", "D0")
        and all(len(token) == 2 for token in tokens[:4])
    ):
        try:
            return "".join(tokens[:4]), [int(token, 16) for token in tokens[4:]]
        except ValueError:
            return None
    return None


def _absorb_can(messages: list[tuple[str, bytes]], pending: dict, ecu: str, body: list[int]) -> None:
    pci = body[0]
    kind = pci >> 4
    rest = body[1:]
    if kind == 0 and rest:
        length = pci & 0x0F
        data = bytes(rest[:length])
        if data and data[0] in _SERVICE_BYTES:
            messages.append((ecu, data))
            return
    if kind == 1 and rest:
        total = ((pci & 0x0F) << 8) | rest[0]
        pending[ecu] = {"need": total, "data": bytearray(rest[1:]), "next": 1}
        if len(pending[ecu]["data"]) >= total:
            messages.append((ecu, bytes(pending[ecu]["data"][:total])))
            del pending[ecu]
        return
    if kind == 2 and ecu in pending:
        state = pending[ecu]
        seq = pci & 0x0F
        if seq == state["next"]:
            state["data"].extend(rest)
            state["next"] = (seq + 1) & 0x0F
            if len(state["data"]) >= state["need"]:
                messages.append((ecu, bytes(state["data"][: state["need"]])))
                del pending[ecu]
        return
    if kind == 3:
        return
    # CAN auto-format already removed the PCI byte.
    if body[0] in _SERVICE_BYTES:
        messages.append((ecu, bytes(body)))


def payloads(lines: list[str], is_can: bool) -> list[tuple[str, bytes]]:
    """Reassemble adapter lines into (ecu, data) OBD payloads."""
    messages: list[tuple[str, bytes]] = []
    if not is_can:
        for line in lines:
            if _status_line(line):
                continue
            parsed = _legacy_message(_tokens(line))
            if parsed:
                messages.append(parsed)
        return messages

    pending: dict[str, dict] = {}
    for line in lines:
        if _status_line(line):
            continue
        tokens = _tokens(line)
        # A J1850/ISO/KWP header must not be read as CAN. Priority 0x41 on
        # J1850 PWM otherwise looks like a CAN service byte.
        if _legacy_header(tokens):
            continue
        split = _split_can(tokens)
        if split is None:
            if tokens and tokens[0] in _SERVICE_TOKENS:
                try:
                    messages.append(("ECU", bytes(int(token, 16) for token in tokens)))
                except ValueError:
                    pass
            elif len(tokens) > 1 and tokens[1] in _SERVICE_TOKENS and len(tokens[0]) <= 3:
                try:
                    messages.append((tokens[0], bytes(int(token, 16) for token in tokens[1:])))
                except ValueError:
                    pass
            continue
        ecu, body = split
        if body:
            _absorb_can(messages, pending, ecu, body)
    return messages


def interpret(lines: list[str], is_can: Optional[bool] = None) -> list[tuple[str, bytes]]:
    """Pick a framer. Pass None only while the protocol is still unknown."""
    if is_can is True:
        return payloads(lines, True)
    if is_can is False:
        return payloads(lines, False)
    legacy_like = False
    can_like = False
    for line in lines:
        tokens = _tokens(line)
        legacy_like = legacy_like or bool(_legacy_header(tokens))
        can_like = can_like or _can_header(tokens)
    if legacy_like and not can_like:
        return payloads(lines, False)
    if can_like and not legacy_like:
        return payloads(lines, True)
    can = payloads(lines, True)
    legacy = payloads(lines, False)
    if _has_pid00(legacy) and not _has_pid00(can):
        return legacy
    if _has_positive(can):
        return can
    return legacy or can


def _prefer(messages: list[tuple[str, bytes]], service: int) -> list[tuple[str, bytes]]:
    matched = [(ecu, data) for ecu, data in messages if data and data[0] == service]
    return matched or messages


def parse_pid_stream(data: bytes) -> dict[str, bytes]:
    """Walk a mode-01 payload that may pack several PIDs after the 0x41."""
    found: dict[str, bytes] = {}
    if not data or data[0] != 0x41:
        return found
    index = 1
    while index < len(data):
        pid = f"{data[index]:02X}"
        size = PID_BYTES.get(pid)
        if size is None or index + 1 + size > len(data):
            break
        found[pid] = bytes(data[index + 1: index + 1 + size])
        index += 1 + size
    return found


def decode_codes(data: bytes, is_can: bool) -> list[str]:
    if len(data) < 2 or data[0] not in (0x43, 0x47, 0x4A):
        return []
    body = list(data[1:])
    if is_can:
        count = body[0] if body else 0
        body = body[1:]
        pair_count = min(count, len(body) // 2)
    else:
        pair_count = len(body) // 2
    codes = []
    for index in range(pair_count):
        high, low = body[index * 2], body[index * 2 + 1]
        if high == 0 and low == 0:
            continue
        codes.append(dtc_code(high, low))
    return codes


def decode_mil(data: bytes) -> Optional[dict]:
    if len(data) < 3 or data[0] != 0x41 or data[1] != 0x01:
        return None
    return {"mil": bool(data[2] & 0x80), "count": data[2] & 0x7F, "bytes": data[2:6]}


def readiness_rows(data: bytes, cycle: str) -> list[MonitorRow]:
    """data is the four status bytes A B C D, or a full 41 01 payload."""
    if len(data) >= 6 and data[0] == 0x41:
        raw = data[2:6]
    else:
        raw = data
    if len(raw) < 4:
        return []
    _a, b, c, d = raw[0], raw[1], raw[2], raw[3]
    spark = (b & 0x08) == 0
    rows = []
    continuous = [("Misfire", 0), ("Fuel system", 1), ("Components", 2)]
    for name, bit in continuous:
        supported = bool(b & (1 << bit))
        complete = supported and not bool(b & (1 << (bit + 4)))
        rows.append(MonitorRow(name, supported, complete, cycle))
    table = SPARK_MONITORS if spark else DIESEL_MONITORS
    for bit, name in table:
        supported = bool(c & (1 << bit))
        complete = supported and not bool(d & (1 << bit))
        rows.append(MonitorRow(name, supported, complete, cycle))
    return rows


def decode_freeze_dtc(data: bytes) -> Optional[str]:
    # 42 02 frame hi lo
    if len(data) < 5 or data[0] != 0x42 or data[1] != 0x02:
        return None
    if data[3] == 0 and data[4] == 0:
        return None
    return dtc_code(data[3], data[4])


def ascii_field(data: bytes, service_pid: int) -> str:
    if len(data) < 3 or data[0] != 0x49 or data[1] != service_pid:
        return ""
    raw = data[3:]
    if not raw:
        return ""
    printable = sum(32 <= byte < 127 or byte == 0 for byte in raw) / len(raw)
    if printable < 0.75:
        return raw.hex().upper()
    chars = []
    for byte in raw:
        if byte == 0:
            chars.append(" ")
        elif 32 <= byte < 127:
            chars.append(chr(byte))
    return " ".join("".join(chars).replace(" -", " - ").split())


def join_info(messages: list[tuple[str, bytes]], pid: int) -> str:
    """Join mode-09 frames. CAN is usually one frame; J1850 and ISO send several."""
    by_ecu: dict[str, list[tuple[int, str]]] = {}
    for ecu, data in messages:
        if len(data) < 3 or data[0] != 0x49 or data[1] != pid:
            continue
        text = ascii_field(data, pid)
        if not text:
            continue
        by_ecu.setdefault(ecu, []).append((data[2], text))
    if not by_ecu:
        return ""
    frames = next(iter(by_ecu.values()))
    frames.sort()
    seen: set[int] = set()
    parts: list[str] = []
    for index, text in frames:
        if index in seen:
            continue
        seen.add(index)
        parts.append(text)
    return "".join(parts).strip()


def supported_from_bitmap(base: int, data: bytes, service: int = 0x41) -> set[int]:
    if len(data) < 6 or data[0] != service or data[1] != base:
        return set()
    found = set()
    for index, byte in enumerate(data[2:6]):
        for bit in range(8):
            if byte & (0x80 >> bit):
                found.add(base + 1 + index * 8 + bit)
    return found


def parse_mode06(data: bytes) -> list[tuple[int, int, int, int, int, int]]:
    """Return standard (mid, tid, usid, value, minimum, maximum) records.

    Some modules, including this Jeep's PCM, answer mode 06 with a layout that
    is not the standard 8-byte test record. Those payloads are skipped so a
    misread byte is never called a failed test.
    """
    if len(data) < 10 or data[0] != 0x46:
        return []
    mid = data[1]
    if mid % 0x20 == 0 or mid >= 0x80:
        return []
    body = data[2:]
    if len(body) % 8 != 0:
        return []
    rows = []
    while body:
        tid, usid = body[0], body[1]
        spec = _UAS.get(usid)
        signed = bool(spec[0]) if spec else False
        value = _u16(body[2], body[3], signed)
        minimum = _u16(body[4], body[5], signed)
        maximum = _u16(body[6], body[7], signed)
        no_max = (not signed and maximum == 0xFFFF) or (signed and maximum >= 32767)
        aligned = spec is not None and tid not in (0x00, 0xFF) and (no_max or minimum <= maximum)
        if aligned:
            rows.append((mid, tid, usid, value, minimum, maximum))
        body = body[8:]
    return rows


def mode06_supported(data: bytes) -> set[int]:
    if len(data) < 6 or data[0] != 0x46 or data[1] % 0x20 != 0:
        return set()
    base = data[1]
    found = set()
    for index, byte in enumerate(data[2:6]):
        for bit in range(8):
            if byte & (0x80 >> bit):
                found.add(base + 1 + index * 8 + bit)
    return found


def judge_test(usid: int, value: int, minimum: int, maximum: int) -> tuple[str, str, str, str]:
    signed = bool(_UAS.get(usid, (False,))[0])
    has_min = not (signed and minimum <= -32768)
    has_max = not ((not signed and maximum == 0xFFFF) or (signed and maximum >= 32767))
    v_num, v_text = scale_test(usid, value)
    _n, min_text = scale_test(usid, minimum) if has_min else (None, "no limit")
    _n, max_text = scale_test(usid, maximum) if has_max else (None, "no limit")
    if minimum == 0 and maximum == 0:
        result = "not run"
    elif v_num is None or (not has_min and not has_max):
        result = "recorded"
    else:
        ok = True
        if has_min and v_num < scale_test(usid, minimum)[0]:
            ok = False
        if has_max and v_num > scale_test(usid, maximum)[0]:
            ok = False
        result = "inside limits" if ok else "outside limits"
    return v_text, min_text, max_text, result


# --- adapter ----------------------------------------------------------------

class Link:
    def __init__(self) -> None:
        self.ser: Optional[serial.Serial] = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.facts = VehicleFacts()
        self.is_can = True
        self.protocol_id = ""
        self.port_name = ""
        self.custom_specs: list = []
        self.tft_candidate = None
        self.tft_note = ""
        self._last_voltage = 0.0
        self._voltage_at = 0.0
        self.batch_ok = True

    def open(self, port: str) -> None:
        self.port_name = port
        try:
            self.ser = serial.Serial(port, BAUD, timeout=0.1, write_timeout=2)
        except serial.SerialException as exc:
            raise ScanError(
                f"Could not open {port}. Close any other app using the cable, then try again.\n{exc}"
            ) from exc

    def close(self) -> None:
        self.stop.set()
        if self.ser is not None:
            try:
                self.ser.close()
            except serial.SerialException:
                pass
            self.ser = None

    def command(self, cmd: str, timeout: float = 2.5) -> list[str]:
        if self.ser is None:
            raise ScanError("The cable is not open.")
        self.ser.reset_input_buffer()
        self.ser.write(f"{cmd}\r".encode("ascii"))
        buffer = bytearray()
        deadline = time.time() + timeout
        while time.time() < deadline:
            waiting = self.ser.in_waiting
            chunk = self.ser.read(waiting or 1)
            if chunk:
                buffer += chunk
                if b">" in buffer:
                    break
            else:
                time.sleep(0.02)
        text = buffer.decode("ascii", "replace")
        if ">" not in text:
            raise ScanError("The adapter stopped answering. Unplug the USB end, plug it back in, and connect again.")
        lines = []
        for line in text.replace("\r", "\n").split("\n"):
            cleaned = line.replace(">", " ").strip()
            if not cleaned or cleaned.upper() == cmd.upper():
                continue
            lines.append(cleaned)
        return lines

    def raw_command(self, text: str, timeout: float = 3.0) -> list[str]:
        """Send one console command. Mode 04 stays on the Codes tab."""
        from obd.console import blocked_reason, normalize_command

        reason = blocked_reason(text)
        if reason:
            raise ScanError(reason)
        command = normalize_command(text)
        with self.lock:
            return self.command(command, timeout=timeout)

    def initialize(self, prefer: str = "", on_status: Optional[Callable[[str], None]] = None) -> VehicleFacts:
        """Find the bus, then the PIDs this vehicle actually implements.

        ``prefer`` is a protocol number to try first (a manual choice, or the
        one that worked on this vehicle last time). An empty string starts
        with automatic detection. A miss falls through the standard buses.

        ``on_status`` receives short progress lines such as
        ``Trying SAE J1850 VPW...``. It must not call back into the link.
        """
        with self.lock:
            self._report_status(on_status, "Waking the adapter...")
            if not self._probe():
                raise ScanError(
                    "The cable did not answer. Try the other USB port, install its driver, "
                    "and close any other OBD program. Speeds 115200, 38400, and 9600 were tried."
                )
            # ATAL is intentionally not here. Allowing long messages makes an
            # ELM327 mis-read SAE J1850 (the bus in a 2001 GM truck) and the
            # search returns FB ERROR or NO DATA. CAN is unaffected, which is
            # why a 2005 Audi still connected. Long messages are enabled only
            # after a K-line protocol is known. ATAT2 waits a little longer
            # than the default adaptive timing, which old GM modules need.
            for setup in ("ATE0", "ATL0", "ATS1", "ATH1", "ATCAF1", "ATAT2", "ATNL"):
                self._ok(setup)
            name = _adapter_text(self._optional("STDI", 2)) or "OBD adapter"
            chip = _adapter_text(self._optional("STI", 2))
            adapter_name = f"{name}  ({chip})" if chip else name
            voltage = self._voltage_unlocked()
            if voltage is not None and voltage < 6:
                raise ScanError(
                    "The cable is awake on USB, but the vehicle is not powering it "
                    f"({voltage:.1f} V). Plug into the diagnostic port and turn the key to ON."
                )
            attempts: list[str] = []
            locked = self._search(prefer, attempts, on_status)
            if not locked:
                raise ScanError(_search_error(attempts))
            protocol_id, described = self._read_protocol(locked)
            self.protocol_id = protocol_id
            self.is_can = protocol_id in CAN
            self.batch_ok = self.is_can
            self._apply_protocol_quirks(protocol_id)
            self._report_status(on_status, "Reading the sensors this vehicle supports...")
            supported = self._discover_unlocked()
            info, info_supported = self._info_best_effort()
            if prefer and protocol_id == prefer and attempts[:1] == [prefer]:
                how = "selected"
            elif attempts == ["0"]:
                how = "auto"
            else:
                how = "fallback"
            facts = VehicleFacts(
                vin=info["vin"],
                calibration=info["calibration"],
                cvn=info["cvn"],
                module=info["module"],
                protocol=described,
                protocol_id=protocol_id,
                voltage=voltage,
                supported={f"{pid:02X}" for pid in supported},
                adapter=adapter_name,
                info_supported=info_supported,
                detected_how=how,
                attempts=tuple(attempts),
            )
            self.facts = facts
            return facts

    def _search(self, prefer: str, attempts: list[str], on_status: Optional[Callable[[str], None]] = None) -> str:
        order: list[str] = []
        if prefer in PROTOCOL_NAMES:
            order.append(prefer)
        order.append("0")
        for protocol in FALLBACK_ORDER:
            if protocol not in order:
                order.append(protocol)
        for protocol in order:
            attempts.append(protocol)
            self._report_status(on_status, f"Trying {protocol_name(protocol)}...")
            if protocol != "0":
                # Drop a half-open session before forcing the next bus.
                self._ok("ATPC")
            if self._probe_protocol(protocol, PROTOCOL_TIMEOUTS.get(protocol, 8.0)):
                return protocol
        return ""

    def _probe_protocol(self, protocol: str, timeout: float) -> bool:
        self._ok(f"ATSP{protocol}")
        try:
            lines = self.command("0100", timeout=timeout)
        except ScanError:
            self._recover_prompt()
            return False
        if _failed(lines) or _no_data(lines):
            return False
        is_can: Optional[bool] = None if protocol == "0" else protocol in CAN
        return _has_pid00(interpret(lines, is_can))

    def _read_protocol(self, locked: str) -> tuple[str, str]:
        number = parse_protocol_number(" ".join(self._optional("ATDPN", 2)))
        described = " ".join(self._optional("ATDP", 2)).strip()
        if described in ("", "?", "OK"):
            described = ""
        if not number:
            number = protocol_from_description(described)
        if not number and locked not in ("", "0"):
            number = locked
        if not described:
            described = PROTOCOL_NAMES.get(number, number or "Unknown")
        return number, described

    def _apply_protocol_quirks(self, protocol_id: str) -> None:
        if protocol_id in KLINE:
            self._ok("ATAL")
        elif protocol_id in J1850:
            self._ok("ATNL")
            self._ok("ATAT2")
        elif protocol_id in CAN:
            self._ok("ATCAF1")
            self._ok("ATCFC1")

    def _probe(self) -> bool:
        bauds = []
        current = self.ser.baudrate if self.ser is not None else BAUD
        for baud in (current, BAUD, 38400, 9600, 57600):
            if baud not in bauds:
                bauds.append(baud)
        for baud in bauds:
            try:
                self.ser.baudrate = baud
                lines = self.command("ATZ", timeout=3.5)
            except (ScanError, serial.SerialException, OSError, ValueError):
                continue
            blob = " ".join(lines).upper()
            if "ELM" in blob or "STN" in blob or "OBD" in blob:
                return True
        return False

    def _voltage_unlocked(self) -> Optional[float]:
        for line in self._optional("ATRV", 2):
            cleaned = line.upper().replace("V", " ").strip()
            try:
                return float(cleaned.split()[0])
            except (ValueError, IndexError):
                continue
        return None

    def voltage(self) -> Optional[float]:
        now = time.time()
        if now - self._voltage_at < 2 and self._last_voltage:
            return self._last_voltage
        with self.lock:
            value = self._voltage_unlocked()
        if value is not None:
            self._last_voltage = value
            self._voltage_at = now
        return value

    def _discover_unlocked(self) -> set[int]:
        """Walk Mode 01 bitmaps 00, 20, 40, 60, 80, A0, and C0.

        Bit 0 of a range is the next range (base + 0x20). A vehicle that does
        not answer, answers NO DATA, or does not set that bit ends the walk.
        The bitmap PIDs themselves are not sensor channels.
        """
        found: set[int] = set()
        base = 0x00
        timeout = 3.0 if self.is_can else 5.0
        while base <= 0xC0:
            lines = self._optional(f"01{base:02X}", timeout)
            if _failed(lines) or _no_data(lines):
                break
            messages = _prefer(payloads(lines, self.is_can), 0x41)
            chunk: set[int] = set()
            for _ecu, data in messages:
                chunk |= supported_from_bitmap(base, data)
            if not chunk and base == 0:
                break
            found |= chunk
            if (base + 0x20) not in chunk:
                break
            base += 0x20
        return {pid for pid in found if pid % 0x20 != 0}

    def _info_best_effort(self) -> tuple[dict[str, str], bool]:
        """Mode 09 is optional. A 2001 GM PCM answers NO DATA, and that is normal."""
        info = {"vin": "", "calibration": "", "cvn": "", "module": ""}
        lines = self._optional("0900", 3.0 if self.is_can else 5.0)
        if not lines or _failed(lines) or _no_data(lines):
            return info, False
        messages = _prefer(payloads(lines, self.is_can), 0x49)
        supported: set[int] = set()
        negative = False
        for _ecu, data in messages:
            if len(data) >= 3 and data[0] == 0x7F:
                negative = True
                continue
            supported |= supported_from_bitmap(0x00, data, 0x49)
        if negative and not supported:
            return info, False
        wanted = ((0x02, "vin"), (0x04, "calibration"), (0x06, "cvn"), (0x0A, "module"))
        if supported:
            wanted = tuple((pid, key) for pid, key in wanted if pid in supported)
        elif not _has_positive(messages):
            return info, False
        else:
            # The module answered, but not with a support bitmap. Ask for VIN only.
            wanted = ((0x02, "vin"),)
        for pid, key in wanted:
            info[key] = self._info_one(pid)
        return info, bool(supported) or any(info.values())

    def _info_one(self, pid: int) -> str:
        lines = self._optional(f"09{pid:02X}", 4.0 if self.is_can else 6.0)
        if not lines or _failed(lines) or _no_data(lines):
            return ""
        messages = _prefer(payloads(lines, self.is_can), 0x49)
        text = join_info(messages, pid)
        if pid == 0x02:
            from obd.vin import clean_vin

            return clean_vin(text) or text
        return text

    def read_codes(self) -> dict:
        with self.lock:
            slow = 6.0 if self.is_can else 8.0
            mil_lines = self._optional("0101", slow)
            groups = {
                "stored": self._optional("03", slow),
                "pending": self._optional("07", slow),
                # Mode 0A (permanent DTCs) arrived with CAN-era rules. Asking a
                # 2001 J1850 PCM for it only burns a timeout, and on some
                # adapters the bus does not recover.
                "permanent": self._optional("0A", 4.0) if self.is_can else [],
            }
        mil = {"on": False, "count": 0}
        for _ecu, data in _prefer(payloads(mil_lines, self.is_can), 0x41):
            parsed = decode_mil(data)
            if parsed:
                mil = {"on": parsed["mil"], "count": parsed["count"]}
                break
        result = {"mil": mil, "stored": [], "pending": [], "permanent": []}
        for name, lines in groups.items():
            hits = []
            seen = set()
            for ecu, data in payloads(lines, self.is_can):
                for code in decode_codes(data, self.is_can):
                    key = (ecu, code)
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append(CodeHit(ecu, code, category(code), explain(code)))
            result[name] = hits
        return result

    def read_readiness(self) -> list[MonitorRow]:
        with self.lock:
            slow = 4.0 if self.is_can else 6.0
            since = self._optional("0101", slow)
            # PID 0x41 (this drive cycle) is not on early OBD-II modules.
            if "41" in self.facts.supported:
                cycle = self._optional("0141", slow)
            else:
                cycle = []
        rows: list[MonitorRow] = []
        for _ecu, data in _prefer(payloads(since, self.is_can), 0x41):
            if len(data) >= 6 and data[1] == 0x01:
                rows.extend(readiness_rows(data, "since codes cleared"))
                break
        for _ecu, data in _prefer(payloads(cycle, self.is_can), 0x41):
            if len(data) >= 6 and data[1] == 0x41:
                rows.extend(readiness_rows(data, "this drive cycle"))
                break
        return rows

    def read_freeze(self, system: str) -> tuple[Optional[str], list[Reading]]:
        """Read the freeze frame. Returns at once when 020200 has no DTC.

        A module with nothing stored answers that request with NO DATA, an
        empty buffer, or DTC 0000. Walking the other Mode 02 PIDs then waits
        out a timeout for each one (about a minute on a 2001 VPW bus).
        """
        wanted = ["04", "05", "06", "07", "0B", "0C", "0D", "0E", "0F", "11", "2F", "33"]
        readings: list[Reading] = []
        timeout = 4.0 if self.is_can else 5.0
        with self.lock:
            code = self._freeze_dtc(self._optional("020200", timeout))
            if not code:
                return None, []
            supported = self.facts.supported or set()
            for pid in wanted:
                if pid not in supported:
                    continue
                lines = self._optional(f"02{pid}00", timeout)
                for _ecu, data in _prefer(payloads(lines, self.is_can), 0x42):
                    if len(data) >= 4 and data[0] == 0x42 and data[1] == int(pid, 16):
                        # 42 pid frame [data...]
                        raw = data[3:]
                        made = reading_from(pid, raw, system)
                        if made:
                            readings.append(made)
                    break
        return code, readings

    def _freeze_dtc(self, lines: list[str]) -> Optional[str]:
        """DTC stored with the freeze frame, or None when there is no snapshot."""
        if not lines or _failed(lines) or _no_data(lines):
            return None
        compact = "".join(" ".join(lines).upper().split())
        if compact in ("", "0000", "000000"):
            return None
        found = None
        for _ecu, data in _prefer(payloads(lines, self.is_can), 0x42):
            found = decode_freeze_dtc(data) or found
        return found

    def read_monitors(self) -> list[TestRow]:
        rows: list[TestRow] = []
        with self.lock:
            mids = self._mode06_ids_unlocked()
            for mid in mids:
                lines = self._optional(f"06{mid:02X}", 6)
                for _ecu, data in _prefer(payloads(lines, self.is_can), 0x46):
                    for mid_id, tid, usid, value, minimum, maximum in parse_mode06(data):
                        value_text, min_text, max_text, result = judge_test(usid, value, minimum, maximum)
                        label = MID_NAMES.get(mid_id, f"Monitor {mid_id:02X}")
                        rows.append(TestRow(label, f"{tid:02X}", value_text, min_text, max_text, result))
                    break
        return rows

    def _mode06_ids_unlocked(self) -> list[int]:
        found: set[int] = set()
        base = 0x00
        while base <= 0xE0:
            lines = self._optional(f"06{base:02X}", 5)
            chunk: set[int] = set()
            for _ecu, data in _prefer(payloads(lines, self.is_can), 0x46):
                chunk |= mode06_supported(data)
            if not chunk and base == 0:
                break
            found |= {item for item in chunk if item % 0x20 != 0 and item < 0x80}
            if (base + 0x20) not in chunk or base + 0x20 >= 0x80:
                break
            base += 0x20
        return sorted(found)

    def _pid_payload(self, chunk: list[str], timeout: float) -> dict[str, bytes]:
        lines = self._optional("01" + "".join(chunk), timeout)
        if len(chunk) == 1 and _pid_rejected(lines):
            # 0x11 / 0x12 means this PID is not implemented. A busy or
            # "response pending" reply (0x21 / 0x78) must not drop it.
            self.facts.supported.discard(chunk[0])
            return {}
        packed: dict[str, bytes] = {}
        for _ecu, data in _prefer(payloads(lines, self.is_can), 0x41):
            packed.update(parse_pid_stream(data))
        return packed

    def poll(self, pids: list[str], system: str, on_partial: Optional[Callable[[list[Reading]], None]] = None) -> list[Reading]:
        """Read the requested channels.

        Several gauges can share one Mode 01 PID (oxygen volts and trim, for
        example); each bus PID is requested once per pass. CAN may batch short
        PIDs. J1850, ISO 9141, and KWP are asked one PID at a time. On those
        slower buses a long list polls fast channels first and refreshes rpm,
        speed, load, and throttle while the slow channels are still being read.

        ``on_partial`` is invoked with each chunk as it arrives so the gauges
        can move before the sweep finishes. It must not call back into the link.
        The return value is one reading per channel, in the requested order.
        """
        wanted = [pid for pid in pids if is_available(pid, self.facts.supported)]
        by_bus: dict[str, list[str]] = {}
        buses: list[str] = []
        for pid in wanted:
            if pid == "RV":
                continue
            bus = bus_of(pid)
            if bus not in PID_BYTES:
                continue
            by_bus.setdefault(bus, []).append(pid)
            if bus not in buses:
                buses.append(bus)
        timeout = 2.5 if self.is_can else 3.0
        latest: dict[str, Reading] = {}
        with self.lock:
            # One PID per request on J1850, ISO 9141, and KWP. A multi-PID request
            # is a CAN habit; pre-CAN modules either ignore it or answer the first
            # PID only, which used to look like success and drop the rest.
            groups = _bus_groups(schedule_buses(buses, self.is_can), self.is_can and self.batch_ok)
            for chunk in groups:
                if self.stop.is_set() or not chunk:
                    break
                packed = self._pid_payload(chunk, timeout)
                missing = [pid for pid in chunk if pid not in packed]
                if len(chunk) > 1 and missing:
                    self.batch_ok = False
                    for pid in missing:
                        packed.update(self._pid_payload([pid], timeout))
                fresh: list[Reading] = []
                for bus in chunk:
                    payload = packed.get(bus)
                    if payload is None:
                        continue
                    for pid in by_bus.get(bus, ()):
                        made = reading_from(pid, payload, system)
                        if made:
                            latest[pid] = made
                            fresh.append(made)
                if fresh and on_partial:
                    on_partial(fresh)
            if "RV" in wanted:
                value = self._voltage_unlocked()
                if value is not None:
                    self._last_voltage = value
                    self._voltage_at = time.time()
                    latest["RV"] = Reading("RV", "Battery", f"{value:.1f} V", value, 8, 16)
        return [latest[pid] for pid in wanted if pid in latest]

    def clear_codes(self) -> None:
        with self.lock:
            lines = self.command("04", timeout=8)
        blob = " ".join(lines).upper()
        if "UNABLE" in blob or "ERROR" in blob or "NO DATA" in blob:
            raise ScanError("The computer did not accept the clear request. Leave the key on and try again.")

    def live(self, pids, system, on_batch: Callable[[list[Reading]], None], on_error: Callable[[str], None], on_status: Optional[Callable[[str], None]] = None, period: Optional[Callable[[], float]] = None, on_sample: Optional[Callable[[list[Reading]], None]] = None) -> None:
        from obd.tiers import TierScheduler, carry_forward

        self.stop.clear()
        misses = 0
        scheduler = TierScheduler()
        held: dict[str, Reading] = {}
        while not self.stop.is_set():
            started = time.monotonic()
            current_pids = list(pids() if callable(pids) else pids)
            current_system = system() if callable(system) else system
            items = [(pid, "RV" if pid == "RV" else bus_of(pid)) for pid in current_pids if pid == "RV" or pid in PIDS]
            due, slow_pids, include_slow = scheduler.due(items, time.monotonic())
            custom_keys = [spec.key for spec in self.custom_specs]
            if self.tft_candidate is not None:
                custom_keys.append("TFT")
            try:
                # Stream chunks to the gauges when a separate sample callback
                # will record the finished sweep. One callback still receives
                # the whole sweep, which is what a slow pre-CAN cycle needs.
                # Slow PIDs are requested about every 8 seconds; their last
                # value is carried into the sample so the CSV does not blink empty.
                if due:
                    batch = self.poll(
                        due,
                        current_system,
                        on_partial=on_batch if on_sample else None,
                    )
                else:
                    batch = []
                if include_slow and self.custom_specs:
                    batch = list(batch) + self.poll_custom(self.custom_specs, current_system)
                if self.tft_candidate is not None:
                    tft = self.poll_tft(current_system)
                    if tft is not None:
                        batch = list(batch) + [tft]
            except ScanError:
                misses += 1
                self._after_miss(misses)
                if on_status and misses >= 2 and not self.stop.is_set():
                    on_status("The car stopped answering. Leave the key ON. The engine can stay off. Still trying.")
                self._pause(0.4)
                continue
            except (serial.SerialException, OSError):
                # A USB blip or a key-off that drops the COM port should not end
                # the CSV. Re-open the port and select the protocol that worked.
                misses += 1
                if on_status and not self.stop.is_set():
                    on_status("The adapter dropped off. Reconnecting. This recording stays open.")
                self._pause(0.6)
                if self._reopen():
                    misses = 0
                    if on_status and not self.stop.is_set():
                        on_status("")
                continue
            if self.stop.is_set():
                break
            merged = carry_forward(list(batch), held, list(slow_pids) + custom_keys)
            engine = [reading for reading in batch if reading.pid != "RV"]
            if engine or (not due and merged):
                if misses and on_status:
                    on_status("")
                if engine:
                    misses = 0
                if on_sample:
                    on_sample(merged)
                else:
                    on_batch(merged)
            else:
                misses += 1
                self._after_miss(misses)
                if misses >= 2:
                    if on_status:
                        on_status("The car is not answering. Turn the key to ON. Live data works with the engine off.")
                    on_batch(batch)
            wait = sample_period(period() if period else 1.0)
            self._pause(max(0.0, wait - (time.monotonic() - started)))

    def _after_miss(self, misses: int) -> None:
        if misses >= 6 and misses % 3 == 0:
            self._reopen()
        elif misses % 3 == 0 and self.protocol_id:
            self._wake_bus()
        else:
            self._recover_locked()

    def _restore_header(self) -> None:
        """Put back the functional header after a custom Mode 22 request."""
        if not self.is_can:
            return
        if self.protocol_id in ("7", "9"):
            self._ok("ATSH18DB33F1")
        else:
            self._ok("ATSH7DF")

    def poll_custom(self, specs, system: str) -> list[Reading]:
        """Read Mode 22 pack PIDs. A negative reply skips that PID only."""
        from obd.packs import reading_from_pack, response_payload

        readings: list[Reading] = []
        with self.lock:
            for spec in specs:
                if self.stop.is_set():
                    break
                changed = False
                try:
                    if getattr(spec, "header", "") and self.is_can:
                        self._ok(f"ATSH{spec.header}")
                        changed = True
                    lines = self._optional(f"{spec.mode}{spec.pid}", 2.0 if self.is_can else 3.5)
                    payload = response_payload(lines, self.is_can, spec.mode, spec.pid)
                    if not payload:
                        continue
                    made = reading_from_pack(spec, payload, system)
                    if made:
                        readings.append(made)
                except (ScanError, serial.SerialException, OSError, ValueError):
                    continue
                finally:
                    if changed:
                        self._restore_header()
        return readings

    def probe_custom(self, specs, system: str = "metric") -> list:
        """Return the pack PIDs that answered with a positive response."""
        found = self.poll_custom(specs, system)
        return [reading.pid for reading in found]

    def probe_tft(self, protocol_id: str = "", vin: str = "") -> Optional[object]:
        """Find a manufacturer TFT request this vehicle answers.

        Mode 01 has no transmission-fluid PID, so this walks a short list and
        keeps the first reply that scales between -40 F and 300 F. The default
        header is restored after every request so Mode 01 polling still works.
        """
        from obd.tft import candidates_for, decode_reply

        self.tft_candidate = None
        self.tft_note = ""
        wanted = candidates_for(protocol_id or self.protocol_id, vin or self.facts.vin)
        if not wanted:
            return None
        tried: list[str] = []
        with self.lock:
            if self.is_can:
                # Tester-present. Some Chrysler PCMs leave TFT at zero until this.
                self._optional("3E00", 1.2)
            for candidate in wanted:
                if self.stop.is_set():
                    break
                label = f"{candidate.mode}{candidate.pid}"
                if candidate.header:
                    label = f"{label}@{candidate.header}"
                tried.append(label)
                changed = False
                try:
                    if candidate.header and self.is_can:
                        self._ok(f"ATSH{candidate.header}")
                        changed = True
                    lines = self._optional(
                        f"{candidate.mode}{candidate.pid}",
                        1.5 if self.is_can else 3.0,
                    )
                    temp_f = decode_reply(lines, self.is_can, candidate)
                    if temp_f is None:
                        continue
                    self.tft_candidate = candidate
                    self.tft_note = f"Transmission fluid temp from {label}."
                    return candidate
                except (ScanError, serial.SerialException, OSError, ValueError):
                    continue
                finally:
                    if changed:
                        self._restore_header()
            if self.is_can:
                self._restore_header()
        tried_text = ", ".join(tried) if tried else "none"
        self.tft_note = (
            "Transmission fluid temperature did not answer. "
            f"Tried {tried_text}. Mode 01 has no TFT PID."
        )
        return None

    def poll_tft(self, system: str):
        """Read the TFT request found by ``probe_tft``. Header is restored afterward."""
        from obd.tft import decode_reply, reading_from_tft

        candidate = self.tft_candidate
        if candidate is None:
            return None
        with self.lock:
            changed = False
            try:
                if candidate.header and self.is_can:
                    self._ok(f"ATSH{candidate.header}")
                    changed = True
                lines = self._optional(
                    f"{candidate.mode}{candidate.pid}",
                    1.5 if self.is_can else 3.0,
                )
                temp_f = decode_reply(lines, self.is_can, candidate)
                if temp_f is None:
                    return None
                return reading_from_tft(temp_f, system)
            except (ScanError, serial.SerialException, OSError, ValueError):
                return None
            finally:
                if changed:
                    self._restore_header()

    def measure_speed(self, pids: list[str], system: str = "metric", dwell: float = 3.0) -> dict:
        """Time single requests for about ``dwell`` seconds, then one fast-tier sweep.

        The sweep is the full fast channel list, which on a J1850 bus is the
        number that decides the logging rate. The dashboard uses a 3 second dwell.
        """
        from obd.speed import median, recommend
        from obd.tiers import classify

        fast: list[str] = []
        seen: set[str] = set()
        for pid in pids:
            if pid == "RV" or pid not in PIDS:
                continue
            bus = bus_of(pid)
            if classify(pid, bus) != "fast" or bus not in PID_BYTES or bus in seen:
                continue
            seen.add(bus)
            fast.append(bus)
        if not fast:
            fast = [pid for pid in pids if pid in PID_BYTES][:4]
        probe = fast[0] if fast else "0C"
        samples: list[float] = []
        window = time.monotonic()
        with self.lock:
            while True:
                elapsed = time.monotonic() - window
                if len(samples) >= 3 and elapsed >= dwell:
                    break
                if elapsed >= dwell + 1.5 or len(samples) >= 8:
                    break
                started_one = time.monotonic()
                self._pid_payload([probe], 2.5 if self.is_can else 4.0)
                samples.append((time.monotonic() - started_one) * 1000.0)
        started_sweep = time.monotonic()
        self.poll(fast, system)
        sweep = time.monotonic() - started_sweep
        return recommend(
            sweep,
            latency_ms=median(samples),
            fast_count=len(fast),
            request_count=len(samples),
        ).as_dict()

    def _reopen(self) -> bool:
        """Re-open the COM port and select the protocol that last answered."""
        port = self.port_name
        if not port or self.stop.is_set():
            return False
        try:
            if self.ser is not None:
                try:
                    self.ser.close()
                except (serial.SerialException, OSError):
                    pass
                self.ser = None
            self.open(port)
        except ScanError:
            return False
        with self.lock:
            if not self._probe():
                return False
            for setup in ("ATE0", "ATL0", "ATS1", "ATH1", "ATCAF1", "ATAT2", "ATNL"):
                self._ok(setup)
            if self.protocol_id:
                self._apply_protocol_quirks(self.protocol_id)
                self._ok(f"ATSP{self.protocol_id}")
            lines = self._optional("0100", 4.0 if self.is_can else 8.0)
            return _has_pid00(interpret(lines, self.is_can))

    def _wake_bus(self) -> bool:
        """Re-select the protocol that already worked and ask for PID 00 again."""
        with self.lock:
            self._recover_prompt()
            if self.protocol_id:
                self._ok(f"ATSP{self.protocol_id}")
            lines = self._optional("0100", 4.0 if self.is_can else 6.0)
            return _has_pid00(interpret(lines, self.is_can))

    def _recover_locked(self) -> None:
        with self.lock:
            self._recover_prompt()

    def _pause(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while not self.stop.is_set() and time.monotonic() < deadline:
            time.sleep(min(0.05, deadline - time.monotonic()))

    def _report_status(self, on_status: Optional[Callable[[str], None]], message: str) -> None:
        if on_status is None:
            return
        try:
            on_status(message)
        except Exception:
            return

    def _ok(self, cmd: str) -> None:
        """Send a setup command. A '?' from an older chip is not fatal."""
        self._optional(cmd, 2.0)

    def _optional(self, cmd: str, timeout: float) -> list[str]:
        """A missed reply is an empty result, not a dropped connection."""
        try:
            return self.command(cmd, timeout=timeout)
        except ScanError:
            self._recover_prompt()
            return []

    def _recover_prompt(self) -> None:
        """Caller holds ``self.lock``. Get the adapter back to a prompt."""
        if self.ser is None:
            return
        try:
            self.ser.write(b"\r")
            deadline = time.time() + 1.2
            buffer = bytearray()
            while time.time() < deadline:
                chunk = self.ser.read(self.ser.in_waiting or 1)
                if chunk:
                    buffer += chunk
                    if b">" in buffer:
                        break
                else:
                    time.sleep(0.02)
            self.ser.reset_input_buffer()
        except (serial.SerialException, OSError):
            pass


def sample_period(hz) -> float:
    """Seconds between samples. 1 Hz is the default. The bus cannot usefully go past 10 Hz.

    ``sweep`` waits only as long as the bus sweep itself takes.
    """
    from obd.speed import rate_code

    coded = rate_code(hz)
    if str(coded).strip().lower() in ("sweep", "every", "every sweep"):
        return 0.0
    try:
        rate = float(coded)
    except (TypeError, ValueError):
        rate = 1.0
    if rate != rate:  # NaN
        rate = 1.0
    rate = min(10.0, max(0.1, rate))
    return 1.0 / rate


_FAIL_MARKERS = (
    "UNABLE TO CONNECT",
    "BUS ERROR",
    "BUS INIT: ERROR",
    "FB ERROR",
    "CAN ERROR",
    "DATA ERROR",
    "LV RESET",
)


def _failed(lines: list[str]) -> bool:
    blob = " ".join(lines).upper()
    return any(marker in blob for marker in _FAIL_MARKERS)


def _no_data(lines: list[str]) -> bool:
    blob = " ".join(lines).upper()
    if "NO DATA" not in blob:
        return False
    return not _has_positive(interpret(lines))


def _pid_rejected(lines: list[str]) -> bool:
    """True when the module says this mode-01 PID is not supported."""
    for _ecu, data in interpret(lines):
        if len(data) >= 3 and data[0] == 0x7F and data[1] == 0x01 and data[2] in (0x11, 0x12):
            return True
    return False


def _has_pid00(messages: list[tuple[str, bytes]]) -> bool:
    return any(len(data) >= 6 and data[0] == 0x41 and data[1] == 0x00 for _ecu, data in messages)


def _has_positive(messages: list[tuple[str, bytes]]) -> bool:
    return any(data and data[0] in (0x41, 0x42, 0x43, 0x46, 0x47, 0x49, 0x4A) for _ecu, data in messages)


def parse_protocol_number(text: str) -> str:
    """ATDPN is '6' or, in automatic mode, 'A6'. Descriptions are ignored."""
    compact = "".join(ch for ch in text.upper() if ch.isalnum())
    if len(compact) >= 2 and compact[0] == "A" and compact[1] in PROTOCOL_NAMES:
        return compact[1]
    if len(compact) == 1 and compact in PROTOCOL_NAMES:
        return compact
    return ""


def protocol_from_description(text: str) -> str:
    upper = text.upper()
    if "J1850" in upper and "PWM" in upper:
        return "1"
    if "J1850" in upper and "VPW" in upper:
        return "2"
    if "9141" in upper:
        return "3"
    if "14230" in upper or "KWP" in upper:
        return "5" if "FAST" in upper else "4"
    if "15765" in upper or "CAN" in upper:
        if "29" in upper and "250" in upper:
            return "9"
        if "11" in upper and "250" in upper:
            return "8"
        if "29" in upper:
            return "7"
        return "6"
    if "J1939" in upper:
        return "A"
    return ""


def _adapter_text(lines: list[str]) -> str:
    kept = [line.strip() for line in lines if line.strip() not in ("", "?", "OK")]
    return " ".join(kept).strip()


def protocol_name(protocol_id: str) -> str:
    if protocol_id in ("", "0"):
        return "Automatic"
    return PROTOCOL_NAMES.get(protocol_id, protocol_id)


def protocol_label(protocol_id: str) -> str:
    for code, label in PROTOCOL_OPTIONS:
        if code == (protocol_id or ""):
            return label
    return protocol_name(protocol_id)


def _search_error(attempts: list[str]) -> str:
    tried = ", ".join(protocol_name(item) for item in attempts) or "automatic"
    return (
        "No control module answered. Turn the key to ON (the engine can stay off) "
        "and seat the connector firmly.\n\n"
        f"Protocols tried: {tried}.\n\n"
        "A 2001 GM truck such as a Sonoma uses SAE J1850 VPW. "
        "A 2005 Audi A4 2.0T uses CAN 11-bit 500k. "
        "Choose the protocol next to Connect if auto-detect does not find the vehicle."
    )
