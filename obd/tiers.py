"""Fast and slow polling tiers.

Fast channels (rpm, speed, load, throttle, MAP, MAF, trims, rail pressure,
oxygen, timing) are requested every cycle. Slow channels (temperatures, fuel
level, baro, distances, voltage) are requested about every 8 seconds. The
caller keeps the last slow reading and writes it into the rows in between.
"""

from __future__ import annotations

# Mode 01 bus ids requested every cycle. Sub-channels such as "14.T" follow
# their parent bus, which the caller passes in.
FAST_TIER = frozenset({
    "04",
    "06", "07", "08", "09",
    "0A", "22", "23", "59",
    "0B", "0C", "0D", "0E", "10",
    "11", "45", "47", "48", "49", "4A", "4B", "4C", "5A",
    "14", "15", "16", "17", "18", "19", "1A", "1B",
    "24", "25", "26", "27", "28", "29", "2A", "2B",
    "34", "35", "36", "37", "38", "39", "3A", "3B",
    "55", "56", "57", "58",
})

# Coolant, intake, baro, fuel level, ambient, run time, distances, catalyst
# and oil temperature, and both voltage sources stay on the slow tier.
SLOW_EXAMPLES = frozenset({
    "05", "0F", "33", "2F", "46", "1F", "21", "31", "3C", "3D", "3E", "3F",
    "42", "5C", "RV",
})

DEFAULT_SLOW_SECONDS = 8.0


def classify(pid: str, bus: str) -> str:
    """Return 'fast' or 'slow' for one dashboard channel."""
    if pid == "RV" or bus == "RV":
        return "slow"
    key = (bus or pid or "").upper()
    if key in FAST_TIER:
        return "fast"
    return "slow"


class TierScheduler:
    """Decides which PIDs are due on this cycle.

    The first call always includes the slow tier so the log has a value to
    carry forward. Later calls include it again once ``slow_seconds`` has passed.
    """

    def __init__(self, slow_seconds: float = DEFAULT_SLOW_SECONDS) -> None:
        self.slow_seconds = slow_seconds
        self.last_slow: float | None = None

    def split(self, items: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
        fast: list[str] = []
        slow: list[str] = []
        seen: set[str] = set()
        for pid, bus in items:
            if pid in seen:
                continue
            seen.add(pid)
            if classify(pid, bus) == "fast":
                fast.append(pid)
            else:
                slow.append(pid)
        return fast, slow

    def due(self, items: list[tuple[str, str]], now: float) -> tuple[list[str], list[str], bool]:
        """Return (pids to request, slow pids, whether the slow tier is included)."""
        fast, slow = self.split(items)
        include = self.last_slow is None or (now - self.last_slow) >= self.slow_seconds
        if include:
            self.last_slow = now
            return fast + slow, slow, True
        return list(fast), slow, False


def carry_forward(fresh: list, held: dict, slow_pids: list[str]) -> list:
    """Append the latest slow readings that were not requested this cycle.

    ``held`` is updated with everything in ``fresh``. Readings are opaque
    objects with a ``pid`` attribute so tests can use simple stand-ins.
    """
    have = {item.pid for item in fresh}
    merged = list(fresh)
    for pid in slow_pids:
        if pid not in have and pid in held:
            merged.append(held[pid])
    for item in fresh:
        held[item.pid] = item
    return merged
