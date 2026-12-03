"""Guided idle, charging, and warmup tests. Scoring is pure; the dialog only collects samples."""

from __future__ import annotations

import time
import tkinter as tk

from obd.theme import ACCENT, BAD, BG, CARD, FONT, MONO, MUTED, OK, TEXT, TRACK, WARN

IDLE_RPM = (500.0, 1500.0)
RAISED_RPM = (1800.0, 3400.0)


def _total(sample: dict):
    if sample.get("total") is not None:
        return float(sample["total"])
    if sample.get("stft") is not None and sample.get("ltft") is not None:
        return float(sample["stft"]) + float(sample["ltft"])
    if sample.get("stft") is not None:
        return float(sample["stft"])
    return None


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def split_vacuum(samples: list[dict]) -> tuple[list[float], list[float]]:
    """Warm-idle trims versus trims near 2,500 rpm."""
    idle: list[float] = []
    raised: list[float] = []
    for sample in samples or []:
        rpm = sample.get("rpm")
        trim = _total(sample)
        if rpm is None or trim is None:
            continue
        rpm = float(rpm)
        if IDLE_RPM[0] <= rpm < IDLE_RPM[1]:
            idle.append(trim)
        elif RAISED_RPM[0] <= rpm <= RAISED_RPM[1]:
            raised.append(trim)
    return idle, raised


def score_vacuum(samples: list[dict]) -> dict:
    """Compare idle and raised-rpm total fuel trim.

    Suspected Vacuum Leak: idle median is at least +8% and at least 6 points
    higher than the raised-rpm median.
    High Load Trim: raised-rpm median is at least +8% and at least 4 points
    higher than idle, or both medians are at least +10%.
    Pass: both medians stay within ±10% and neither fault pattern matched.
    """
    idle, raised = split_vacuum(samples)
    result = {
        "id": "vacuum",
        "title": "Vacuum / Unmetered Air Leak Check",
        "verdict": "Incomplete",
        "summary": "",
        "idle_median": None,
        "idle_max": None,
        "raised_median": None,
        "raised_max": None,
        "idle_count": len(idle),
        "raised_count": len(raised),
    }
    if len(idle) < 5 or len(raised) < 4:
        result["summary"] = (
            f"Need at least 5 idle samples and 4 samples near 2,500 rpm. "
            f"Collected {len(idle)} idle and {len(raised)} raised-rpm."
        )
        return result
    idle_med = _median(idle)
    raised_med = _median(raised)
    idle_max = max(idle)
    raised_max = max(raised)
    result.update({
        "idle_median": idle_med,
        "idle_max": idle_max,
        "raised_median": raised_med,
        "raised_max": raised_max,
    })
    numbers = (
        f"Idle total fuel trim median {idle_med:+.1f}% (max {idle_max:+.1f}%). "
        f"Raised-rpm median {raised_med:+.1f}% (max {raised_max:+.1f}%)."
    )
    if idle_med >= 8 and (idle_med - raised_med) >= 6:
        verdict = "Suspected Vacuum Leak"
    elif (raised_med >= 8 and (raised_med - idle_med) >= 4) or (idle_med >= 10 and raised_med >= 10):
        verdict = "High Load Trim"
    elif abs(idle_med) <= 10 and abs(raised_med) <= 10:
        verdict = "Pass"
    elif idle_med >= 10:
        verdict = "Suspected Vacuum Leak"
    else:
        verdict = "High Load Trim"
    result["verdict"] = verdict
    result["summary"] = f"{verdict}. {numbers}"
    return result


def _bucket(samples: list[dict]) -> dict[str, list[float]]:
    found = {"resting": [], "cranking": [], "idle": [], "raised": []}
    for sample in samples or []:
        phase = sample.get("phase")
        volts = sample.get("voltage")
        if phase in found and volts is not None:
            found[phase].append(float(volts))
    return found


