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


def _o2(data: bytes) -> tuple[float, Optional[float]]:
    volts = data[0] / 200.0
    trim = None if len(data) < 2 or data[1] == 0xFF else _trim(data[1:2])
    return volts, trim


def _fuel_status(data: bytes) -> str:
    flags = data[0]
    names = [
        (0x01, "open loop, cold"),
        (0x02, "closed loop"),
        (0x04, "open loop, load"),
        (0x08, "open loop, fault"),
        (0x10, "closed loop, fault"),
    ]
    hits = [label for bit, label in names if flags & bit]
    return ", ".join(hits) if hits else f"status 0x{flags:02X}"


# pid, label, nbytes, metric unit, decoder, low, high, places
# decoder returns a float, or a str for text-only PIDs
def _specs() -> dict[str, dict]:
    rows = [
        ("03", "Fuel system", 2, "", lambda d: _fuel_status(d), None, None, 0),
        ("04", "Engine load", 1, "%", _pct, 0, 100, 0),
        ("05", "Coolant", 1, "C", _temp, -20, 130, 0),
        ("06", "Short trim, bank 1", 1, "%", _trim, -30, 30, 1),
        ("07", "Long trim, bank 1", 1, "%", _trim, -30, 30, 1),
        ("08", "Short trim, bank 2", 1, "%", _trim, -30, 30, 1),
        ("09", "Long trim, bank 2", 1, "%", _trim, -30, 30, 1),
        ("0A", "Fuel pressure", 1, "kPa", lambda d: d[0] * 3.0, 0, 700, 0),
        ("22", "Fuel rail pressure", 2, "kPa", lambda d: _u16b(d) * 0.079, 0, 1000, 1),
        ("23", "Fuel rail gauge pressure", 2, "kPa", lambda d: _u16b(d) * 10.0, 0, 20000, 0),
        ("0B", "Manifold pressure", 1, "kPa", lambda d: float(d[0]), 0, 120, 1),
        ("0C", "Engine speed", 2, "rpm", _rpm, 0, 6000, 0),
        ("0D", "Vehicle speed", 1, "km/h", lambda d: float(d[0]), 0, 160, 0),
        ("0E", "Timing advance", 1, "deg", lambda d: d[0] / 2.0 - 64.0, -20, 60, 1),
        ("0F", "Intake air", 1, "C", _temp, -40, 80, 0),
        ("10", "Airflow", 2, "g/s", _maf, 0, 250, 1),
        ("11", "Throttle", 1, "%", _pct, 0, 100, 0),
        ("1F", "Run time", 2, "s", _u16b, 0, 3600, 0),
        ("21", "Distance with light on", 2, "km", _u16b, 0, 1000, 0),
        ("2C", "Commanded EGR", 1, "%", _pct, 0, 100, 0),
        ("2D", "EGR error", 1, "%", _trim, -30, 30, 1),
        ("2E", "EVAP purge", 1, "%", _pct, 0, 100, 0),
        ("2F", "Fuel level", 1, "%", _pct, 0, 100, 0),
        ("30", "Warm-ups since clear", 1, "", lambda d: float(d[0]), 0, 255, 0),
        ("31", "Distance since clear", 2, "km", _u16b, 0, 2000, 0),
        ("33", "Barometric pressure", 1, "kPa", lambda d: float(d[0]), 70, 110, 1),
        ("3C", "Catalyst temp, bank 1", 2, "C", lambda d: _u16b(d) / 10.0 - 40.0, 0, 900, 0),
        ("42", "Module voltage", 2, "V", lambda d: _u16b(d) / 1000.0, 8, 16, 2),
        ("43", "Absolute load", 2, "%", lambda d: _u16b(d) * 100.0 / 255.0, 0, 100, 0),
        ("44", "Commanded equivalence", 2, "", lambda d: _u16b(d) / 32768.0, 0.5, 1.5, 3),
        ("45", "Relative throttle", 1, "%", _pct, 0, 100, 0),
        ("46", "Outside air", 1, "C", _temp, -30, 50, 0),
        ("47", "Absolute throttle", 1, "%", _pct, 0, 100, 0),
        ("49", "Accelerator", 1, "%", _pct, 0, 100, 0),
        ("4C", "Commanded throttle", 1, "%", _pct, 0, 100, 0),
        ("4D", "Time with light on", 2, "min", _u16b, 0, 10000, 0),
        ("4E", "Time since clear", 2, "min", _u16b, 0, 10000, 0),
        ("5C", "Oil temperature", 1, "C", _temp, -20, 150, 0),
        ("5E", "Fuel rate", 2, "L/h", lambda d: _u16b(d) * 0.05, 0, 40, 2),
    ]
    for pid, bank in (("14", "O2 bank 1 sensor 1"), ("15", "O2 bank 1 sensor 2"),
                      ("18", "O2 bank 2 sensor 1"), ("19", "O2 bank 2 sensor 2")):
        rows.append((pid, bank, 2, "V", lambda d, _pid=pid: _o2(d)[0], 0, 1, 3))
    table = {}
    for pid, label, nbytes, unit, decoder, low, high, places in rows:
        table[pid] = {
            "label": label, "nbytes": nbytes, "unit": unit, "decode": decoder,
            "low": low, "high": high, "places": places,
        }
    table["RV"] = {
        "label": "Battery", "nbytes": 0, "unit": "V", "decode": None,
        "low": 8, "high": 16, "places": 1,
    }
    return table


