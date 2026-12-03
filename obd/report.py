"""Self-contained HTML and Markdown diagnostic reports."""

from __future__ import annotations

import html
import os
import time
from typing import Optional

from obd.health import Finding, analyze
from obd.logbook import load_csv


def _esc(value) -> str:
    return html.escape("" if value is None else str(value))


def _clock(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _column(fields: list[str], *needles: str) -> str:
    for name in fields:
        low = name.lower()
        if all(needle.lower() in low for needle in needles):
            return name
    return ""


def _nums(rows: list[dict], name: str) -> list[float]:
    found = []
    for row in rows:
        try:
            found.append(float(row[name]))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def drive_summary(rows: list[dict], fields: list[str]) -> dict:
    """Duration, idle versus cruise trims, and min/max of the main sensors."""
    duration = 0.0
    if rows:
        try:
            duration = float(rows[-1].get("time_s") or 0) - float(rows[0].get("time_s") or 0)
        except (TypeError, ValueError):
            duration = 0.0
    summary = {
        "samples": len(rows),
        "duration_s": max(0.0, duration),
        "duration": _clock(max(0.0, duration)),
        "idle_trim": None,
        "cruise_trim": None,
        "ranges": [],
        "events": [],
    }
    trim_name = _column(fields, "total fuel trim", "bank 1") or _column(fields, "short trim", "bank 1")
    speed_name = _column(fields, "vehicle speed")
    if trim_name and speed_name and rows:
        us = "(mph)" in speed_name.lower() or "(f)" in " ".join(fields).lower()
        idle_cut = 3.0 if us else 5.0
        cruise_cut = 35.0 if us else 55.0
        idle, cruise = [], []
        for row in rows:
            try:
                trim = float(row[trim_name])
                speed = float(row[speed_name])
            except (KeyError, TypeError, ValueError):
                continue
            if speed <= idle_cut:
                idle.append(trim)
            elif speed >= cruise_cut:
                cruise.append(trim)
        if idle:
            summary["idle_trim"] = sum(idle) / len(idle)
        if cruise:
            summary["cruise_trim"] = sum(cruise) / len(cruise)
    for needles in (
        ("coolant",),
        ("oil temperature",),
        ("fuel rail",),
        ("battery",),
        ("module voltage",),
    ):
        name = _column(fields, *needles)
        values = _nums(rows, name) if name else []
        if values:
            summary["ranges"].append({
                "name": name,
                "min": min(values),
                "max": max(values),
            })
    if "Event" in fields:
        for row in rows:
            text = (row.get("Event") or "").strip()
            if text:
                summary["events"].append({"time": row.get("time_s", ""), "iso": row.get("iso", ""), "text": text})
    return summary


def _codes_block(codes: dict) -> list[str]:
    lines = []
    if not codes:
        return ["Codes were not read."]
    mil = codes.get("mil") or {}
    state = "on" if mil.get("on") else "off"
    lines.append(f"Check engine light: {state}. Count: {mil.get('count', 0)}.")
    for key, title in (("stored", "Stored"), ("pending", "Pending"), ("permanent", "Permanent")):
        hits = codes.get(key) or []
        if not hits:
            lines.append(f"{title}: none.")
            continue
        lines.append(f"{title}:")
        for hit in hits:
            code = getattr(hit, "code", None) or hit.get("code", "")
            meaning = getattr(hit, "meaning", None) or hit.get("meaning", "")
            lines.append(f"- {code} — {meaning}")
    return lines


def _ready_lines(rows: list) -> list[str]:
    if not rows:
        return ["Readiness was not read."]
    lines = []
    for row in rows:
        name = getattr(row, "name", "")
        cycle = getattr(row, "cycle", "")
        if not getattr(row, "supported", False):
            state = "not supported"
        elif getattr(row, "complete", False):
            state = "complete"
        else:
            state = "not complete"
        lines.append(f"- {name} ({cycle}): {state}")
    return lines


def _monitor_lines(rows: list) -> list[str]:
    if not rows:
        return ["On-board test results were not read."]
    lines = []
    for row in rows:
        lines.append(
            f"- {row.monitor} test {row.tid}: {row.value} (limits {row.minimum} to {row.maximum}) — {row.result}"
        )
    return lines


def _repair_lines(repairs: list) -> list[str]:
    if not repairs:
        return ["No repair notes are saved for this vehicle."]
    lines = []
    for item in list(repairs)[:8]:
        if not isinstance(item, dict):
            lines.append(f"- {item}")
            continue
        mileage = f" ({item.get('mileage')})" if item.get("mileage") else ""
        when = item.get("date") or item.get("timestamp") or ""
        lines.append(f"- {when}{mileage} — {item.get('title') or 'Repair'}".strip())
        notes = (item.get("notes") or "").strip()
        if notes:
            lines.append(f"  {notes}")
    return lines


def _freeze_lines(code: Optional[str], readings: list) -> list[str]:
    lines = [f"Freeze frame: {code or 'none stored'}."]
    for reading in readings or []:
        lines.append(f"- {reading.label}: {reading.text}")
    return lines


def build_report(context: dict) -> tuple[str, str]:
    """Return (markdown, html) for one vehicle snapshot and optional drive log."""
    vehicle = context.get("vehicle") or {}
    name = vehicle.get("name") or "Vehicle"
    facts = context.get("facts")
    speed = context.get("speed") or vehicle.get("speed") or {}
    rows = context.get("rows") or []
    fields = context.get("fields") or (list(rows[0].keys()) if rows else [])
    summary = drive_summary(rows, fields) if rows else None
    findings = context.get("findings")
    if findings is None and rows:
        findings = analyze(rows, fields)
    findings = list(findings or [])

    md: list[str] = [f"# {name} diagnostic report", ""]
    md.append(f"- Vehicle: {name}")
    vin = ""
    protocol = ""
    adapter = ""
    if facts is not None:
        vin = getattr(facts, "vin", "") or vehicle.get("vin", "")
        protocol = getattr(facts, "protocol", "")
        adapter = getattr(facts, "adapter", "")
    else:
        vin = vehicle.get("vin", "")
    md.append(f"- VIN: {vin or 'not reported'}")
    md.append(f"- Protocol: {protocol or vehicle.get('detected_protocol') or 'not reported'}")
    md.append(f"- Adapter: {adapter or 'not reported'}")
    if speed:
        md.append(
            f"- Measured speed: {speed.get('label', '')}, "
            f"{speed.get('latency_ms', 0)} ms/request, "
            f"{speed.get('pids_per_second', 0)} PIDs/s, "
            f"fast sweep {speed.get('sweep_s', 0)} s"
        )
    md.append("")
    md.append("## Trouble codes")
    md.extend(_codes_block(context.get("codes") or {}))
    md.append("")
    md.append("## Freeze frame")
    md.extend(_freeze_lines(context.get("freeze_code"), context.get("freeze") or []))
    md.append("")
    md.append("## Recent repairs")
    md.extend(_repair_lines(context.get("repairs") or []))
    md.append("")
    md.append("## Readiness")
    md.extend(_ready_lines(context.get("readiness") or []))
    md.append("")
    md.append("## On-board tests")
    md.extend(_monitor_lines(context.get("monitors") or []))
    md.append("")
    md.append("## Drive")
    if not summary:
        md.append("No drive log was attached.")
    else:
        md.append(f"- Samples: {summary['samples']}")
        md.append(f"- Duration: {summary['duration']}")
        if summary["idle_trim"] is not None:
            md.append(f"- Idle fuel trim, bank 1: {summary['idle_trim']:+.1f}%")
        if summary["cruise_trim"] is not None:
            md.append(f"- Cruise fuel trim, bank 1: {summary['cruise_trim']:+.1f}%")
        for item in summary["ranges"]:
            md.append(f"- {item['name']}: min {item['min']:.2f}, max {item['max']:.2f}")
        if summary["events"]:
            md.append("- Event markers:")
            for event in summary["events"]:
                md.append(f"  - {event['time']}s {event['text']}")
        else:
            md.append("- Event markers: none.")
    md.append("")
    md.append("## Health check")
    if not findings:
        md.append("No pattern in this log matched the built-in checks.")
    else:
        for finding in findings:
            md.append(f"- **{finding.title}** ({finding.at}) — {finding.detail}")
    markdown = "\n".join(md) + "\n"
    return markdown, _html(name, markdown, findings)


def _html(title: str, markdown: str, findings: list[Finding]) -> str:
    parts = [
        "<!DOCTYPE html>",
        "<html lang=\"en\"><head><meta charset=\"utf-8\">",
        f"<title>{_esc(title)} diagnostic report</title>",
        "<style>",
        "body{margin:0;background:#0e141b;color:#e8eef6;font:15px/1.5 'Segoe UI',sans-serif;}",
        "main{max-width:880px;margin:0 auto;padding:28px 22px 48px;}",
        "h1{font-size:26px;margin:0 0 8px;}",
        "h2{font-size:16px;color:#8b9bb0;letter-spacing:.04em;text-transform:uppercase;margin:28px 0 8px;}",
        "section{background:#1c2531;border:1px solid #314052;border-radius:12px;padding:14px 16px;margin:10px 0;}",
        "li{margin:4px 0;} .watch{color:#e8a838;} .alert{color:#ff5d5d;} .ok{color:#3dd68c;}",
        "p{margin:6px 0;}",
        "</style></head><body><main>",
        f"<h1>{_esc(title)}</h1>",
        "<p class=\"ok\">OBD Scan report. This file stands alone; it does not call out to the network.</p>",
    ]
    section = []
    heading = ""
    for line in markdown.splitlines():
        if line.startswith("# "):
            continue
        if line.startswith("## "):
            if section:
                parts.append("<section>" + heading + "".join(section) + "</section>")
            heading = f"<h2>{_esc(line[3:])}</h2>"
            section = []
            continue
        if line.startswith("- **"):
            # finding
            body = line[2:]
            css = "alert" if any(item.severity == "alert" and item.title in body for item in findings) else "watch"
            section.append(f"<p class=\"{css}\">{_inline(body)}</p>")
        elif line.startswith("- "):
            section.append(f"<p>{_inline(line[2:])}</p>")
        elif line.startswith("  - "):
            section.append(f"<p style=\"margin-left:16px\">{_esc(line[4:])}</p>")
        elif line.strip():
            section.append(f"<p>{_esc(line)}</p>")
    if section:
        parts.append("<section>" + heading + "".join(section) + "</section>")
    parts.append("</main></body></html>")
    return "\n".join(parts)


def _inline(text: str) -> str:
    """Escape, then restore the **bold** markers used in finding lines."""
    escaped = _esc(text)
    return escaped.replace("**", "")


def write_report(directory: str, stem: str, context: dict) -> tuple[str, str]:
    os.makedirs(directory, exist_ok=True)
    markdown, page = build_report(context)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in stem).strip("_") or "report"
    base = os.path.join(directory, safe)
    md_path = base + ".md"
    html_path = base + ".html"
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write(markdown)
    with open(html_path, "w", encoding="utf-8") as handle:
        handle.write(page)
    return html_path, md_path


def report_stem(vehicle: str, csv_path: str = "") -> str:
    if csv_path:
        base = os.path.splitext(os.path.basename(csv_path))[0]
        return f"{base}-report"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in vehicle).strip("_") or "vehicle"
    return f"{safe}-{stamp}-report"


def load_log(path: str) -> tuple[list[str], list[dict]]:
    if not path or not os.path.exists(path):
        return [], []
    return load_csv(path)