def score_charging(samples: list[dict]) -> dict:
    """Flag a cranking sag under 9.6 V, charging under 13.2 V, or charging over 15.2 V."""
    buckets = _bucket(samples)
    resting = _median(buckets["resting"]) if buckets["resting"] else None
    crank = min(buckets["cranking"]) if buckets["cranking"] else None
    idle = _median(buckets["idle"]) if buckets["idle"] else None
    raised = _median(buckets["raised"]) if buckets["raised"] else None
    result = {
        "id": "charging",
        "title": "Charging & Cranking Voltage Check",
        "verdict": "Incomplete",
        "summary": "",
        "resting": resting,
        "crank_min": crank,
        "idle": idle,
        "raised": raised,
    }
    if crank is None and idle is None and raised is None:
        result["summary"] = "Record cranking, warm idle, or 2,000 rpm charging before scoring."
        return result
    flags = []
    if crank is not None and crank < 9.6:
        flags.append("Weak battery")
    weak = (idle is not None and idle < 13.2) or (raised is not None and raised < 13.2)
    over = (idle is not None and idle > 15.2) or (raised is not None and raised > 15.2)
    if weak:
        flags.append("Weak alternator")
    if over:
        flags.append("Overcharging")
    verdict = ", ".join(flags) if flags else "Pass"
    parts = []
    if resting is not None:
        parts.append(f"Key-on resting {resting:.2f} V")
    if crank is not None:
        parts.append(f"cranking minimum {crank:.2f} V")
    if idle is not None:
        parts.append(f"warm idle {idle:.2f} V")
    if raised is not None:
        parts.append(f"2,000 rpm {raised:.2f} V")
    result["verdict"] = verdict
    result["summary"] = f"{verdict}. " + ", ".join(parts) + "."
    return result


def _cruise(sample: dict, system: str) -> bool:
    speed = sample.get("speed")
    if speed is not None:
        cutoff = 25.0 if system == "us" else 40.0
        return float(speed) >= cutoff
    rpm = sample.get("rpm")
    return rpm is not None and float(rpm) >= 1500


def score_thermostat(samples: list[dict], system: str = "us") -> dict:
    """Pass when coolant reaches the normal band and does not fall more than 10 °C while cruising."""
    us = system == "us"
    floor = 185.0 if us else 85.0
    ceiling = 210.0 if us else 99.0
    drop_limit = 18.0 if us else 10.0
    unit = "F" if us else "C"
    points = []
    for index, sample in enumerate(samples or []):
        coolant = sample.get("coolant")
        if coolant is None:
            continue
        points.append({
            "t": sample.get("t", index),
            "coolant": float(coolant),
            "speed": sample.get("speed"),
            "rpm": sample.get("rpm"),
        })
    result = {
        "id": "thermostat",
        "title": "Thermostat & Warmup Check",
        "verdict": "Incomplete",
        "summary": "",
        "start": None,
        "peak": None,
        "floor": floor,
        "ceiling": ceiling,
        "drop": None,
    }
    if len(points) < 4:
        result["summary"] = f"Need at least 4 coolant samples. Collected {len(points)}."
        return result
    start = points[0]["coolant"]
    peak = max(item["coolant"] for item in points)
    result["start"] = start
    result["peak"] = peak
    running_peak = None
    drop = 0.0
    dropped = False
    for item in points:
        if running_peak is None or item["coolant"] > running_peak:
            running_peak = item["coolant"]
            continue
        if running_peak < floor or not _cruise(item, system):
            continue
        fall = running_peak - item["coolant"]
        if fall > drop:
            drop = fall
        if fall > drop_limit:
            dropped = True
    result["drop"] = drop
    if peak < floor:
        verdict = "Below operating range"
    elif dropped:
        verdict = "Dropped while cruising"
    else:
        verdict = "Pass"
    extra = ""
    if peak > ceiling:
        extra = f" Peak {peak:.0f} {unit} is above the usual {floor:.0f}–{ceiling:.0f} {unit} band."
    result["verdict"] = verdict
    result["summary"] = (
        f"{verdict}. Coolant started at {start:.0f} {unit} and reached {peak:.0f} {unit} "
        f"(normal {floor:.0f}–{ceiling:.0f} {unit}). "
        f"Largest cruise drop {drop:.0f} {unit} (limit {drop_limit:.0f} {unit}).{extra}"
    )
    return result


def journal_fields(result: dict, date: str = "") -> dict:
    """A repair-log row for a finished guided test."""
    return {
        "date": date or time.strftime("%Y-%m-%d"),
        "title": f"{result.get('title') or 'Guided test'}: {result.get('verdict') or ''}".strip(),
        "notes": result.get("summary") or "",
        "mileage": "",
    }