PIDS = _specs()
PID_BYTES = {pid: spec["nbytes"] for pid, spec in PIDS.items() if spec["nbytes"]}


def convert(value: float, unit: str, system: str) -> tuple[float, str]:
    if system == "us":
        if unit == "C":
            return value * 9.0 / 5.0 + 32.0, "F"
        if unit == "km/h":
            return value * 0.621371, "mph"
        if unit == "km":
            return value * 0.621371, "mi"
        if unit == "kPa":
            return value * 0.145038, "psi"
        if unit == "L/h":
            return value / 3.78541, "gal/h"
    return value, unit


def reading_from(pid: str, data: bytes, system: str) -> Optional[Reading]:
    spec = PIDS.get(pid)
    if spec is None or spec["decode"] is None:
        return None
    if len(data) < spec["nbytes"]:
        return None
    decoded = spec["decode"](data[: spec["nbytes"]])
    if isinstance(decoded, str):
        return Reading(pid, spec["label"], decoded, None, 0, 1)
    number, unit = convert(float(decoded), spec["unit"], system)
    low, high = spec["low"], spec["high"]
    if spec["low"] is not None:
        low, _ = convert(spec["low"], spec["unit"], system)
        high, _ = convert(spec["high"], spec["unit"], system)
    places = spec["places"]
    if unit == "s":
        text = _clock(number)
    else:
        text = f"{number:.{places}f} {unit}".strip()
    if pid in ("14", "15", "18", "19") and len(data) > 1 and data[1] != 0xFF:
        trim = _trim(data[1:2])
        text = f"{text}  trim {trim:+.0f}%"
    return Reading(pid, spec["label"], text, number, low if low is not None else 0, high if high is not None else 1)


def _clock(seconds: float) -> str:
    total = int(seconds)
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


# --- framing ----------------------------------------------------------------

_NOISE = ("SEARCHING", "BUS INIT", "UNABLE", "NO DATA", "ERROR", "STOPPED", "?", "ELM", "OK")


def _tokens(line: str) -> list[str]:
    out = []
    for token in line.upper().split():
        if 1 <= len(token) <= 8 and all(ch in "0123456789ABCDEF" for ch in token):
            out.append(token)
    return out


