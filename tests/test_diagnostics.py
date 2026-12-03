"""Code history, repair journal, log comparison, guided tests, DTC detail, chimes, and copy summary."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.alerts import AlertChime, live_alert_keys, play_tone
from obd.dtcs import detail, explain, format_detail
from obd.guided import journal_fields, score_charging, score_thermostat, score_vacuum
from obd.history import (
    append_entry,
    attach_freeze,
    code_counts,
    filter_entries,
    format_entry,
    history_path,
    load,
    make_entry,
    record_clear,
    seen_label,
)
from obd.journal import add_entry, build_timeline, delete_entry, journal_path, load as load_journal, recent, update_entry
from obd.logbook import compare_logs, format_comparison
from obd.report import build_report
from obd.summary import format_summary


def _hit(code: str, meaning: str = "") -> dict:
    return {"code": code, "description": meaning or code, "category": "test", "ecu": "7E8"}


def _codes(*stored: str, pending: tuple[str, ...] = ()) -> dict:
    return {
        "mil": {"on": bool(stored), "count": len(stored)},
        "stored": [_hit(code) for code in stored],
        "pending": [_hit(code) for code in pending],
        "permanent": [],
    }


class HistoryTests(unittest.TestCase):
    def test_scan_roundtrip_filter_and_recurrence(self) -> None:
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "history.json")
        vehicle = {"id": "liberty", "name": "Jeep Liberty", "vin": "1C4PJMAK0CW123456"}
        other = {"id": "audi", "name": "Audi A4", "vin": "WAUZZZ8E55A123456"}
        first = append_entry(make_entry(
            event="scan", vehicle=vehicle, protocol="ISO 15765-4 CAN", codes=_codes("P0456", "P0171"),
            freeze_code="P0456", freeze=[{"pid": "0C", "label": "Engine speed", "text": "800 rpm", "number": 800}],
            latest={"A6": type("R", (), {"text": "84210 mi"})(), "1F": type("R", (), {"text": "360 s"})()},
            timestamp="2026-06-01T09:00:00",
        ), path)
        append_entry(make_entry(
            event="scan", vehicle=vehicle, protocol="ISO 15765-4 CAN", codes=_codes("P0171"),
            timestamp="2026-06-02T09:00:00",
        ), path)
        append_entry(make_entry(
            event="scan", vehicle=other, protocol="ISO 15765-4 CAN", codes=_codes("P0300"),
            timestamp="2026-06-03T09:00:00",
        ), path)
        stored = load(path)["entries"]
        self.assertEqual(len(stored), 3)
        self.assertEqual(stored[0]["odometer"], "84210 mi")
        self.assertEqual(stored[0]["runtime"], "360 s")
        self.assertEqual(stored[0]["freeze"][0]["text"], "800 rpm")
        liberty = filter_entries(stored, "liberty", "Jeep Liberty")
        self.assertEqual(len(liberty), 2)
        counts = code_counts(stored, "liberty")
        self.assertEqual(counts["P0171"], 2)
        self.assertEqual(counts["P0456"], 1)
        self.assertNotIn("P0300", counts)
        self.assertEqual(seen_label(counts["P0171"]), "seen 2x")
        self.assertEqual(seen_label(1), "")
        text = format_entry(stored[0])
        self.assertIn("P0456", text)
        self.assertIn("800 rpm", text)
        self.assertIn("84210 mi", text)
        self.assertTrue(history_path().endswith("history.json"))

    def test_pre_clear_is_on_disk_before_the_reset_runs(self) -> None:
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "history.json")
        vehicle = {"id": "liberty", "name": "Jeep Liberty"}
        before = make_entry(
            event="scan", vehicle=vehicle, vin="1C4", protocol="CAN",
            codes=_codes("P0456"), freeze_code="P0456",
            freeze=[{"label": "Coolant", "text": "190 F", "pid": "05", "number": 190}],
            timestamp="2026-06-01T10:00:00",
        )
        seen = {}

        def clear():
            saved = load(path)["entries"]
            seen["events"] = [item["event"] for item in saved]
            seen["code"] = saved[-1]["stored"][0]["code"]
            seen["freeze"] = saved[-1]["freeze_code"]
            return make_entry(
                event="scan", vehicle=vehicle, vin="1C4", protocol="CAN", codes=_codes(),
                timestamp="2026-06-01T10:00:01",
            )

        _pre, done = record_clear(before, clear, path)
        self.assertEqual(seen["events"], ["pre-clear"])
        self.assertEqual(seen["code"], "P0456")
        self.assertEqual(seen["freeze"], "P0456")
        self.assertEqual([item["event"] for item in load(path)["entries"]], ["pre-clear", "cleared"])
        self.assertEqual(done["stored"], [])
        self.assertEqual(code_counts(load(path)["entries"])["P0456"], 1)

    def test_freeze_attaches_only_to_a_recent_scan(self) -> None:
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "history.json")
        stamp = "2026-06-01T12:00:00"
        moment = time.mktime(time.strptime(stamp, "%Y-%m-%dT%H:%M:%S"))
        append_entry(make_entry(
            event="scan", vehicle={"id": "liberty", "name": "Jeep Liberty"}, codes=_codes("P0456"),
            timestamp=stamp,
        ), path)
        self.assertTrue(attach_freeze(
            "liberty", "P0456",
            [{"pid": "0C", "label": "Engine speed", "text": "900 rpm", "number": 900}],
            path, now=moment + 20,
        ))
        saved = load(path)["entries"][0]
        self.assertEqual(saved["freeze_code"], "P0456")
        self.assertEqual(saved["freeze"][0]["text"], "900 rpm")
        self.assertFalse(attach_freeze("liberty", "P0456", [{"label": "Coolant", "text": "1"}], path, now=moment + 30))


class JournalTests(unittest.TestCase):
    def test_edit_delete_and_timeline_show_which_codes_stopped(self) -> None:
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "journal.json")
        vehicle = {"id": "audi", "name": "Audi A4"}
        added = add_entry(
            {"date": "2026-05-01", "mileage": "120000", "title": "Replaced PCV valve", "notes": "Oil in the intake."},
            vehicle, path,
        )
        self.assertEqual(added["timestamp"], "2026-05-01T12:00:00")
        changed = update_entry(added["id"], {
            "date": "2026-05-01", "mileage": "120100", "title": "Replaced PCV valve", "notes": "Rechecked idle.",
        }, vehicle, path)
        self.assertIsNotNone(changed)
        self.assertEqual(changed["timestamp"], added["timestamp"])
        self.assertEqual(changed["mileage"], "120100")
        self.assertEqual(len(load_journal(path)["entries"]), 1)
        self.assertTrue(delete_entry(added["id"], path))
        self.assertFalse(delete_entry(added["id"], path))
        self.assertEqual(load_journal(path)["entries"], [])
        self.assertTrue(journal_path().endswith("journal.json"))

        with self.assertRaises(ValueError):
            add_entry({"date": "2026-05-02", "title": "  "}, vehicle, path)

        repair = add_entry(
            {"date": "2026-06-01", "title": "Replaced HPFP and cam follower", "notes": "Follower was scored."},
            vehicle, path,
        )
        history = [
            make_entry(event="scan", vehicle=vehicle, codes=_codes("P0087"), timestamp="2026-06-01T09:00:00"),
            make_entry(event="pre-clear", vehicle=vehicle, codes=_codes("P0087"), timestamp="2026-06-01T09:05:00"),
            make_entry(event="scan", vehicle=vehicle, codes=_codes(), timestamp="2026-06-02T09:00:00"),
            make_entry(event="scan", vehicle={"id": "other", "name": "Other"}, codes=_codes("P0300"), timestamp="2026-06-02T10:00:00"),
        ]
        # The repair timestamp is midday on the 1st, between the morning scan and the next day's scan.
        items = build_timeline(history, [repair], "audi", "Audi A4")
        kinds = [item["kind"] for item in items]
        self.assertEqual(kinds, ["scan", "pre-clear", "repair", "scan"])
        self.assertNotIn("P0300", " ".join(item["title"] for item in items))
        repair_row = next(item for item in items if item["kind"] == "repair")
        self.assertIn("stopped P0087", repair_row["change"])
        self.assertIn("Follower was scored.", repair_row["detail"])
        recent_rows = recent("audi", limit=1, path=path)
        self.assertEqual(recent_rows[0]["title"], "Replaced HPFP and cam follower")


class CompareTests(unittest.TestCase):
    def _drive(self, idle_trim: float, cruise_trim: float, rail_idle: float, rail_load: float, volts: list[float], coolant: list[float]) -> tuple[list[str], list[dict]]:
        fields = [
            "time_s", "Coolant (F)", "Vehicle speed (mph)", "Engine speed (rpm)", "Engine load (%)",
            "Short trim, bank 1 (%)", "Long trim, bank 1 (%)", "Total fuel trim, bank 1 (%)",
            "Fuel rail pressure (psi)", "Battery (V)",
        ]
        rows = []
        for index, temp in enumerate(coolant):
            rows.append({
                "time_s": str(index * 30),
                "Coolant (F)": str(temp),
                "Vehicle speed (mph)": "0",
                "Engine speed (rpm)": "800",
                "Engine load (%)": "15",
                "Short trim, bank 1 (%)": str(idle_trim - 4),
                "Long trim, bank 1 (%)": "4",
                "Total fuel trim, bank 1 (%)": str(idle_trim),
                "Fuel rail pressure (psi)": str(rail_idle),
                "Battery (V)": str(volts[index % len(volts)]),
            })
        start = len(rows)
        for index in range(6):
            rows.append({
                "time_s": str((start + index) * 30),
                "Coolant (F)": "195",
                "Vehicle speed (mph)": "45",
                "Engine speed (rpm)": "2200",
                "Engine load (%)": "55",
                "Short trim, bank 1 (%)": str(cruise_trim - 2),
                "Long trim, bank 1 (%)": "2",
                "Total fuel trim, bank 1 (%)": str(cruise_trim),
                "Fuel rail pressure (psi)": str(rail_load),
                "Battery (V)": str(volts[index % len(volts)]),
            })
        return fields, rows

    def test_before_and_after_deltas(self) -> None:
        warm = [160, 175, 180, 185, 190, 194]
        before_fields, before_rows = self._drive(16, 2, 500, 1400, [14.2], warm)
        after_fields, after_rows = self._drive(4, 1, 560, 1500, [13.4, 14.2, 14.8], warm)
        result = compare_logs(before_rows, before_fields, after_rows, after_fields)
        by_name = {row["metric"]: row for row in result["rows"]}
        self.assertEqual(by_name["Warm idle total fuel trim, median"]["before"], "+16.0")
        self.assertEqual(by_name["Warm idle total fuel trim, median"]["after"], "+4.0")
        self.assertEqual(by_name["Warm idle total fuel trim, median"]["delta"], "-12.0")
        self.assertEqual(by_name["Warm idle STFT, median"]["before"], "+12.0")
        self.assertIn("Cruise / load fuel trim, median", by_name)
        self.assertEqual(by_name["Fuel rail pressure, idle, median"]["before"], "500.0")
        self.assertEqual(by_name["Fuel rail pressure, load, median"]["after"], "1500.0")
        self.assertEqual(by_name["Fuel rail pressure, load, median"]["delta"], "+100.0")
        self.assertEqual(by_name["Battery / charging voltage, min"]["after"], "13.40")
        self.assertEqual(by_name["Battery / charging voltage, max"]["after"], "14.80")
        self.assertEqual(by_name["Coolant max"]["before"], "195")
        self.assertIn("vacuum-leak", by_name["Health checks"]["delta"])
        self.assertIn("none", by_name["Health checks"]["after"])
        text = format_comparison(result)
        self.assertIn("Warm idle total fuel trim, median", text)
        self.assertNotIn("Oil temperature", text)

    def test_missing_channel_is_omitted(self) -> None:
        fields = ["time_s", "Coolant (F)", "Engine speed (rpm)"]
        rows = [{"time_s": "0", "Coolant (F)": "190", "Engine speed (rpm)": "800"}]
        result = compare_logs(rows, fields, rows, fields)
        names = [row["metric"] for row in result["rows"]]
        self.assertIn("Duration", names)
        self.assertIn("Coolant max", names)
        self.assertNotIn("Warm idle STFT, median", names)
        self.assertNotIn("Battery / charging voltage, median", names)


class GuidedTests(unittest.TestCase):
    def test_vacuum_scores(self) -> None:
        leak = score_vacuum([{"rpm": 750, "total": 18}] * 6 + [{"rpm": 2500, "stft": 2, "ltft": 1}] * 5)
        self.assertEqual(leak["verdict"], "Suspected Vacuum Leak")
        self.assertIn("+18.0%", leak["summary"])
        load = score_vacuum([{"rpm": 800, "total": 2}] * 6 + [{"rpm": 2600, "total": 14}] * 5)
        self.assertEqual(load["verdict"], "High Load Trim")
        passed = score_vacuum([{"rpm": 800, "total": 3}] * 5 + [{"rpm": 2500, "total": 4}] * 4)
        self.assertEqual(passed["verdict"], "Pass")
        early = score_vacuum([{"rpm": 800, "total": 20}] * 2)
        self.assertEqual(early["verdict"], "Incomplete")

    def test_charging_scores(self) -> None:
        weak = score_charging([
            {"phase": "resting", "voltage": 12.4},
            {"phase": "cranking", "voltage": 10.8},
            {"phase": "cranking", "voltage": 9.2},
            {"phase": "idle", "voltage": 14.2},
        ])
        self.assertEqual(weak["verdict"], "Weak battery")
        self.assertAlmostEqual(weak["crank_min"], 9.2)
        alt = score_charging([{"phase": "cranking", "voltage": 10.5}, {"phase": "idle", "voltage": 12.8}, {"phase": "raised", "voltage": 13.0}])
        self.assertIn("Weak alternator", alt["verdict"])
        over = score_charging([{"phase": "idle", "voltage": 14.4}, {"phase": "raised", "voltage": 15.6}])
        self.assertEqual(over["verdict"], "Overcharging")
        good = score_charging([{"phase": "cranking", "voltage": 10.4}, {"phase": "idle", "voltage": 14.1}, {"phase": "raised", "voltage": 14.4}])
        self.assertEqual(good["verdict"], "Pass")
        self.assertEqual(score_charging([{"phase": "resting", "voltage": 12.6}])["verdict"], "Incomplete")

    def test_thermostat_scores(self) -> None:
        cold = score_thermostat(
            [{"coolant": temp, "speed": 30} for temp in (70, 90, 120, 150)],
            "us",
        )
        self.assertEqual(cold["verdict"], "Below operating range")
        stable = score_thermostat(
            [
                {"coolant": 160, "speed": 0},
                {"coolant": 190, "speed": 10},
                {"coolant": 198, "speed": 40},
                {"coolant": 196, "speed": 45},
            ],
            "us",
        )
        self.assertEqual(stable["verdict"], "Pass")
        dropped = score_thermostat(
            [
                {"coolant": 150, "speed": 0},
                {"coolant": 200, "speed": 20},
                {"coolant": 198, "speed": 30},
                {"coolant": 170, "speed": 45},
            ],
            "us",
        )
        self.assertEqual(dropped["verdict"], "Dropped while cruising")
        metric = score_thermostat(
            [{"coolant": temp, "speed": 50} for temp in (20, 50, 70, 80)],
            "metric",
        )
        self.assertEqual(metric["verdict"], "Below operating range")
        self.assertIn("85", metric["summary"])
        saved = journal_fields(stable, "2026-06-01")
        self.assertIn("Pass", saved["title"])
        self.assertEqual(saved["date"], "2026-06-01")


class DtcTests(unittest.TestCase):
    def test_catalog_and_group_fallback(self) -> None:
        lean = detail("P0171")
        self.assertEqual(lean["source"], "catalog")
        self.assertIn("lean", lean["explanation"].lower())
        self.assertTrue(any("vacuum" in cause.lower() for cause in lean["causes"]))
        self.assertTrue(lean["checks"])
        self.assertIn("cylinder 4", detail("P0304")["explanation"])
        self.assertIn("cylinder", detail("P0300")["explanation"].lower())
        self.assertIn("pressure", detail("P0087")["explanation"].lower())
        self.assertEqual(detail("P0192")["source"], "catalog")
        self.assertIn("idle", detail("P0507")["explanation"].lower())
        self.assertIn("slow", detail("P0133")["explanation"].lower())
        self.assertIn("bank 1 sensor 1", detail("P0133")["explanation"])
        self.assertIn("heater", detail("P0167")["explanation"].lower())
        self.assertEqual(detail("P0420")["source"], "catalog")
        self.assertIn("catalyst", detail("P0430")["explanation"].lower())
        self.assertIn("cap", detail("P0456")["explanation"].lower())
        self.assertEqual(detail("P0440")["source"], "catalog")
        self.assertIn("airflow", detail("P0101")["explanation"].lower())
        self.assertIn("thermostat", detail("P0128")["explanation"].lower())
        self.assertIn("crankshaft", detail("P0335")["explanation"].lower())
        self.assertIn("camshaft", detail("P0340")["explanation"].lower())
        self.assertEqual(detail("U0100")["source"], "catalog")
        self.assertIn("communication", detail("U0100")["explanation"].lower())
        grouped = detail("P1999")
        self.assertEqual(grouped["source"], "group")
        self.assertIn("manufacturer", grouped["explanation"].lower())
        self.assertTrue(grouped["causes"] and grouped["checks"])
        speed = detail("P0550")
        self.assertEqual(speed["source"], "group")
        self.assertIn("idle", speed["explanation"].lower())
        network = detail("U0999")
        self.assertEqual(network["source"], "group")
        self.assertIn("network", network["explanation"].lower())
        rendered = format_detail(lean)
        self.assertIn("Common causes", rendered)
        self.assertIn("First checks", rendered)
        self.assertIn("- ", rendered)
        self.assertIn("SAE group", format_detail(grouped))
        self.assertTrue(explain("P0171").startswith("Fuel system too lean"))


class AlertTests(unittest.TestCase):
    def test_cooldown_is_per_condition_and_playback_cannot_crash(self) -> None:
        played: list[str] = []
        chime = AlertChime(cooldown=45, player=lambda: played.append("tone"))
        self.assertTrue(chime.notify("coolant", now=0))
        self.assertFalse(chime.notify("coolant", now=30))
        self.assertTrue(chime.notify("charging", now=30))
        self.assertFalse(chime.due("charging", now=74))
        self.assertTrue(chime.notify("coolant", now=45))
        self.assertEqual(played, ["tone", "tone", "tone"])
        self.assertEqual(play_tone(None), "silent")

        class Bell:
            def bell(self) -> None:
                played.append("bell")

        self.assertEqual(play_tone(Bell()), "bell")

        class Broken:
            def bell(self) -> None:
                raise RuntimeError("no display")

        self.assertEqual(play_tone(Broken()), "silent")
        chime.player = lambda: (_ for _ in ()).throw(RuntimeError("audio"))
        self.assertFalse(chime.notify("dropout", now=100))

    def test_only_critical_running_conditions_are_named(self) -> None:
        hot = live_alert_keys({"05": 250, "0C": 800}, "us")
        self.assertEqual(hot, ["coolant"])
        self.assertEqual(live_alert_keys({"05": 200, "0C": 800}, "us"), [])
        sag = live_alert_keys({"RV": 11.5, "0C": 900}, "us")
        self.assertEqual(sag, ["charging"])
        self.assertEqual(live_alert_keys({"RV": 10.5, "0C": 0}, "us"), [])
        self.assertEqual(live_alert_keys({"DT1": 22, "0C": 1800}, "us"), ["fuel-trim"])
        self.assertEqual(live_alert_keys({"06": -21, "0C": 900}, "us"), ["fuel-trim"])
        self.assertEqual(live_alert_keys({}, "us", recording=True, dropped=True), ["dropout"])
        self.assertEqual(live_alert_keys({}, "us", recording=False, dropped=True), [])


class SummaryTests(unittest.TestCase):
    def test_clipboard_text_includes_codes_repair_and_health(self) -> None:
        text = format_summary(
            vehicle_name="Audi A4",
            vin="WAUZZZ8E55A123456",
            protocol="ISO 15765-4 CAN 11/500",
            codes=_codes("P0171"),
            freeze_code="P0171",
            freeze=[{"label": "Engine speed", "text": "750 rpm"}],
            repair={"date": "2026-05-01", "title": "Replaced PCV valve", "mileage": "120000", "notes": "Oil in the intake."},
            drive={"duration": "12:00", "samples": 40, "idle_trim": 14.0, "cruise_trim": 2.5, "ranges": [{"name": "Coolant (F)", "min": 180, "max": 198}]},
            findings=[type("Finding", (), {"line": lambda self: "Unmetered air (0:00): idle trim high"})()],
        )
        self.assertIn("Audi A4", text)
        self.assertIn("WAUZZZ8E55A123456", text)
        self.assertIn("ISO 15765-4 CAN 11/500", text)
        self.assertIn("P0171", text)
        self.assertIn("750 rpm", text)
        self.assertIn("Replaced PCV valve", text)
        self.assertIn("120000", text)
        self.assertIn("+14.0%", text)
        self.assertIn("Unmetered air", text)
        self.assertTrue(text.endswith("\n"))

    def test_report_lists_recent_repairs(self) -> None:
        context = {
            "vehicle": {"name": "Audi A4", "vin": "WAUZZZ8E55A123456"},
            "codes": _codes(),
            "repairs": [{"date": "2026-05-01", "title": "Oil change", "mileage": "121000", "notes": "5W-40"}],
        }
        markdown, page = build_report(context)
        self.assertIn("Oil change", markdown)
        self.assertIn("5W-40", markdown)
        self.assertIn("Recent repairs", markdown)
        self.assertIn("Oil change", page)

    def test_gitignore_keeps_local_history_off_the_repo(self) -> None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".gitignore"), encoding="utf-8") as handle:
            ignored = handle.read()
        self.assertIn("history.json", ignored)
        self.assertIn("journal.json", ignored)


if __name__ == "__main__":
    unittest.main()