def snapshot(latest: dict) -> dict:
    """Numbers the guided tests need, taken from the live reading map."""

    def num(pid: str):
        reading = (latest or {}).get(pid)
        if reading is None:
            return None
        if isinstance(reading, (int, float)):
            return float(reading)
        number = getattr(reading, "number", None)
        return float(number) if isinstance(number, (int, float)) else None

    stft = num("06")
    ltft = num("07")
    total = num("DT1")
    if total is None and stft is not None and ltft is not None:
        total = stft + ltft
    volts = num("RV")
    if volts is None:
        volts = num("42")
    return {
        "rpm": num("0C"),
        "speed": num("0D"),
        "coolant": num("05"),
        "load": num("04"),
        "stft": stft,
        "ltft": ltft,
        "total": total,
        "voltage": volts,
    }


PROCEDURES = (
    {
        "id": "vacuum",
        "title": "Vacuum / unmetered air",
        "blurb": "Warm idle, then a steady 2,500 rpm. Compares total fuel trim.",
        "phases": (
            {"id": "idle", "prompt": "Engine warm. Hold idle for 15–20 seconds, then press Phase done."},
            {"id": "raised", "prompt": "Hold a steady 2,500 rpm for 10–15 seconds, then press Phase done."},
        ),
    },
    {
        "id": "charging",
        "title": "Charging and cranking",
        "blurb": "Key-on rest, cranking sag, warm idle, then 2,000 rpm.",
        "phases": (
            {"id": "resting", "prompt": "Key on, engine off. Record a few seconds of resting voltage."},
            {"id": "cranking", "prompt": "Crank the engine. The lowest voltage during the crank is kept."},
            {"id": "idle", "prompt": "Engine running at warm idle. Record charging voltage."},
            {"id": "raised", "prompt": "Hold about 2,000 rpm and record charging voltage."},
        ),
    },
    {
        "id": "thermostat",
        "title": "Thermostat and warmup",
        "blurb": "Watch coolant from a cold start through a cruise.",
        "phases": (
            {"id": "drive", "prompt": "Start recording, drive until the engine is warm and has cruised, then press Phase done."},
        ),
    },
)