def payloads(lines: list[str], is_can: bool) -> list[tuple[str, bytes]]:
    """Reassemble adapter lines into (ecu, data) OBD payloads."""
    messages: list[tuple[str, bytes]] = []
    if not is_can:
        for line in lines:
            if any(flag in line.upper() for flag in _NOISE):
                continue
            tokens = _tokens(line)
            if len(tokens) >= 4 and len(tokens[0]) == 2 and tokens[3] in ("41", "42", "43", "46", "47", "49", "4A"):
                messages.append((tokens[2], bytes(int(t, 16) for t in tokens[3:])))
            elif tokens and tokens[0] in ("41", "42", "43", "46", "47", "49", "4A"):
                messages.append(("ECU", bytes(int(t, 16) for t in tokens)))
        return messages

    pending: dict[str, dict] = {}
    order: list[str] = []
    for line in lines:
        upper = line.upper()
        if any(flag in upper for flag in _NOISE):
            continue
        tokens = _tokens(line)
        if len(tokens) < 2:
            continue
        ecu = tokens[0]
        try:
            pci = int(tokens[1], 16)
            rest = [int(token, 16) for token in tokens[2:]]
        except ValueError:
            continue
        kind = pci >> 4
        if kind == 0:
            length = pci & 0x0F
            data = bytes(rest[:length])
            if data and data[0] in (0x41, 0x42, 0x43, 0x46, 0x47, 0x49, 0x4A, 0x7F):
                messages.append((ecu, data))
                continue
        if kind == 1 and rest:
            total = ((pci & 0x0F) << 8) | rest[0]
            pending[ecu] = {"need": total, "data": bytearray(rest[1:]), "next": 1}
            if ecu not in order:
                order.append(ecu)
            if len(pending[ecu]["data"]) >= total:
                messages.append((ecu, bytes(pending[ecu]["data"][:total])))
                del pending[ecu]
            continue
        if kind == 2 and ecu in pending:
            state = pending[ecu]
            seq = pci & 0x0F
            if seq == state["next"]:
                state["data"].extend(rest)
                state["next"] = (seq + 1) & 0x0F
                if len(state["data"]) >= state["need"]:
                    messages.append((ecu, bytes(state["data"][: state["need"]])))
                    del pending[ecu]
            continue
        # CAN auto-format already removed the PCI byte.
        if tokens[0] in ("41", "42", "43", "46", "47", "49", "4A") or (
            len(tokens) > 1 and tokens[1] in ("41", "42", "43", "46", "47", "49", "4A")
        ):
            if tokens[0] in ("41", "42", "43", "46", "47", "49", "4A"):
                messages.append(("ECU", bytes(int(t, 16) for t in tokens)))
            else:
                messages.append((tokens[0], bytes(int(t, 16) for t in tokens[1:])))
    return messages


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


