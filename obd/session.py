"""Per-channel min / max / average for the current connection."""

from __future__ import annotations

from typing import Optional


class SessionStats:
    def __init__(self) -> None:
        self._rows: dict[str, dict] = {}

    def clear(self) -> None:
        self._rows.clear()

    def note(self, pid: str, number: Optional[float], label: str = "", unit: str = "") -> None:
        if not pid or number is None:
            return
        value = float(number)
        row = self._rows.get(pid)
        if row is None:
            self._rows[pid] = {
                "pid": pid,
                "label": label or pid,
                "unit": unit,
                "min": value,
                "max": value,
                "sum": value,
                "count": 1,
            }
            return
        row["min"] = min(row["min"], value)
        row["max"] = max(row["max"], value)
        row["sum"] += value
        row["count"] += 1
        if label:
            row["label"] = label
        if unit:
            row["unit"] = unit

    def get(self, pid: str) -> Optional[dict]:
        row = self._rows.get(pid)
        if not row:
            return None
        count = row["count"] or 1
        return {
            "pid": pid,
            "label": row["label"],
            "unit": row["unit"],
            "min": row["min"],
            "max": row["max"],
            "avg": row["sum"] / count,
            "count": count,
        }

    def summary_lines(self) -> list[str]:
        lines = []
        for pid in self._rows:
            item = self.get(pid)
            if not item:
                continue
            unit = f" {item['unit']}" if item["unit"] else ""
            lines.append(
                f"{item['label']}: min {item['min']:.2f}{unit}   "
                f"avg {item['avg']:.2f}{unit}   max {item['max']:.2f}{unit}   "
                f"n={item['count']}"
            )
        return lines

    def card_text(self, pid: str) -> str:
        item = self.get(pid)
        if not item:
            return ""
        return f"min {item['min']:.1f}   max {item['max']:.1f}   avg {item['avg']:.1f}"
