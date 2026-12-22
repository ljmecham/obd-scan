"""Transmission fluid temperature for vehicles with no Mode 01 TFT PID.

Standard OBD-II Mode 01 does not define transmission fluid temperature.
PID 0x5C is engine oil temperature. This module asks a short list of
manufacturer requests, keeps the first reply that scales to a sane
temperature, and leaves Mode 01 polling alone.

On a 2012 Jeep Liberty (KK) 3.7L the 42RLE is controlled by the NGC PCM.
The usual CAN request is Mode 22 DID B010 on header 7E0. The two data
bytes are degrees F times 64. Other Chrysler and Jeep calibrations answer
a different request, so those are tried only when the first one misses.
A 2001 GM 4L60E uses Mode 22 PID 1940 on J1850 VPW.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from obd.link import Reading, convert
from obd.packs import PackPid, eval_formula, response_payload

TFT_PID = "TFT"
TFT_LABEL = "Transmission fluid temp"

# Display range covers a cold soak through a hot 42RLE sump.
_LOW_C = -40.0
_HIGH_C = 150.0
_MIN_F = -40.0
_MAX_F = 300.0


@dataclass(frozen=True)
class TftCandidate:
    """One manufacturer request that may return transmission fluid temperature."""

    family: str
    mode: str
    pid: str
    header: str
    formula: str
    unit: str
    nbytes: int
    note: str = ""

    def spec(self) -> PackPid:
        return PackPid(
            pack="tft",
            id=f"{self.header or 'bus'}-{self.mode}{self.pid}",
            mode=self.mode,
            pid=self.pid,
            label=TFT_LABEL,
            formula=self.formula,
            unit=self.unit,
            nbytes=self.nbytes,
            low=_LOW_C if self.unit == "C" else _MIN_F,
            high=_HIGH_C if self.unit == "C" else _MAX_F,
            places=0,
            header=self.header,
        )


# 42RLE / Jeep CAN first. Later rows are fallbacks for a nearby calibration.
CHRYSLER_CANDIDATES = (
    TftCandidate("chrysler", "22", "B010", "7E0", "AB/64", "F", 2, "Jeep CAN PCM, 42RLE"),
    TftCandidate("chrysler", "22", "B010", "7E1", "AB/64", "F", 2, "Jeep CAN TCM"),
    TftCandidate("chrysler", "22", "08DF", "7E1", "A-40", "C", 1, "Jeep TCM DID 08DF"),
    TftCandidate("chrysler", "22", "5043", "7E1", "A-40", "C", 1, "Jeep TCM DID 5043"),
    TftCandidate("chrysler", "21", "18", "7E1", "AB/64-40", "F", 2, "Jeep Mode 21 PID 18"),
    TftCandidate("chrysler", "21", "18", "7E0", "AB/64", "F", 2, "Jeep Mode 21 PID 18 on PCM"),
    TftCandidate("chrysler", "21", "30", "7E1", "A-40", "C", 1, "Chrysler Mode 21 PID 30"),
    TftCandidate("chrysler", "21", "30", "7E0", "A-40", "C", 1, "Chrysler Mode 21 PID 30 on PCM"),
)

GM_CANDIDATES = (
    TftCandidate("gm", "22", "1940", "", "A-40", "C", 1, "GM Mode 22 PID 1940"),
)


def candidates_for(protocol_id: str, vin: str = "") -> tuple[TftCandidate, ...]:
    """Requests to try on this bus. Liberty CAN is Chrysler; Sonoma VPW is GM."""
    vin_key = "".join(ch for ch in (vin or "").upper() if ch.isalnum())
    protocol = (protocol_id or "").upper()
    if protocol in {"6", "7", "8", "9"} or vin_key.startswith(("1C4", "1C3", "1J4", "1J8")):
        return CHRYSLER_CANDIDATES
    if protocol == "2" or vin_key.startswith(("1G", "2G", "3G")):
        return GM_CANDIDATES
    return ()


def payload_temp_f(candidate: TftCandidate, data: bytes) -> Optional[float]:
    """Scale one payload to Fahrenheit, or None when the bytes are not a temperature."""
    if not data or len(data) < candidate.nbytes:
        return None
    value = eval_formula(candidate.formula, data[: candidate.nbytes])
    if value is None:
        return None
    if candidate.unit == "C":
        temp_f = value * 9.0 / 5.0 + 32.0
    elif candidate.unit == "F":
        temp_f = value
    else:
        return None
    if temp_f < _MIN_F or temp_f > _MAX_F:
        return None
    return temp_f


def reading_from_tft(temp_f: float, system: str) -> Reading:
    """Dashboard reading in the garage unit system. Stored internally as Fahrenheit."""
    celsius = (temp_f - 32.0) * 5.0 / 9.0
    number, unit = convert(celsius, "C", system)
    low, _ = convert(_LOW_C, "C", system)
    high, _ = convert(_HIGH_C, "C", system)
    return Reading(TFT_PID, TFT_LABEL, f"{number:.0f} {unit}", number, low, high)


def decode_reply(lines: list[str], is_can: bool, candidate: TftCandidate) -> Optional[float]:
    """Fahrenheit from a positive reply, or None when the module refused it."""
    payload = response_payload(lines, is_can, candidate.mode, candidate.pid)
    if payload is None:
        return None
    return payload_temp_f(candidate, payload)


def catalog_entry() -> dict:
    """Gauge and CSV metadata for the live TFT channel."""
    return {
        "label": TFT_LABEL,
        "unit": "C",
        "low": _LOW_C,
        "high": _HIGH_C,
        "places": 0,
        "decode": True,
        "kind": "temp",
    }