def supported_from_bitmap(base: int, data: bytes) -> set[int]:
    if len(data) < 6 or data[0] != 0x41 or data[1] != base:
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
        self._last_voltage = 0.0
        self._voltage_at = 0.0
        self.batch_ok = True

    def open(self, port: str) -> None:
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

    def initialize(self) -> VehicleFacts:
        with self.lock:
            if not self._probe():
                raise ScanError(
                    "The cable did not answer. Try the other USB port, install its driver, "
                    "and close any other OBD program. Speeds 115200, 38400, and 9600 were tried."
                )
            for setup in ("ATE0", "ATL0", "ATS1", "ATH1", "ATCAF1", "ATAT1", "ATAL", "ATSP0"):
                self.command(setup)
            name = " ".join(self.command("STDI")) or "OBD adapter"
            chip = " ".join(self.command("STI"))
            voltage = self._voltage_unlocked()
            if voltage is not None and voltage < 6:
                raise ScanError(
                    "The cable is awake on USB, but the vehicle is not powering it "
                    f"({voltage:.1f} V). Plug into the diagnostic port and turn the key to ON."
                )
            presence = self.command("0100", timeout=25)
            if _failed(presence) or not payloads(presence, True):
                # Protocol is unknown until the search finishes; try both framings.
                if not payloads(presence, False):
                    raise ScanError(
                        "No control module answered. Turn the key to ON, seat the connector, and try again."
                    )
            ident = "".join(self.command("ATDPN")).upper().replace(" ", "")
            protocol_id = ident[-1:] if ident else "?"
            self.is_can = protocol_id in CAN
            described = " ".join(self.command("ATDP")) or PROTOCOL_NAMES.get(protocol_id, protocol_id)
            supported = self._discover_unlocked()
            facts = VehicleFacts(
                protocol=described,
                protocol_id=protocol_id,
                voltage=voltage,
                supported={f"{pid:02X}" for pid in supported},
                adapter=f"{name}  ({chip})".strip(),
            )
            facts.vin = self._info_unlocked(0x02)
            facts.calibration = self._info_unlocked(0x04)
            facts.cvn = self._info_unlocked(0x06)
            facts.module = self._info_unlocked(0x0A)
            self.facts = facts
            return facts

    def _probe(self) -> bool:
        bauds = []
        current = self.ser.baudrate if self.ser is not None else BAUD
        for baud in (current, BAUD, 38400, 9600, 57600):
            if baud not in bauds:
                bauds.append(baud)
        for baud in bauds:
            try:
                self.ser.baudrate = baud
                lines = self.command("ATZ", timeout=2.2)
            except (ScanError, serial.SerialException, OSError, ValueError):
                continue
            blob = " ".join(lines).upper()
            if "ELM" in blob or "STN" in blob or "OBD" in blob:
                return True
        return False

    def _voltage_unlocked(self) -> Optional[float]:
        for line in self.command("ATRV", timeout=2):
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
        found: set[int] = set()
        base = 0x00
        while base <= 0xC0:
            lines = self.command(f"01{base:02X}", timeout=4)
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

    def _info_unlocked(self, pid: int) -> str:
        lines = self.command(f"09{pid:02X}", timeout=6)
        messages = _prefer(payloads(lines, self.is_can), 0x49)
        for _ecu, data in messages:
            text = ascii_field(data, pid)
            if text:
                return text
        return ""

    def read_codes(self) -> dict:
        with self.lock:
            mil_lines = self.command("0101", timeout=6)
            groups = {
                "stored": self.command("03", timeout=8),
                "pending": self.command("07", timeout=6),
                "permanent": self.command("0A", timeout=6),
            }
        mil = {"on": False, "count": 0}
        for _ecu, data in _prefer(payloads(mil_lines, self.is_can), 0x41):
            parsed = decode_mil(data)
            if parsed:
                mil = {"on": parsed["mil"], "count": parsed["count"]}
                break
        result = {"mil": mil, "stored": [], "pending": [], "permanent": []}
        service = {"stored": 0x43, "pending": 0x47, "permanent": 0x4A}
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
            since = self.command("0101", timeout=6)
            cycle = self.command("0141", timeout=6)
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
        wanted = ["02", "04", "05", "06", "07", "0B", "0C", "0D", "0E", "0F", "11", "2F", "33"]
        code = None
        readings: list[Reading] = []
        with self.lock:
            for pid in wanted:
                if pid != "02" and pid not in self.facts.supported:
                    continue
                lines = self.command(f"02{pid}00", timeout=4)
                for _ecu, data in _prefer(payloads(lines, self.is_can), 0x42):
                    if pid == "02":
                        code = decode_freeze_dtc(data) or code
                        continue
                    if len(data) >= 4 and data[0] == 0x42 and data[1] == int(pid, 16):
                        # 42 pid frame [data...]
                        raw = data[3:]
                        made = reading_from(pid, raw, system)
                        if made:
                            readings.append(made)
                    break
        return code, readings

    def read_monitors(self) -> list[TestRow]:
        rows: list[TestRow] = []
        with self.lock:
            mids = self._mode06_ids_unlocked()
            for mid in mids:
                lines = self.command(f"06{mid:02X}", timeout=6)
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
            lines = self.command(f"06{base:02X}", timeout=5)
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
        lines = self.command("01" + "".join(chunk), timeout=timeout)
        packed: dict[str, bytes] = {}
        for _ecu, data in _prefer(payloads(lines, self.is_can), 0x41):
            packed.update(parse_pid_stream(data))
        return packed

    def poll(self, pids: list[str], system: str) -> list[Reading]:
        live = [pid for pid in pids if pid in self.facts.supported and pid in PID_BYTES]
        timeout = 2.0 if self.is_can else 4.0
        readings: list[Reading] = []
        with self.lock:
            groups = [[pid] for pid in live] if not self.batch_ok else [live[i:i + 6] for i in range(0, len(live), 6)]
            for chunk in groups:
                packed = self._pid_payload(chunk, timeout)
                if len(chunk) > 1 and not packed:
                    self.batch_ok = False
                    packed = {}
                    for pid in chunk:
                        packed.update(self._pid_payload([pid], timeout))
                for pid in chunk:
                    if pid in packed:
                        made = reading_from(pid, packed[pid], system)
                        if made:
                            readings.append(made)
            if "RV" in pids:
                value = self._voltage_unlocked()
                if value is not None:
                    self._last_voltage = value
                    self._voltage_at = time.time()
                    readings.append(Reading("RV", "Battery", f"{value:.1f} V", value, 8, 16))
        return readings

    def clear_codes(self) -> None:
        with self.lock:
            lines = self.command("04", timeout=8)
        blob = " ".join(lines).upper()
        if "UNABLE" in blob or "ERROR" in blob or "NO DATA" in blob:
            raise ScanError("The computer did not accept the clear request. Leave the key on and try again.")

    def live(self, pids, system, on_batch: Callable[[list[Reading]], None], on_error: Callable[[str], None], on_status: Optional[Callable[[str], None]] = None, period: Optional[Callable[[], float]] = None) -> None:
        self.stop.clear()
        while not self.stop.is_set():
            started = time.monotonic()
            current_pids = pids() if callable(pids) else pids
            current_system = system() if callable(system) else system
            try:
                batch = self.poll(current_pids, current_system)
            except ScanError:
                self._nudge()
                if on_status and not self.stop.is_set():
                    on_status("The car stopped answering. Leave the key ON. The engine can stay off. Still trying.")
                self._pause(0.4)
                continue
            except (serial.SerialException, OSError) as exc:
                on_error(str(exc))
                break
            if self.stop.is_set():
                break
            on_batch(batch)
            if on_status and not any(reading.pid != "RV" for reading in batch):
                on_status("The car is not answering. Turn the key to ON. Live data works with the engine off.")
            wait = sample_period(period() if period else 1.0)
            self._pause(wait - (time.monotonic() - started))

    def _pause(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while not self.stop.is_set() and time.monotonic() < deadline:
            time.sleep(min(0.05, deadline - time.monotonic()))

    def _nudge(self) -> None:
        try:
            with self.lock:
                if self.ser is not None:
                    self.ser.reset_input_buffer()
                    self.ser.write(b"\r")
        except (serial.SerialException, OSError):
            pass


def sample_period(hz) -> float:
    """Seconds between samples. 1 Hz is the default. The bus cannot usefully go past 10 Hz."""
    try:
        rate = float(hz)
    except (TypeError, ValueError):
        rate = 1.0
    if rate != rate:  # NaN
        rate = 1.0
    rate = min(10.0, max(0.1, rate))
    return 1.0 / rate


def _failed(lines: list[str]) -> bool:
    blob = " ".join(lines).upper()
    return "UNABLE TO CONNECT" in blob or "BUS ERROR" in blob or "CAN ERROR" in blob
