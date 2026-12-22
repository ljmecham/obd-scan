"""Mode 22 custom PID packs.

Bundled packs live in ``obd/pid_packs``. A laptop can add more JSON files in
the ``pid_packs`` folder next to the program. A pack PID is polled only after
the module returns a positive reply, and a miss does not remove Mode 01 PIDs.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Optional

from obd.link import Reading, convert, interpret
from obd.paths import data_dir

FORMULAS = {
    "A": lambda a, b: a,
    "A-40": lambda a, b: a - 40.0,
    "AB": lambda a, b: a * 256.0 + b,
    "AB/10-40": lambda a, b: (a * 256.0 + b) / 10.0 - 40.0,
    "AB/64": lambda a, b: (a * 256.0 + b) / 64.0,
    "AB/64-40": lambda a, b: (a * 256.0 + b) / 64.0 - 40.0,
    "A*100/255": lambda a, b: a * 100.0 / 255.0,
}


@dataclass
class PackPid:
    pack: str
    id: str
    mode: str
    pid: str
    label: str
    formula: str
    unit: str
    nbytes: int
    low: float
    high: float
    places: int
    header: str = ""

    @property
    def key(self) -> str:
        return f"{self.pack}:{self.id}"


@dataclass
class PidPack:
    id: str
    name: str
    notes: str = ""
    pids: list[PackPid] = field(default_factory=list)
    source: str = ""


# Specs the logger and gauges can see after a pack is enabled. Keyed by "pack:pid".
ACTIVE: dict[str, dict] = {}


def bundled_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "pid_packs")


def user_dir() -> str:
    """Folder next to the program where a laptop can drop extra pack files."""
    return os.path.join(data_dir(), "pid_packs")


def eval_formula(formula: str, data: bytes) -> Optional[float]:
    key = (formula or "").replace(" ", "").upper()
    fn = FORMULAS.get(key)
    if fn is None or not data:
        return None
    if key.startswith("AB") and len(data) < 2:
        return None
    return float(fn(float(data[0]), float(data[1]) if len(data) > 1 else 0.0))


def _pack_from(raw: dict, source: str) -> Optional[PidPack]:
    pack_id = str(raw.get("id") or "").strip()
    if not pack_id:
        return None
    pids = []
    for item in raw.get("pids") or []:
        pid = str(item.get("pid") or item.get("id") or "").strip().upper()
        formula = str(item.get("formula") or "A")
        if not pid or formula.replace(" ", "").upper() not in FORMULAS:
            continue
        pids.append(PackPid(
            pack=pack_id,
            id=str(item.get("id") or pid),
            mode=str(item.get("mode") or "22").strip(),
            pid=pid,
            label=str(item.get("label") or pid),
            formula=formula,
            unit=str(item.get("unit") or ""),
            nbytes=int(item.get("bytes") or 1),
            low=float(item.get("low") if item.get("low") is not None else 0),
            high=float(item.get("high") if item.get("high") is not None else 1),
            places=int(item.get("places") or 0),
            header=str(item.get("header") or "").strip().upper(),
        ))
    return PidPack(
        id=pack_id,
        name=str(raw.get("name") or pack_id),
        notes=str(raw.get("notes") or ""),
        pids=pids,
        source=source,
    )


def load_packs() -> list[PidPack]:
    """Bundled packs first. A user file with the same id replaces the bundled one."""
    found: dict[str, PidPack] = {}
    for folder in (bundled_dir(), user_dir()):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.lower().endswith(".json"):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    raw = json.load(handle)
                pack = _pack_from(raw, path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            if pack and pack.pids:
                found[pack.id] = pack
    return list(found.values())


def pack_by_id(packs: list[PidPack], pack_id: str) -> Optional[PidPack]:
    for pack in packs:
        if pack.id == pack_id:
            return pack
    return None


def response_payload(lines: list[str], is_can: bool, mode: str, pid: str) -> Optional[bytes]:
    """Bytes after a positive Mode 22 (or other) reply, or None when the ECU refused it."""
    try:
        service = (int(mode, 16) + 0x40) & 0xFF
        want = bytes.fromhex(pid)
    except ValueError:
        return None
    for _ecu, data in interpret(lines, is_can):
        if len(data) >= 3 and data[0] == 0x7F and data[1] == int(mode, 16):
            return None
        if len(data) >= 1 + len(want) and data[0] == service and bytes(data[1:1 + len(want)]) == want:
            body = bytes(data[1 + len(want):])
            return body or None
    return None


def reading_from_pack(spec: PackPid, data: bytes, system: str) -> Optional[Reading]:
    value = eval_formula(spec.formula, data[: max(spec.nbytes, 1)])
    if value is None:
        return None
    number, unit = convert(value, spec.unit, system) if spec.unit else (value, "")
    low, _ = convert(spec.low, spec.unit, system) if spec.unit else (spec.low, "")
    high, _ = convert(spec.high, spec.unit, system) if spec.unit else (spec.high, "")
    text = f"{number:.{spec.places}f} {unit}".strip()
    return Reading(spec.key, spec.label, text, number, low, high)


def activate(specs: list[PackPid]) -> None:
    """Publish enabled pack PIDs for the logger and the gauge list."""
    ACTIVE.clear()
    for spec in specs:
        ACTIVE[spec.key] = {
            "label": spec.label,
            "unit": spec.unit,
            "low": spec.low,
            "high": spec.high,
            "places": spec.places,
            "decode": True,
        }


def enabled_specs(vehicle: dict, packs: Optional[list[PidPack]] = None) -> list[PackPid]:
    """Pack PIDs this vehicle has probed successfully and left switched on."""
    chosen = set(vehicle.get("packs") or [])
    allowed = set(vehicle.get("custom_pids") or [])
    if not chosen:
        return []
    specs = []
    for pack in packs if packs is not None else load_packs():
        if pack.id not in chosen:
            continue
        for spec in pack.pids:
            # Only PIDs that already returned a positive response are polled.
            if spec.key in allowed:
                specs.append(spec)
    return specs
