"""Recommend a logging rate from a short bus-speed measurement.

The fast-tier sweep has to finish inside the logging interval, with headroom
so a slow reply does not pile the next request on top of it.
"""

from __future__ import annotations

from dataclasses import dataclass

# Interval must cover the measured sweep times this factor.
HEADROOM = 1.4

# code, seconds between samples (None = do not add a wait), label
RATE_CHOICES = (
    ("2", 0.5, "2 Hz (0.5 s)"),
    ("1", 1.0, "1 Hz (1.0 s)"),
    ("0.5", 2.0, "0.5 Hz (2.0 s)"),
    ("0.2", 5.0, "0.2 Hz (5 s)"),
    ("5", 0.2, "5 Hz (0.2 s)"),
    ("10", 0.1, "10 Hz (0.1 s)"),
    ("sweep", None, "Every sweep"),
)


@dataclass(frozen=True)
class SpeedResult:
    latency_ms: float
    pids_per_second: float
    sweep_s: float
    fast_count: int
    request_count: int
    code: str
    label: str

    def as_dict(self) -> dict:
        return {
            "latency_ms": round(self.latency_ms, 1),
            "pids_per_second": round(self.pids_per_second, 2),
            "sweep_s": round(self.sweep_s, 3),
            "fast_count": self.fast_count,
            "request_count": self.request_count,
            "code": self.code,
            "label": self.label,
        }


def rate_code(value) -> str:
    """Turn a combobox label or a stored code into the code live polling uses."""
    text = str(value).strip()
    lowered = text.lower()
    for code, _seconds, label in RATE_CHOICES:
        if lowered in (code.lower(), label.lower()):
            return code
    if lowered in ("every", "every sweep"):
        return "sweep"
    return text


def rate_label(code: str) -> str:
    for item, _seconds, label in RATE_CHOICES:
        if item == str(code):
            return label
    return str(code)


def recommend(
    sweep_s: float,
    *,
    latency_ms: float = 0.0,
    fast_count: int = 0,
    request_count: int = 0,
    headroom: float = HEADROOM,
) -> SpeedResult:
    """Pick the fastest preset whose interval still covers the sweep plus headroom.

    A sweep that cannot fit in 2 seconds is logged every time the sweep finishes
    instead of waiting for a clock that the bus cannot keep.
    """
    sweep = max(0.0, float(sweep_s or 0.0))
    needed = sweep * headroom
    if needed <= 0.5:
        code = "2"
    elif needed <= 1.0:
        code = "1"
    elif needed <= 2.0:
        code = "0.5"
    else:
        code = "sweep"
    rate = (fast_count / sweep) if sweep > 0 and fast_count else 0.0
    return SpeedResult(
        latency_ms=max(0.0, float(latency_ms or 0.0)),
        pids_per_second=rate,
        sweep_s=sweep,
        fast_count=int(fast_count or 0),
        request_count=int(request_count or 0),
        code=code,
        label=rate_label(code),
    )


def median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0