class GuidedTests:
    """Small procedure window. ``sample`` returns a snapshot dict; ``save`` stores a journal row."""

    def __init__(self, root: tk.Misc, sample, save, system: str = "us", connected=None):
        self.sample = sample
        self.save = save
        self.system = system or "us"
        self.connected = connected or (lambda: True)
        self.procedure = PROCEDURES[0]
        self.phase_index = 0
        self.recording = False
        self.samples: list[dict] = []
        self.result: dict | None = None
        self.window = tk.Toplevel(root)
        self.window.title("Guided tests")
        self.window.configure(bg=BG)
        self.window.geometry("640x520")
        self.window.transient(root)
        self._build()
        self.window.after(500, self._tick)

    def _build(self) -> None:
        tk.Label(self.window, text="GUIDED TESTS", bg=BG, fg=MUTED, font=(FONT, 9, "bold")).pack(anchor="w", padx=16, pady=(12, 4))
        picks = tk.Frame(self.window, bg=BG)
        picks.pack(fill="x", padx=16)
        self.choice = tk.StringVar(value=PROCEDURES[0]["id"])
        for item in PROCEDURES:
            tk.Radiobutton(
                picks, text=item["title"], variable=self.choice, value=item["id"], command=self._pick,
                bg=BG, fg=TEXT, selectcolor=CARD, activebackground=BG, activeforeground=TEXT,
                font=(FONT, 10), anchor="w",
            ).pack(anchor="w")
        self.blurb = tk.Label(self.window, text="", bg=BG, fg=MUTED, font=(FONT, 10), wraplength=600, justify="left")
        self.blurb.pack(anchor="w", padx=16, pady=(4, 0))
        self.prompt = tk.Label(self.window, text="", bg=BG, fg=TEXT, font=(FONT, 11), wraplength=600, justify="left")
        self.prompt.pack(anchor="w", padx=16, pady=(8, 4))
        self.live = tk.Label(self.window, text="", bg=CARD, fg=TEXT, font=(MONO, 10), anchor="w", justify="left", padx=10, pady=8)
        self.live.pack(fill="x", padx=16, pady=(0, 8))
        buttons = tk.Frame(self.window, bg=BG)
        buttons.pack(fill="x", padx=16)
        self.record_button = tk.Button(
            buttons, text="Record this phase", command=self._toggle, bg=ACCENT, fg="#0e141b",
            activebackground="#8cbcff", bd=0, padx=12, pady=6, font=(FONT, 10, "bold"),
        )
        self.record_button.pack(side="left")
        self.score_button = tk.Button(
            buttons, text="Score", command=self._score, bg="#243044", fg=TEXT,
            activebackground="#34506f", bd=0, padx=12, pady=6, font=(FONT, 10), state="disabled",
        )
        self.score_button.pack(side="left", padx=8)
        self.save_button = tk.Button(
            buttons, text="Save to journal", command=self._save, bg="#243044", fg=TEXT,
            activebackground="#34506f", bd=0, padx=12, pady=6, font=(FONT, 10), state="disabled",
        )
        self.save_button.pack(side="left")
        self.verdict = tk.Label(self.window, text="", bg=BG, fg=TEXT, font=(FONT, 14, "bold"), anchor="w")
        self.verdict.pack(fill="x", padx=16, pady=(10, 0))
        self.detail = tk.Text(
            self.window, height=8, bg=CARD, fg=TEXT, insertbackground=TEXT, bd=0, font=(FONT, 10),
            wrap="word", highlightthickness=1, highlightbackground=TRACK, padx=10, pady=8,
        )
        self.detail.pack(fill="both", expand=True, padx=16, pady=(6, 14))
        self._pick()

    def _pick(self) -> None:
        chosen = self.choice.get()
        self.procedure = next(item for item in PROCEDURES if item["id"] == chosen)
        self.phase_index = 0
        self.recording = False
        self.samples = []
        self.result = None
        self.score_button.configure(state="disabled")
        self.save_button.configure(state="disabled")
        self.verdict.configure(text="", fg=TEXT)
        self.blurb.configure(text=self.procedure["blurb"])
        self._show_phase()
        self._set_detail("Follow the step, then score. Save writes the result into this vehicle's journal.")

    def _show_phase(self) -> None:
        phases = self.procedure["phases"]
        if self.phase_index >= len(phases):
            self.prompt.configure(text="All steps are recorded. Press Score.")
            self.record_button.configure(text="Record this phase", state="disabled")
            return
        phase = phases[self.phase_index]
        self.prompt.configure(text=f"Step {self.phase_index + 1} of {len(phases)}. {phase['prompt']}")
        self.record_button.configure(text="Record this phase", state="normal", bg=ACCENT, fg="#0e141b")

    def _toggle(self) -> None:
        if self.phase_index >= len(self.procedure["phases"]):
            return
        if not self.recording:
            self.recording = True
            self.record_button.configure(text="Phase done", bg="#1d6b45", fg=TEXT)
            return
        self.recording = False
        self.phase_index += 1
        self.score_button.configure(state="normal")
        self._show_phase()

    def _tick(self) -> None:
        if not self.window.winfo_exists():
            return
        try:
            current = self.sample() or {}
        except Exception:
            current = {}
        if self.recording and self.phase_index < len(self.procedure["phases"]):
            phase = self.procedure["phases"][self.phase_index]["id"]
            sample = dict(current)
            sample["phase"] = phase
            sample["t"] = time.monotonic()
            self.samples.append(sample)
        link = "live" if self.connected() else "not connected"
        rpm = current.get("rpm")
        trim = current.get("total")
        volts = current.get("voltage")
        coolant = current.get("coolant")
        self.live.configure(
            text=(
                f"{link}   samples {len(self.samples)}\n"
                f"rpm {self._num(rpm)}   trim {self._num(trim, True)}%   "
                f"volts {self._num(volts)}   coolant {self._num(coolant)}"
            )
        )
        self.window.after(500, self._tick)

    def _score(self) -> None:
        if self.recording:
            self._toggle()
        chosen = self.procedure["id"]
        if chosen == "vacuum":
            self.result = score_vacuum(self.samples)
        elif chosen == "charging":
            self.result = score_charging(self.samples)
        else:
            self.result = score_thermostat(self.samples, self.system)
        color = OK if self.result["verdict"] == "Pass" else WARN if self.result["verdict"] == "Incomplete" else BAD
        self.verdict.configure(text=self.result["verdict"], fg=color)
        self._set_detail(self.result["summary"])
        self.save_button.configure(state="normal")

    def _save(self) -> None:
        if not self.result:
            return
        self.save(journal_fields(self.result))
        self.save_button.configure(state="disabled")
        self._set_detail(self.result["summary"] + "\n\nSaved to the journal.")

    def _set_detail(self, text: str) -> None:
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)

    @staticmethod
    def _num(value, signed: bool = False) -> str:
        if value is None:
            return "--"
        if signed:
            return f"{value:+.1f}"
        return f"{value:.1f}"
