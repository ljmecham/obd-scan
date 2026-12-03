"""Compact plain-text diagnostic summary for the clipboard."""

from __future__ import annotations


def _hit(hit) -> tuple[str, str]:
    if isinstance(hit, dict):
        return str(hit.get("code") or ""), str(hit.get("description") or hit.get("meaning") or "")
    return str(getattr(hit, "code", "") or ""), str(getattr(hit, "meaning", "") or "")


def _codes_block(codes: dict | None) -> list[str]:
    if not codes:
        return ["Codes: not read."]
    mil = codes.get("mil") or {}
    if not isinstance(mil, dict):
        mil = {"on": bool(getattr(mil, "on", False)), "count": getattr(mil, "count", 0)}
    state = "on" if mil.get("on") else "off"
    lines = [f"Check engine: {state} (count {mil.get('count', 0)})"]
    for title, key in (("Stored", "stored"), ("Pending", "pending"), ("Permanent", "permanent")):
        hits = codes.get(key) or []
        if not hits:
            lines.append(f"{title}: none")
            continue
        rendered = []
        for hit in hits:
            code, meaning = _hit(hit)
            rendered.append(f"{code} — {meaning}".rstrip(" —"))
        lines.append(f"{title}: " + "; ".join(rendered))
    return lines


def _freeze_block(code: str, readings: list | None) -> list[str]:
    lines = [f"Freeze frame: {code or 'none'}"]
    for reading in readings or []:
        if isinstance(reading, dict):
            label = reading.get("label") or reading.get("pid") or "Reading"
            text = reading.get("text") or ""
        else:
            label = getattr(reading, "label", "") or "Reading"
            text = getattr(reading, "text", "") or ""
        lines.append(f"  {label}: {text}")
    return lines


def _repair_block(repair: dict | None) -> list[str]:
    if not repair:
        return ["Latest repair: none saved."]
    mileage = f" ({repair.get('mileage')})" if repair.get("mileage") else ""
    when = repair.get("date") or repair.get("timestamp") or ""
    lines = [f"Latest repair: {when} {repair.get('title') or 'Repair'}{mileage}".rstrip()]
    notes = (repair.get("notes") or "").strip()
    if notes:
        lines.append(f"  {notes}")
    return lines


def _drive_block(drive: dict | None, findings: list | None) -> list[str]:
    if not drive:
        return ["Drive: no log loaded."]
    lines = [f"Drive: {drive.get('duration') or '0:00'}, {drive.get('samples', 0)} samples"]
    if drive.get("idle_trim") is not None:
        lines.append(f"  Idle fuel trim: {drive['idle_trim']:+.1f}%")
    if drive.get("cruise_trim") is not None:
        lines.append(f"  Cruise fuel trim: {drive['cruise_trim']:+.1f}%")
    for item in drive.get("ranges") or []:
        lines.append(f"  {item.get('name')}: {item.get('min'):.1f} to {item.get('max'):.1f}")
    found = list(findings or [])
    if not found:
        lines.append("  Health check: no pattern matched.")
    else:
        lines.append("  Health check:")
        for finding in found:
            if hasattr(finding, "line"):
                lines.append(f"  - {finding.line()}")
            elif isinstance(finding, dict):
                lines.append(f"  - {finding.get('title')}: {finding.get('detail')}")
            else:
                lines.append(f"  - {finding}")
    return lines


def format_summary(
    *,
    vehicle_name: str = "",
    vin: str = "",
    protocol: str = "",
    codes: dict | None = None,
    freeze_code: str = "",
    freeze: list | None = None,
    repair: dict | None = None,
    drive: dict | None = None,
    findings: list | None = None,
) -> str:
    """One clipboard-sized snapshot of the active vehicle."""
    lines = [
        "OBD Scan summary",
        f"Vehicle: {vehicle_name or 'Vehicle'}",
        f"VIN: {vin or 'not reported'}",
        f"Protocol: {protocol or 'not reported'}",
        "",
    ]
    lines.extend(_codes_block(codes))
    lines.append("")
    lines.extend(_freeze_block(freeze_code, freeze))
    lines.append("")
    lines.extend(_repair_block(repair))
    lines.append("")
    lines.extend(_drive_block(drive, findings))
    return "\n".join(lines).rstrip() + "\n"
