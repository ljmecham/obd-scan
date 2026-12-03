"""Speed check, markers, derived channels, tiers, garage match, health, reports, packs, charts."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.chart import axis_fraction, event_marks, pan_window, window_stats, zoom_window
from obd.derived import (
    alert_level,
    derive,
    fuel_economy,
    volumetric_efficiency,
)
from obd.garage import adopt_vehicle, apply_identity, match_vehicle, pid_fingerprint
from obd.health import analyze
from obd.link import Link, Reading
from obd.logbook import DriveLog, load_csv
from obd.packs import eval_formula, load_packs, pack_by_id, response_payload
from obd.ports import identity_from_text, scan_adapters
from obd.report import build_report, drive_summary, write_report
from obd.speed import recommend
from obd.tiers import TierScheduler, carry_forward, classify


class MemPort:
    def __init__(self, answer):
        self.answer = answer
        self.commands: list[str] = []
        self._rx = bytearray()
        self.baudrate = 115200

    def reset_input_buffer(self) -> None:
        self._rx.clear()

    def write(self, data: bytes) -> int:
        text = data.decode("ascii", "replace").strip().upper()
        self.commands.append(text)
        reply = self.answer(text) if text else ""
        self._rx.extend((reply + "\r>").encode("ascii"))
        return len(data)

    def read(self, size: int = 1) -> bytes:
        if not self._rx:
            return b""
        take = max(1, size)
        chunk = bytes(self._rx[:take])
        del self._rx[:take]
        return chunk

    @property
    def in_waiting(self) -> int:
        return len(self._rx)

    def close(self) -> None:
        return None


def _reading(pid: str, number: float, label: str = "") -> Reading:
    return Reading(pid, label or pid, f"{number}", number, 0, 1)


class SpeedTests(unittest.TestCase):
    def test_recommendation_uses_headroom_and_the_named_presets(self) -> None:
        fast = recommend(0.2, latency_ms=40, fast_count=8, request_count=4)
        self.assertEqual(fast.code, "2")
        self.assertEqual(fast.label, "2 Hz (0.5 s)")
        self.assertAlmostEqual(fast.pids_per_second, 40.0)
        self.assertEqual(recommend(0.6).code, "1")
        self.assertEqual(recommend(0.6).label, "1 Hz (1.0 s)")
        self.assertEqual(recommend(1.2).code, "0.5")
        self.assertEqual(recommend(1.2).label, "0.5 Hz (2.0 s)")
        slow = recommend(2.5, latency_ms=180, fast_count=6, request_count=5)
        self.assertEqual(slow.label, "Every sweep")
        self.assertEqual(slow.code, "sweep")
        self.assertEqual(slow.latency_ms, 180)

    def test_a_scripted_bus_reports_latency_and_a_fast_sweep(self) -> None:
        def answer(cmd: str) -> str:
            if cmd == "010C":
                return "7E8 04 41 0C 0C 9C"
            if cmd == "010D":
                return "7E8 03 41 0D 00"
            if cmd == "0105":
                return "7E8 03 41 05 5A"
            return "NO DATA"

        link = Link()
        link.ser = MemPort(answer)
        link.is_can = True
        link.facts.supported = {"0C", "0D", "05"}
        result = link.measure_speed(["0C", "0D", "05", "DT1"], "metric", dwell=0)
        self.assertGreaterEqual(result["request_count"], 3)
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertIn("sweep_s", result)
        self.assertEqual(result["fast_count"], 2)
        self.assertIn(result["code"], {"2", "1", "0.5", "sweep"})
        commands = [cmd for cmd in link.ser.commands if cmd.startswith("01")]
        self.assertIn("010C", commands)
        self.assertIn("010D", commands)
        self.assertNotIn("0105", commands)


class MarkerTests(unittest.TestCase):
    def test_events_land_on_the_sample_row_and_on_the_chart(self) -> None:
        folder = tempfile.mkdtemp()
        drive = DriveLog("Sonoma", "us", ["0C", "05"], directory=folder)
        drive.mark("Idle")
        drive.mark("Hot crank")
        drive.add([_reading("0C", 180), _reading("05", 70)])
        drive.add([_reading("0C", 800), _reading("05", 190)])
        drive.mark("WOT")
        drive.add([_reading("0C", 3200), _reading("05", 195)])
        _fields, rows = load_csv(drive.close())
        self.assertEqual(rows[0]["Event"], "Idle; Hot crank")
        self.assertEqual(rows[1]["Event"], "")
        self.assertEqual(rows[2]["Event"], "WOT")
        self.assertEqual(event_marks(rows), [(float(rows[0]["time_s"]), "Idle; Hot crank"), (float(rows[2]["time_s"]), "WOT")])
        self._chart_has_marker(drive.path)

    def _chart_has_marker(self, path: str) -> None:
        try:
            import tkinter as tk
            from obd.chart import ChartPage
        except Exception:
            self.skipTest("tkinter is not available")
        root = tk.Tk()
        try:
            root.geometry("1000x700+0+0")
            frame = tk.Frame(root)
            frame.pack(fill="both", expand=True)
            page = ChartPage(frame, lambda parent, text, command: tk.Button(parent, text=text, command=command))
            page.load(path)
            root.update()
            texts = [
                page.plot.itemcget(item, "text")
                for item in page.plot.find_all()
                if page.plot.type(item) == "text"
            ]
            self.assertTrue(any("Idle" in text or "Hot crank" in text for text in texts), texts)
        except tk.TclError as exc:
            self.skipTest(str(exc))
        finally:
            root.destroy()


class DerivedTests(unittest.TestCase):
    def test_total_trim_and_exact_boost(self) -> None:
        readings = {
            "06": _reading("06", 8),
            "07": _reading("07", 6),
            "08": _reading("08", -3),
            "09": _reading("09", -2),
            "0B": _reading("0B", 120),
            "33": _reading("33", 100),
        }
        made = {item.pid: item for item in derive(readings, "metric", supported={"0B", "33", "06", "07", "08", "09"})}
        self.assertAlmostEqual(made["DT1"].number, 14)
        self.assertAlmostEqual(made["DT2"].number, -5)
        self.assertAlmostEqual(made["DBO"].number, 20)
        self.assertEqual(made["DBO"].label, "Boost / Vacuum")
        self.assertEqual(alert_level("DT1", 14, "metric"), "warn")
        self.assertEqual(alert_level("DT1", 22, "metric"), "alert")
        self.assertEqual(alert_level("DT1", 4, "metric"), "")

    def test_standard_baro_is_labeled_and_skipped_when_33_exists(self) -> None:
        only_map = derive({"0B": _reading("0B", 90)}, "metric", supported={"0B"})
        boost = next(item for item in only_map if item.pid == "DBO")
        self.assertAlmostEqual(boost.number, 90 - 101.3, places=2)
        self.assertIn("std baro", boost.label)
        waiting = derive({"0B": _reading("0B", 90)}, "metric", supported={"0B", "33"})
        self.assertFalse(any(item.pid == "DBO" for item in waiting))

    def test_volumetric_efficiency_and_fuel_economy(self) -> None:
        ve = volumetric_efficiency(39.615, 2000, 20, 100, 2.0)
        self.assertAlmostEqual(ve, 100.0, delta=0.2)
        self.assertIsNone(volumetric_efficiency(10, 100, 20, 100, 2.0))
        economy = fuel_economy(100, 5)
        self.assertIsNotNone(economy)
        _mpg, per_100 = economy
        self.assertAlmostEqual(per_100, 5.0)
        self.assertIsNone(fuel_economy(0, 5))
        from_load = derive(
            {"04": _reading("04", 37), "0C": _reading("0C", 800)},
            "metric",
            displacement_l=None,
            supported={"04", "0C"},
        )
        ve_reading = next(item for item in from_load if item.pid == "DVE")
        self.assertAlmostEqual(ve_reading.number, 37)
        self.assertIn("load", ve_reading.label)
        economy_reading = derive(
            {"0D": _reading("0D", 100), "5E": _reading("5E", 5)},
            "metric",
            supported={"0D", "5E"},
        )
        fuel = next(item for item in economy_reading if item.pid == "DFE")
        self.assertAlmostEqual(fuel.number, 5.0, places=2)
        self.assertIn("L/100km", fuel.text)
        us = derive(
            {"0D": _reading("0D", 62.1371), "5E": _reading("5E", 5 / 3.785411784)},
            "us",
            supported={"0D", "5E"},
        )
        mpg = next(item for item in us if item.pid == "DFE")
        self.assertAlmostEqual(mpg.number, 47.0, delta=0.2)
        self.assertIn("mpg", mpg.text)

    def test_coolant_and_running_voltage_thresholds(self) -> None:
        self.assertEqual(alert_level("05", 221, "us"), "warn")
        self.assertEqual(alert_level("05", 106, "metric"), "warn")
        self.assertEqual(alert_level("05", 250, "us"), "alert")
        self.assertEqual(alert_level("RV", 12.8, "us", rpm=900), "warn")
        self.assertEqual(alert_level("RV", 15.6, "us", rpm=900), "warn")
        self.assertEqual(alert_level("42", 11.4, "us", rpm=900), "alert")
        self.assertEqual(alert_level("RV", 12.6, "us", rpm=0), "")


class TierTests(unittest.TestCase):
    def test_fast_channels_are_every_cycle_and_slow_values_carry_forward(self) -> None:
        self.assertEqual(classify("0C", "0C"), "fast")
        self.assertEqual(classify("14.T", "14"), "fast")
        self.assertEqual(classify("22", "22"), "fast")
        self.assertEqual(classify("05", "05"), "slow")
        self.assertEqual(classify("RV", "RV"), "slow")
        self.assertEqual(classify("33", "33"), "slow")
        self.assertEqual(classify("5C", "5C"), "slow")
        scheduler = TierScheduler(slow_seconds=8)
        items = [("0C", "0C"), ("05", "05"), ("0D", "0D"), ("42", "42"), ("RV", "RV")]
        first, slow, include = scheduler.due(items, 0)
        self.assertTrue(include)
        self.assertEqual(first, ["0C", "0D", "05", "42", "RV"])
        second, _slow, include = scheduler.due(items, 1)
        self.assertFalse(include)
        self.assertEqual(second, ["0C", "0D"])
        third, _slow, include = scheduler.due(items, 9)
        self.assertTrue(include)
        self.assertIn("05", third)
        held = {}
        fresh = [_reading("0C", 800), _reading("05", 90), _reading("RV", 14.2)]
        merged = carry_forward(fresh, held, slow)
        self.assertEqual([item.pid for item in merged], ["0C", "05", "RV"])
        later = carry_forward([_reading("0C", 2100)], held, slow)
        by_pid = {item.pid: item.number for item in later}
        self.assertEqual(by_pid["0C"], 2100)
        self.assertEqual(by_pid["05"], 90)
        self.assertEqual(by_pid["RV"], 14.2)
        folder = tempfile.mkdtemp()
        drive = DriveLog("Truck", "metric", ["0C", "05", "RV"], directory=folder)
        drive.add(merged)
        drive.add(later)
        _fields, rows = load_csv(drive.close())
        self.assertEqual(rows[1]["Coolant (C)"], "90")
        self.assertEqual(rows[1]["Engine speed (rpm)"], "2100")
        self.assertEqual(rows[1]["Battery (V)"], "14.2")


class GarageMatchTests(unittest.TestCase):
    def _data(self) -> dict:
        sonoma_pids = {"0C", "05", "0D", "11"}
        return {
            "active": "liberty",
            "vehicles": [
                {"id": "liberty", "name": "Jeep Liberty", "vin": "1C4PJMAK1CW123456", "fingerprint": "", "dashboard": ["0C"]},
                {"id": "sonoma", "name": "GMC Sonoma", "vin": "", "fingerprint": pid_fingerprint("2", sonoma_pids), "dashboard": ["05"]},
                {"id": "audi", "name": "Audi A4", "vin": "WAUZZZ8E55A123456", "fingerprint": "", "dashboard": ["0D"]},
            ],
        }

    def test_vin_match_switches_and_a_fingerprint_does_not_overwrite_another_car(self) -> None:
        data = self._data()
        self.assertEqual(match_vehicle(data, vin="wauzzz8e55a123456"), "audi")
        vehicle, note = adopt_vehicle(data, "WAUZZZ8E55A123456", "6", {"0C", "0D"})
        self.assertEqual(note, "switched")
        self.assertEqual(data["active"], "audi")
        self.assertEqual(vehicle["dashboard"], ["0D"])
        self.assertEqual(data["vehicles"][0]["dashboard"], ["0C"])
        data["active"] = "liberty"
        sonoma, note = adopt_vehicle(data, "", "2", {"0C", "05", "0D", "11"})
        self.assertEqual(sonoma["id"], "sonoma")
        self.assertEqual(note, "switched")
        self.assertEqual(data["vehicles"][0]["vin"], "1C4PJMAK1CW123456")
        self.assertEqual(data["vehicles"][0]["dashboard"], ["0C"])
        fingerprint = pid_fingerprint("2", {"0C", "05", "0D", "11"})
        ambiguous = {
            "active": "a",
            "vehicles": [
                {"id": "a", "vin": "", "fingerprint": fingerprint},
                {"id": "b", "vin": "", "fingerprint": fingerprint},
            ],
        }
        self.assertEqual(match_vehicle(ambiguous, protocol_id="2", supported={"11", "0C", "05", "0D"}), "")
        conflict = apply_identity(data["vehicles"][0], "", "2", {"0C", "05"})
        self.assertEqual(conflict, "")
        self.assertFalse(data["vehicles"][0]["fingerprint"])
        other = {"vin": "", "fingerprint": pid_fingerprint("6", {"0C"})}
        self.assertEqual(apply_identity(other, "", "2", {"05", "0C"}), "fingerprint-mismatch")
        self.assertEqual(other["fingerprint"], pid_fingerprint("6", {"0C"}))


class HealthTests(unittest.TestCase):
    def _row(self, second: float, **values) -> dict:
        row = {"time_s": str(second), "iso": "2026-01-01T00:00:00", "Event": ""}
        row.update({key: str(value) for key, value in values.items()})
        return row

    def test_vacuum_warmup_charging_and_flat_oxygen(self) -> None:
        fields = [
            "time_s", "Coolant (F)", "Vehicle speed (mph)", "Engine speed (rpm)",
            "Short trim, bank 1 (%)", "Battery (V)", "O2 bank 1 sensor 1 (V)", "Event",
        ]
        rows = []
        for index in range(12):
            rows.append(self._row(
                index * 2, **{
                    "Coolant (F)": 195, "Vehicle speed (mph)": 0, "Engine speed (rpm)": 750,
                    "Short trim, bank 1 (%)": 16, "Battery (V)": 12.4, "O2 bank 1 sensor 1 (V)": 0.45,
                },
            ))
        for index in range(12):
            rows.append(self._row(
                30 + index * 2, **{
                    "Coolant (F)": 198, "Vehicle speed (mph)": 55, "Engine speed (rpm)": 2200,
                    "Short trim, bank 1 (%)": 1, "Battery (V)": 12.5, "O2 bank 1 sensor 1 (V)": 0.451,
                },
            ))
        rows.append(self._row(
            40, **{
                "Coolant (F)": 198, "Vehicle speed (mph)": 0, "Engine speed (rpm)": 180,
                "Short trim, bank 1 (%)": 0, "Battery (V)": 8.4, "O2 bank 1 sensor 1 (V)": 0.45,
            },
        ))
        found = {item.code: item for item in analyze(rows, fields)}
        self.assertIn("vacuum-leak", found)
        self.assertIn("+16", found["vacuum-leak"].detail)
        self.assertIn("low-charge", found)
        self.assertIn("12.4", found["low-charge"].detail)
        self.assertIn("crank-sag", found)
        self.assertIn("8.4", found["crank-sag"].detail)
        self.assertIn("flat-o2", found)
        cold = []
        for index in range(12):
            cold.append(self._row(
                index * 50, **{
                    "Coolant (F)": 80 + index, "Vehicle speed (mph)": 30, "Engine speed (rpm)": 1500,
                    "Short trim, bank 1 (%)": 0, "Battery (V)": 14.2, "O2 bank 1 sensor 1 (V)": 0.1 + (index % 2) * 0.7,
                },
            ))
        warmup = analyze(cold, fields)
        self.assertTrue(any(item.code == "slow-warmup" for item in warmup), warmup)
        cooling = []
        for index, temp in enumerate((190, 192, 194, 196, 190, 180, 170, 155)):
            cooling.append(self._row(
                index * 40, **{
                    "Coolant (F)": temp, "Vehicle speed (mph)": 40, "Engine speed (rpm)": 1800,
                    "Short trim, bank 1 (%)": 0, "Battery (V)": 14.2,
                    "O2 bank 1 sensor 1 (V)": 0.1 if index % 2 else 0.8,
                },
            ))
        dropped = analyze(cooling, fields)
        self.assertTrue(any(item.code == "coolant-drop" for item in dropped), dropped)


class ReportTests(unittest.TestCase):
    def test_html_and_markdown_include_the_drive_and_the_health_check(self) -> None:
        rows = []
        for index in range(6):
            rows.append({
                "time_s": str(index * 30),
                "iso": "2026-01-01T00:00:00",
                "Event": "WOT" if index == 3 else "",
                "Coolant (F)": str(160 + index * 5),
                "Vehicle speed (mph)": "0" if index < 3 else "45",
                "Short trim, bank 1 (%)": "4",
                "Battery (V)": "14.4",
                "Fuel rail pressure (psi)": str(40 + index),
            })
        summary = drive_summary(rows, list(rows[0].keys()))
        self.assertEqual(summary["samples"], 6)
        self.assertEqual(summary["events"][0]["text"], "WOT")
        self.assertTrue(any(item["name"].startswith("Coolant") for item in summary["ranges"]))
        context = {
            "vehicle": {"name": "GMC Sonoma", "vin": ""},
            "facts": type("Facts", (), {"vin": "", "protocol": "SAE J1850 VPW", "adapter": "ELM327 v1.5"})(),
            "speed": {"label": "Every sweep", "latency_ms": 120, "pids_per_second": 4.5, "sweep_s": 2.4},
            "codes": {"mil": {"on": False, "count": 0}, "stored": [], "pending": [], "permanent": []},
            "readiness": [],
            "freeze_code": None,
            "freeze": [],
            "monitors": [],
            "rows": rows,
            "fields": list(rows[0].keys()),
            "findings": analyze(rows, list(rows[0].keys())),
        }
        markdown, page = build_report(context)
        self.assertIn("SAE J1850 VPW", markdown)
        self.assertIn("Every sweep", markdown)
        self.assertIn("WOT", markdown)
        self.assertIn("ELM327", page)
        self.assertNotIn("http://", page)
        folder = tempfile.mkdtemp()
        html_path, md_path = write_report(folder, "Sonoma-report", context)
        self.assertTrue(html_path.endswith(".html"))
        self.assertTrue(os.path.exists(md_path))
        with open(html_path, encoding="utf-8") as handle:
            self.assertIn("GMC Sonoma", handle.read())


class PackTests(unittest.TestCase):
    def test_starter_packs_decode_and_only_positive_replies_activate(self) -> None:
        packs = load_packs()
        gm = pack_by_id(packs, "gm")
        vag = pack_by_id(packs, "vag")
        self.assertIsNotNone(gm)
        self.assertIsNotNone(vag)
        tft = next(item for item in gm.pids if item.pid == "1940")
        self.assertEqual(eval_formula(tft.formula, bytes([0x5A])), 50)
        misfire = next(item for item in gm.pids if item.pid == "1201")
        self.assertEqual(eval_formula(misfire.formula, bytes([0x00, 0x0A])), 10)
        self.assertIn("7E0", vag.pids[0].header)
        payload = response_payload(["7E8 04 62 19 40 5A"], True, "22", "1940")
        self.assertEqual(payload, bytes([0x5A]))
        self.assertIsNone(response_payload(["7F 22 11"], True, "22", "1201"))

        def answer(cmd: str) -> str:
            if cmd == "221940":
                return "7E8 04 62 19 40 5A"
            if cmd.startswith("ATSH"):
                return "OK"
            return "7F 22 11"

        link = Link()
        link.ser = MemPort(answer)
        link.is_can = True
        link.protocol_id = "6"
        link.facts.supported = {"0C", "05"}
        found = link.probe_custom([tft, misfire], "metric")
        self.assertEqual(found, ["gm:1940"])
        self.assertEqual(link.facts.supported, {"0C", "05"})
        vag_oil = vag.pids[0]
        link.probe_custom([vag_oil], "metric")
        self.assertIn("ATSH7E0", link.ser.commands)
        self.assertIn("ATSH7DF", link.ser.commands)
        self.assertEqual(link.facts.supported, {"0C", "05"})


class ChartMathTests(unittest.TestCase):
    def test_zoom_pan_and_independent_axes(self) -> None:
        zoomed = zoom_window(0, 100, 50, 0.5, 0, 100)
        self.assertEqual(zoomed, (25, 75))
        panned = pan_window(25, 75, 0.5, 0, 100)
        self.assertEqual(panned, (50, 100))
        self.assertEqual(zoom_window(0, 100, 10, 4, 0, 100), (0, 100))
        stats = window_stats([(0, 1), (1, 3), (2, 10), (3, 4)], 0, 2)
        self.assertEqual(stats["min"], 1)
        self.assertEqual(stats["max"], 10)
        self.assertEqual(stats["median"], 3)
        self.assertEqual(axis_fraction(10, 0, 10), 1)
        self.assertEqual(axis_fraction(0, -20, 20), 0.5)
        self.assertEqual(axis_fraction(5, 0, 100), 0.05)


class ReconnectTests(unittest.TestCase):
    def test_reopen_selects_the_last_protocol_and_stops_when_asked(self) -> None:
        def answer(cmd: str) -> str:
            if cmd == "ATZ":
                return "ELM327 v1.5"
            if cmd == "0100":
                return "48 6B 10 41 00 BE 3E A8 13"
            return "OK"

        link = Link()
        link.port_name = "COM9"
        link.protocol_id = "2"
        link.is_can = False
        link.stop.clear()

        def fake_open(port: str) -> None:
            link.ser = MemPort(answer)
            link.port_name = port

        link.open = fake_open
        self.assertTrue(link._reopen())
        self.assertIn("ATSP2", link.ser.commands)
        self.assertIn("0100", link.ser.commands)
        self.assertNotIn("ATAL", link.ser.commands)
        link.stop.set()
        self.assertFalse(link._reopen())


class PortScanTests(unittest.TestCase):
    def test_ati_text_identifies_an_elm_and_skips_a_plain_serial_port(self) -> None:
        self.assertIn("ELM327", identity_from_text("ELM327 v1.5\r>"))
        self.assertIn("STN", identity_from_text("STN2120\r>"))
        self.assertEqual(identity_from_text("NO DATA\r>"), "")
        found = scan_adapters(
            [("COM3", "COM3  USB"), ("COM4", "COM4  Printer")],
            probe=lambda device: "ELM327 v1.5" if device == "COM3" else "",
        )
        self.assertEqual([item["device"] for item in found], ["COM3"])


if __name__ == "__main__":
    unittest.main()
