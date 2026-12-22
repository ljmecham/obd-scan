"""Mode 01 catalog, bitmap discovery, unit conversion, and per-vehicle gauges.

Decoders follow SAE J1979. A scripted adapter stands in for the cable, the
same way the protocol tests do, so a long pre-CAN sweep can be checked
without a vehicle.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.garage import DEFAULT_DASH, assign_dashboard, layout_is_automatic
from obd.link import (
    PID_BYTES,
    PIDS,
    Link,
    bus_of,
    channels_for,
    convert,
    is_available,
    parse_pid_stream,
    reading_from,
    schedule_buses,
    unknown_pids,
)
from obd.logbook import DriveLog, column_name, load_csv, series_points


NBYTES = {
    "01": 4, "03": 2, "04": 1, "05": 1, "0C": 2, "0D": 1, "10": 2, "11": 1,
    "12": 1, "13": 1, "14": 2, "1B": 2, "1C": 1, "1D": 1, "1E": 1,
    "24": 4, "2B": 4, "32": 2, "34": 4, "3B": 4, "3C": 2, "3F": 2,
    "41": 4, "43": 2, "44": 2, "45": 1, "48": 1, "4A": 1, "4B": 1, "4C": 1,
    "4F": 4, "50": 4, "51": 1, "52": 1, "53": 2, "54": 2, "55": 2, "58": 2,
    "59": 2, "5A": 1, "5B": 1, "5C": 1, "5D": 2, "5E": 2,
    "61": 1, "62": 1, "63": 2, "64": 5, "66": 5, "67": 3, "68": 7, "69": 7,
    "6A": 5, "6B": 5, "6C": 5, "6D": 11, "6E": 9, "6F": 3, "70": 10, "71": 6,
    "72": 5, "73": 5, "74": 5, "75": 7, "77": 5, "78": 9, "7A": 7, "7C": 9,
    "7F": 13, "83": 9, "84": 1, "85": 10, "86": 5, "87": 5, "8B": 7, "8C": 17,
    "8D": 1, "8E": 1, "8F": 7, "98": 9, "A2": 2, "A4": 4, "A5": 4, "A6": 4,
}


def bitmap(pids: tuple[int, ...], base: int) -> str:
    data = [0, 0, 0, 0]
    for pid in pids:
        if base < pid <= base + 0x20:
            offset = pid - base - 1
            data[offset // 8] |= 0x80 >> (offset % 8)
    return " ".join(f"{byte:02X}" for byte in data)


class MemPort:
    """ELM-shaped port. ``answer`` maps an uppercase command to a reply line."""

    def __init__(self, answer):
        self.answer = answer
        self.commands: list[str] = []
        self._rx = bytearray()
        self.baudrate = 115200
        self.timeout = 0.1
        self.write_timeout = 2

    def reset_input_buffer(self) -> None:
        self._rx.clear()

    def write(self, data: bytes) -> int:
        text = data.decode("ascii", "replace").strip().upper()
        self.commands.append(text)
        if text:
            reply = self.answer(text)
            self._rx.extend(reply.encode("ascii") + b"\r>")
        else:
            self._rx.extend(b"\r>")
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


def can_bitmap(base: int, pids: tuple[int, ...]) -> str:
    return f"7E8 06 41 {base:02X} {bitmap(pids, base)}"


def vpw(pid: int, body: str) -> str:
    return f"48 6B 10 41 {pid:02X} {body}".strip()


class CatalogTests(unittest.TestCase):
    def test_every_requested_family_is_in_the_catalog(self) -> None:
        for pid, nbytes in NBYTES.items():
            self.assertIn(pid, PID_BYTES, pid)
            self.assertEqual(PID_BYTES[pid], nbytes, pid)
        for pid in range(0x14, 0x1C):
            key = f"{pid:02X}"
            self.assertIn(key, PIDS)
            self.assertIn(f"{key}.T", PIDS)
            self.assertEqual(bus_of(f"{key}.T"), key)
        for pid in range(0x24, 0x2C):
            key = f"{pid:02X}"
            self.assertEqual(PIDS[f"{key}.V"]["unit"], "V")
            self.assertEqual(bus_of(f"{key}.V"), key)
        for pid in range(0x34, 0x3C):
            key = f"{pid:02X}"
            self.assertEqual(PIDS[f"{key}.I"]["unit"], "mA")
        self.assertEqual(PIDS["RV"]["label"], "Battery")
        self.assertNotIn("14.T", PID_BYTES)

    def test_column_names_stay_unique_in_both_unit_systems(self) -> None:
        for system in ("us", "metric"):
            seen: dict[str, str] = {}
            for pid in PIDS:
                if pid != "RV" and PIDS[pid]["decode"] is None:
                    continue
                name = column_name(pid, system)
                self.assertNotIn(name, seen, f"{name} is used by {seen.get(name)} and {pid}")
                seen[name] = pid

    def test_decoders_do_not_raise_on_full_scale_bytes(self) -> None:
        for pid, spec in PIDS.items():
            if spec["decode"] is None:
                continue
            blob = bytes((0x40 + index) & 0xFF for index in range(spec["nbytes"]))
            filled = bytes([0x7F]) * spec["nbytes"]
            for system in ("us", "metric"):
                reading_from(pid, blob, system)
                reading = reading_from(pid, filled, system)
                if reading is not None and reading.number is not None:
                    self.assertEqual(reading.number, reading.number)  # not NaN
                    self.assertIn(reading.label, reading.label)

    def test_standard_formulas_and_us_conversion(self) -> None:
        def value(pid: str, data: bytes, system: str = "metric") -> float:
            reading = reading_from(pid, data, system)
            self.assertIsNotNone(reading, pid)
            assert reading is not None and reading.number is not None
            return reading.number

        def text(pid: str, data: bytes, system: str = "metric") -> str:
            reading = reading_from(pid, data, system)
            self.assertIsNotNone(reading, pid)
            assert reading is not None
            return reading.text

        self.assertEqual(text("05", bytes([0x78]), "us"), "176 F")
        self.assertEqual(text("0C", bytes([0x0C, 0x9C]), "us"), "807 rpm")
        self.assertEqual(text("0D", bytes([0x45]), "us"), "43 mph")
        self.assertAlmostEqual(value("05", bytes([0x78]), "us"), 176.0)
        self.assertAlmostEqual(reading_from("05", bytes([0x78]), "us").low, -4.0)
        self.assertEqual(text("14", bytes([0x64, 0x80])), "0.500 V")
        self.assertEqual(text("14.T", bytes([0x64, 0x80])), "0.0 %")
        self.assertIsNone(reading_from("14.T", bytes([0x64, 0xFF]), "metric"))
        self.assertEqual(text("14", bytes([0x64, 0xFF])), "0.500 V")
        self.assertEqual(text("1B", bytes([0xC8, 0xA0])), "1.000 V")
        self.assertAlmostEqual(value("24", bytes([0x80, 0x00, 0x20, 0x00])), 1.0)
        self.assertAlmostEqual(value("24.V", bytes([0x80, 0x00, 0x20, 0x00])), 1.0)
        self.assertAlmostEqual(value("34", bytes([0x80, 0x00, 0x80, 0x00])), 1.0)
        self.assertAlmostEqual(value("34.I", bytes([0x80, 0x00, 0x90, 0x00])), 16.0)
        self.assertAlmostEqual(value("2B.V", bytes([0x00, 0x00, 0x10, 0x00])), 0.5)
        self.assertEqual(text("01", bytes([0x83, 0x00, 0x00, 0x00])), "MIL on, 3 stored")
        self.assertEqual(value("01", bytes([0x83, 0x00, 0x00, 0x00])), 3.0)
        self.assertEqual(text("12", bytes([0x02])), "downstream of catalyst")
        self.assertEqual(text("13", bytes([0x03])), "B1S1, B1S2")
        self.assertEqual(value("13", bytes([0x03])), 2.0)
        self.assertEqual(text("1C", bytes([0x06])), "EOBD")
        self.assertEqual(text("1D", bytes([0x03])), "B1S1, B1S2")
        self.assertEqual(text("1E", bytes([0x01])), "PTO on")
        self.assertEqual(value("1E", bytes([0x01])), 1.0)
        self.assertAlmostEqual(value("32", bytes([0x00, 0x10])), 4.0)
        self.assertAlmostEqual(value("32", bytes([0xFF, 0xFF])), -0.25)
        self.assertEqual(text("32", bytes([0x00, 0x10]), "us"), "0.02 inH2O")
        self.assertAlmostEqual(value("3C", bytes([0x0F, 0xA0])), 360.0)
        self.assertEqual(text("3C", bytes([0x0F, 0xA0]), "us"), "680 F")
        self.assertAlmostEqual(value("3F", bytes([0x0F, 0xA0])), 360.0)
        self.assertAlmostEqual(value("43", bytes([0x01, 0x00])), 256 * 100 / 255.0)
        self.assertAlmostEqual(value("44", bytes([0x80, 0x00])), 1.0)
        self.assertEqual(value("4F", bytes([0x02, 0x05, 0x0A, 0x64])), 2.0)
        self.assertEqual(value("4F.P", bytes([0x02, 0x05, 0x0A, 0x64])), 1000.0)
        self.assertEqual(value("50", bytes([0x0A, 0, 0, 0])), 100.0)
        self.assertEqual(text("51", bytes([0x01])), "Gasoline")
        self.assertAlmostEqual(value("52", bytes([0xFF])), 100.0, places=3)
        self.assertAlmostEqual(value("53", bytes([0x03, 0xE8])), 5.0)
        self.assertEqual(value("54", bytes([0xFF, 0xFE])), -2.0)
        self.assertAlmostEqual(value("55", bytes([0x80, 0x00])), 0.0)
        self.assertAlmostEqual(value("55.B", bytes([0x80, 0xC0])), 50.0)
        self.assertEqual(value("59", bytes([0x00, 0x64])), 1000.0)
        self.assertAlmostEqual(value("5A", bytes([0x80])), 128 * 100 / 255.0, places=3)
        self.assertAlmostEqual(value("5B", bytes([0xFF])), 100.0, places=3)
        self.assertEqual(value("5D", bytes([0x69, 0x00])), 0.0)
        self.assertEqual(value("5E", bytes([0x00, 0x64])), 5.0)
        self.assertEqual(text("5E", bytes([0x00, 0x64]), "us"), "1.32 gal/h")
        self.assertEqual(value("61", bytes([0xA0])), 35.0)
        self.assertEqual(value("62", bytes([0x7D])), 0.0)
        self.assertEqual(value("63", bytes([0x00, 0xC8])), 200.0)
        self.assertEqual(text("63", bytes([0x00, 0xC8]), "us"), "148 lb-ft")
        self.assertEqual(value("64.2", bytes([0x7D, 0x7D, 0xA0, 0, 0])), 35.0)
        maf = bytes([0x01, 0x01, 0x40, 0x00, 0x00])
        self.assertEqual(value("66", maf), 10.0)
        self.assertIsNone(reading_from("66.B", maf, "metric"))
        self.assertEqual(text("10", bytes([0x03, 0xE8]), "us"), "1.3 lb/min")
        boost = bytes([0x02, 0x00, 0x00, 0x14, 0x00, 0, 0, 0, 0, 0])
        self.assertIsNone(reading_from("70", boost, "metric"))
        self.assertEqual(value("70.actA", boost), 160.0)
        self.assertEqual(text("70.actA", boost, "us"), "23.2 psi")
        nox = bytes([0x01, 0x01, 0xF4, 0, 0, 0, 0, 0, 0])
        self.assertEqual(value("83", nox), 500.0)
        soot = bytes([0x01, 0x01, 0x00, 0, 0])
        self.assertAlmostEqual(value("86", soot), 3.2)
        self.assertEqual(value("A2", bytes([0x01, 0x40])), 10.0)
        self.assertEqual(value("A6", bytes([0x00, 0x01, 0x86, 0xA0])), 10000.0)
        self.assertEqual(text("A6", bytes([0x00, 0x01, 0x86, 0xA0]), "us"), "6214 mi")
        self.assertEqual(text("0F", bytes([0x28]), "metric"), "0 C")

    def test_convert_covers_the_sensor_units(self) -> None:
        self.assertEqual(convert(0, "C", "us"), (32.0, "F"))
        self.assertEqual(convert(100, "C", "metric"), (100, "C"))
        self.assertEqual(convert(180, "F", "us"), (180, "F"))
        self.assertAlmostEqual(convert(32, "F", "metric")[0], 0.0)
        self.assertEqual(convert(32, "F", "metric")[1], "C")
        self.assertEqual(convert(100, "km/h", "us")[1], "mph")
        self.assertAlmostEqual(convert(100, "km/h", "us")[0], 62.1371, places=3)
        self.assertAlmostEqual(convert(100, "km", "us")[0], 62.1371, places=3)
        self.assertEqual(convert(100, "km", "us")[1], "mi")
        self.assertAlmostEqual(convert(100, "kPa", "us")[0], 14.5038, places=3)
        self.assertEqual(convert(100, "kPa", "us")[1], "psi")
        self.assertAlmostEqual(convert(100, "Pa", "us")[0], 0.401463, places=4)
        self.assertEqual(convert(100, "Pa", "us")[1], "inH2O")
        self.assertEqual(convert(100, "Pa", "metric")[1], "Pa")
        self.assertAlmostEqual(convert(10, "g/s", "us")[0], 1.32277, places=4)
        self.assertEqual(convert(10, "g/s", "us")[1], "lb/min")
        self.assertAlmostEqual(convert(200, "Nm", "us")[0], 147.5124, places=3)
        self.assertEqual(convert(200, "Nm", "us")[1], "lb-ft")
        self.assertAlmostEqual(convert(3.78541, "L/h", "us")[0], 1.0, places=5)
        self.assertEqual(convert(3.78541, "L/h", "us")[1], "gal/h")
        self.assertEqual(convert(1.0, "rpm", "us"), (1.0, "rpm"))
        self.assertEqual(convert(1.0, "lambda", "us"), (1.0, "lambda"))

    def test_a_packed_can_response_keeps_wideband_bytes_intact(self) -> None:
        packed = parse_pid_stream(bytes([0x41, 0x0C, 0x0C, 0x9C, 0x24, 0x80, 0x00, 0x20, 0x00, 0x05, 0x78]))
        self.assertEqual(packed["0C"], bytes([0x0C, 0x9C]))
        self.assertEqual(packed["24"], bytes([0x80, 0x00, 0x20, 0x00]))
        self.assertEqual(packed["05"], bytes([0x78]))
        self.assertEqual(reading_from("24", packed["24"], "metric").number, 1.0)
        self.assertEqual(reading_from("05", packed["05"], "us").text, "176 F")


class DiscoveryTests(unittest.TestCase):
    def _walk(self, pages: dict[int, str]) -> tuple[set[int], list[str]]:
        def answer(cmd: str) -> str:
            if cmd.startswith("01") and len(cmd) == 4:
                base = int(cmd[2:], 16)
                return pages.get(base, "NO DATA")
            return "NO DATA"

        link = Link()
        port = MemPort(answer)
        link.ser = port
        link.is_can = True
        found = link._discover_unlocked()
        return found, [cmd for cmd in port.commands if cmd.startswith("01")]

    def test_walks_every_range_through_c0_while_the_next_bit_is_set(self) -> None:
        pages = {
            0x00: can_bitmap(0x00, (0x0C, 0x20)),
            0x20: can_bitmap(0x20, (0x22, 0x40)),
            0x40: can_bitmap(0x40, (0x42, 0x60)),
            0x60: can_bitmap(0x60, (0x61, 0x80)),
            0x80: can_bitmap(0x80, (0x84, 0xA0)),
            0xA0: can_bitmap(0xA0, (0xA6, 0xC0)),
            0xC0: can_bitmap(0xC0, (0xC1,)),
        }
        found, commands = self._walk(pages)
        self.assertEqual(commands, ["0100", "0120", "0140", "0160", "0180", "01A0", "01C0"])
        self.assertEqual(found, {0x0C, 0x22, 0x42, 0x61, 0x84, 0xA6, 0xC1})

    def test_stops_when_the_next_range_bit_is_clear(self) -> None:
        pages = {0x00: can_bitmap(0x00, (0x0C, 0x05))}
        found, commands = self._walk(pages)
        self.assertEqual(commands, ["0100"])
        self.assertEqual(found, {0x0C, 0x05})

    def test_stops_gracefully_when_a_later_range_does_not_answer(self) -> None:
        pages = {
            0x00: can_bitmap(0x00, (0x0C, 0x20)),
            0x20: "NO DATA",
        }
        found, commands = self._walk(pages)
        self.assertEqual(commands, ["0100", "0120"])
        self.assertEqual(found, {0x0C})

        pages[0x20] = "CAN ERROR"
        found, commands = self._walk(pages)
        self.assertEqual(commands, ["0100", "0120"])
        self.assertEqual(found, {0x0C})

        pages[0x20] = ""
        found, commands = self._walk(pages)
        self.assertNotIn("0140", commands)
        self.assertIn(0x0C, found)


class DashboardTests(unittest.TestCase):
    def test_default_and_empty_layouts_expand_to_every_supported_channel(self) -> None:
        supported = {"0C", "14", "24", "C1"}
        for dashboard in (list(DEFAULT_DASH), [], None):
            vehicle = {} if dashboard is None else {"dashboard": dashboard}
            self.assertTrue(layout_is_automatic(vehicle))
            assign_dashboard(vehicle, supported)
            self.assertFalse(vehicle["dashboard_custom"])
            self.assertEqual(vehicle["dashboard"], channels_for(supported, DEFAULT_DASH))
        chosen = channels_for(supported, DEFAULT_DASH)
        self.assertEqual(chosen[0], "0C")
        self.assertEqual(chosen[chosen.index("14") + 1], "14.T")
        self.assertIn("24", chosen)
        self.assertIn("24.V", chosen)
        self.assertEqual(chosen[-1], "RV")
        self.assertNotIn("C1", chosen)
        self.assertEqual(unknown_pids(supported), ["C1"])
        self.assertTrue(is_available("14.T", supported))
        self.assertFalse(is_available("15", supported))

    def test_a_custom_list_is_kept_until_select_all(self) -> None:
        supported = {"0C", "05", "0D"}
        vehicle = {"dashboard": ["0D", "0C"]}
        self.assertFalse(layout_is_automatic(vehicle))
        assign_dashboard(vehicle, supported)
        self.assertEqual(vehicle["dashboard"], ["0D", "0C"])

        marked = {"dashboard": list(DEFAULT_DASH), "dashboard_custom": True}
        self.assertFalse(layout_is_automatic(marked))
        assign_dashboard(marked, supported)
        self.assertEqual(marked["dashboard"], list(DEFAULT_DASH))

        # Select all supported clears the custom flag and the next connection
        # follows whatever this vehicle reports.
        marked["dashboard"] = channels_for({"0C"}, DEFAULT_DASH)
        marked["dashboard_custom"] = False
        assign_dashboard(marked, supported)
        self.assertIn("05", marked["dashboard"])
        self.assertIn("0D", marked["dashboard"])
        self.assertIn("RV", marked["dashboard"])
        self.assertFalse(marked["dashboard_custom"])

    def test_fast_buses_stay_ahead_and_are_refreshed_on_a_slow_schedule(self) -> None:
        buses = ["0C", "0D", "04", "11", "10", "05", "0F", "2F", "42", "5C", "46", "33"]
        sched = schedule_buses(buses, False)
        self.assertLess(sched.index("0C"), sched.index("05"))
        self.assertGreater(sched.count("0C"), 1)
        self.assertEqual(schedule_buses(["0C", "0D", "05"], True), ["0C", "0D", "05"])
        self.assertEqual(schedule_buses(["05", "0C"], True), ["0C", "05"])


class PollTests(unittest.TestCase):
    def test_pre_can_sweep_is_one_pid_at_a_time_and_one_complete_log_row(self) -> None:
        supported = ["0C", "0D", "04", "11", "10", "05", "0F", "2F", "42", "5C", "14"]
        values = {
            0x0C: "0C 9C",
            0x0D: "45",
            0x04: "80",
            0x11: "40",
            0x10: "03 E8",
            0x05: "78",
            0x0F: "40",
            0x2F: "80",
            0x42: "30 20",
            0x5C: "78",
            0x14: "64 80",
        }

        def answer(cmd: str) -> str:
            if cmd == "ATRV":
                return "12.4V"
            if cmd.startswith("01") and len(cmd) == 4:
                pid = int(cmd[2:], 16)
                if pid in values:
                    return vpw(pid, values[pid])
                return "NO DATA"
            if cmd.startswith("01") and len(cmd) > 4:
                return "NO DATA"
            return "OK"

        link = Link()
        port = MemPort(answer)
        link.ser = port
        link.is_can = False
        link.batch_ok = False
        link.facts.supported = set(supported)
        wanted = channels_for(set(supported), DEFAULT_DASH)
        partials: list[list] = []
        readings = link.poll(wanted, "us", on_partial=partials.append)
        by_pid = {reading.pid: reading for reading in readings}
        self.assertEqual(by_pid["0C"].text, "807 rpm")
        self.assertEqual(by_pid["0D"].text, "43 mph")
        self.assertEqual(by_pid["05"].text, "176 F")
        self.assertEqual(by_pid["14"].text, "0.500 V")
        self.assertEqual(by_pid["14.T"].text, "0.0 %")
        self.assertEqual(by_pid["10"].text, "1.3 lb/min")
        self.assertEqual(by_pid["RV"].text, "12.4 V")
        self.assertEqual(len(readings), len({reading.pid for reading in readings}))
        self.assertGreater(len(partials), 1)
        requests = [cmd for cmd in port.commands if cmd.startswith("01")]
        self.assertTrue(requests)
        self.assertTrue(all(len(cmd) == 4 for cmd in requests))
        self.assertGreater(requests.count("010C"), 1)
        self.assertEqual(requests.count("0114"), 1)

        folder = tempfile.mkdtemp()
        drive = DriveLog("Sonoma", "us", wanted, directory=folder)
        drive.add(readings)
        # A later sweep that missed a slow channel still keeps the row.
        drive.add([by_pid["0C"], by_pid["RV"]])
        fields, rows = load_csv(drive.close())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["Engine speed (rpm)"], "807")
        self.assertEqual(rows[0]["Vehicle speed (mph)"], "42.8746")
        self.assertEqual(rows[0][column_name("14", "us")], "0.5")
        self.assertEqual(rows[0][column_name("14.T", "us")], "0")
        self.assertEqual(rows[1]["Engine speed (rpm)"], "807")
        self.assertEqual(rows[1]["Vehicle speed (mph)"], "")
        points = series_points(rows, "Engine speed (rpm)")
        self.assertEqual([point[1] for point in points], [807.0, 807.0])
        self.assertIn("Coolant (F)", fields)

    def test_a_missed_pid_does_not_drop_the_rest_of_the_sweep(self) -> None:
        def answer(cmd: str) -> str:
            if cmd == "010C":
                return vpw(0x0C, "0C 9C")
            if cmd == "0105":
                return "NO DATA"
            return "NO DATA"

        link = Link()
        link.ser = MemPort(answer)
        link.is_can = False
        link.facts.supported = {"0C", "05"}
        readings = link.poll(["05", "0C"], "metric")
        self.assertEqual([reading.pid for reading in readings], ["0C"])
        self.assertIn("05", link.facts.supported)

    def test_live_records_one_row_for_a_slow_sweep(self) -> None:
        def answer(cmd: str) -> str:
            if cmd == "ATRV":
                return "12.4V"
            if cmd == "010C":
                return vpw(0x0C, "0C 9C")
            if cmd == "0105":
                return vpw(0x05, "78")
            if cmd == "010D":
                return vpw(0x0D, "00")
            return "NO DATA"

        link = Link()
        link.ser = MemPort(answer)
        link.is_can = False
        link.facts.supported = {"0C", "05", "0D", "0F", "2F", "42", "46", "33", "5C", "10", "11", "04"}
        pids = channels_for(link.facts.supported, DEFAULT_DASH)
        partials: list[int] = []
        samples: list[list] = []

        def on_sample(batch) -> None:
            samples.append(batch)
            link.stop.set()

        link.live(
            pids,
            "metric",
            on_batch=lambda batch: partials.append(len(batch)),
            on_error=lambda _msg: None,
            on_sample=on_sample,
            period=lambda: 1,
        )
        self.assertEqual(len(samples), 1)
        self.assertGreater(len(partials), 1)
        self.assertIn("0C", {reading.pid for reading in samples[0]})
        self.assertIn("05", {reading.pid for reading in samples[0]})
        folder = tempfile.mkdtemp()
        drive = DriveLog("Truck", "metric", pids, directory=folder)
        drive.add(samples[0])
        _fields, rows = load_csv(drive.close())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Engine speed (rpm)"], "807")
        self.assertEqual(rows[0]["Coolant (C)"], "80")


if __name__ == "__main__":
    unittest.main()
