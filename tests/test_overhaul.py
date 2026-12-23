"""Picker layout, vehicle presets, 42RLE dipstick interpolation, live history, and session stats."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.catalog import category_for, grouped, matches, preset_pids
from obd.console import blocked_reason, normalize_command
from obd.dipstick import format_target, target_mm, temp_f_from_reading
from obd.garage import load as load_garage
from obd.layout import gauge_columns, picker_columns, wheel_steps
from obd.livechart import LiveHistory
from obd.presets import apply_preset, looks_like_liberty, preset, starter_vehicle
from obd.session import SessionStats


class LayoutMathTests(unittest.TestCase):
    def test_gauge_and_picker_columns_follow_laptop_widths(self) -> None:
        self.assertEqual(gauge_columns(480), 2)
        self.assertGreaterEqual(gauge_columns(980), 3)
        self.assertEqual(gauge_columns(1920), 6)
        self.assertEqual(picker_columns(300), 1)
        self.assertGreaterEqual(picker_columns(980), 3)
        self.assertEqual(picker_columns(1600), 4)

    def test_wheel_steps_cover_windows_and_linux(self) -> None:
        class Event:
            def __init__(self, delta=0, num=None):
                self.delta = delta
                self.num = num

        self.assertEqual(wheel_steps(Event(delta=120)), 1)
        self.assertEqual(wheel_steps(Event(delta=-240)), -2)
        self.assertEqual(wheel_steps(Event(num=4)), 1)
        self.assertEqual(wheel_steps(Event(num=5)), -1)


class CatalogTests(unittest.TestCase):
    def test_categories_and_search(self) -> None:
        self.assertEqual(category_for("0C"), "Engine")
        self.assertEqual(category_for("TFT"), "Transmission")
        self.assertEqual(category_for("06"), "Fuel & Air")
        self.assertEqual(category_for("42"), "Electrical")
        self.assertEqual(category_for("05"), "Emissions / Temp")
        self.assertEqual(category_for("14"), "Oxygen")
        self.assertEqual(category_for("DT1"), "Derived")
        self.assertTrue(matches("05", "cool"))
        self.assertFalse(matches("05", "cool", "Engine"))
        groups = grouped(["0C", "05", "TFT", "42"], query="", category="All")
        names = [name for name, _pids in groups]
        self.assertIn("Engine", names)
        self.assertIn("Transmission", names)

    def test_warmup_preset_keeps_only_available_channels(self) -> None:
        chosen = preset_pids("warmup", ["05", "0C", "TFT", "99"])
        self.assertEqual(chosen, ["TFT", "05", "0C"])


class DipstickTests(unittest.TestCase):
    def test_chart_ends_and_midpoint(self) -> None:
        self.assertAlmostEqual(target_mm(70), 23.0)
        self.assertAlmostEqual(target_mm(200), 76.0)
        mid = target_mm(135)
        self.assertIsNotNone(mid)
        self.assertAlmostEqual(mid, 23.0 + (135 - 70) * (76 - 23) / (200 - 70))
        self.assertIsNone(target_mm(69))
        self.assertIsNone(target_mm(201))
        self.assertIsNone(target_mm(None))

    def test_metric_reading_converts_before_the_chart(self) -> None:
        self.assertAlmostEqual(temp_f_from_reading(21.111, "metric"), 70.0, places=2)
        self.assertIn("23 mm", format_target(70))
        self.assertIn("76 mm", format_target(200))
        self.assertIn("below the 70°F", format_target(40))


class PresetTests(unittest.TestCase):
    def test_starter_profiles_carry_protocol_and_helper_flags(self) -> None:
        liberty = starter_vehicle("liberty-2012")
        sonoma = starter_vehicle("sonoma-2001")
        generic = starter_vehicle("generic")
        self.assertEqual(liberty["protocol"], "6")
        self.assertEqual(liberty["displacement_l"], "3.7")
        self.assertEqual(liberty["tft_helper"], "42rle")
        self.assertTrue(looks_like_liberty(liberty))
        self.assertEqual(sonoma["protocol"], "2")
        self.assertEqual(sonoma["displacement_l"], "4.3")
        self.assertEqual(generic["protocol"], "")
        vehicle = {"name": "Shop mule", "notes": "keep me"}
        apply_preset(vehicle, "sonoma-2001")
        self.assertEqual(vehicle["protocol"], "2")
        self.assertEqual(vehicle["notes"], "keep me")
        self.assertEqual(preset("liberty-2012")["name"], "2012 Jeep Liberty 3.7L 42RLE")

    def test_fresh_garage_seeds_liberty_and_sonoma(self) -> None:
        import obd.garage as garage

        folder = tempfile.mkdtemp()
        original = garage.garage_path
        garage.garage_path = lambda: os.path.join(folder, "garage.json")
        try:
            data = load_garage()
        finally:
            garage.garage_path = original
        names = [item["name"] for item in data["vehicles"]]
        self.assertTrue(any("Liberty" in name for name in names))
        self.assertTrue(any("Sonoma" in name for name in names))
        liberty = next(item for item in data["vehicles"] if item["id"] == "liberty")
        self.assertEqual(liberty["tft_helper"], "42rle")
        self.assertEqual(liberty["protocol"], "6")


class SessionAndLiveTests(unittest.TestCase):
    def test_session_min_max_avg(self) -> None:
        stats = SessionStats()
        stats.note("05", 180, "Coolant", "F")
        stats.note("05", 200, "Coolant", "F")
        stats.note("05", 190, "Coolant", "F")
        row = stats.get("05")
        self.assertEqual(row["min"], 180)
        self.assertEqual(row["max"], 200)
        self.assertAlmostEqual(row["avg"], 190)
        self.assertIn("min 180.0", stats.card_text("05"))
        self.assertTrue(stats.summary_lines())

    def test_live_history_drops_samples_outside_the_window(self) -> None:
        history = LiveHistory(window_s=10, maxlen=50)
        history.note("05", 180, "Coolant", now=100)
        history.note("05", 190, "Coolant", now=105)
        history.note("05", 200, "Coolant", now=112)
        points = history.points("05", now=112)
        self.assertEqual([value for _when, value in points], [190.0, 200.0])


class ConsoleGuardTests(unittest.TestCase):
    def test_mode_04_is_blocked_and_spaces_are_stripped(self) -> None:
        self.assertEqual(normalize_command("22 B010"), "22B010")
        self.assertIn("Clear codes", blocked_reason("04"))
        self.assertEqual(blocked_reason("010C"), "")
        self.assertTrue(blocked_reason(""))


class ScrollRegionTests(unittest.TestCase):
    def test_inner_frame_stretches_with_the_canvas(self) -> None:
        try:
            import tkinter as tk
            from obd.layout import ScrollRegion
            from obd.picker import GaugePicker
        except Exception:
            self.skipTest("tkinter is not available")
        root = tk.Tk()
        try:
            root.geometry("900x640+0+0")
            region = ScrollRegion(root, bg="#0b1118", stretch=True)
            region.frame.pack(fill="both", expand=True)
            for index in range(30):
                tk.Label(region.inner, text=f"Row {index}", bg="#0b1118", fg="#f2f6fb").pack(anchor="w")
            root.update()
            canvas_width = region.canvas.winfo_width()
            inner_width = region.inner.winfo_width()
            self.assertGreater(canvas_width, 400)
            self.assertGreaterEqual(inner_width, canvas_width - 8)

            saved = {}

            def on_save(order, automatic):
                saved["order"] = order
                saved["automatic"] = automatic

            picker = GaugePicker(root, ["0C", "05", "0D", "TFT", "42"], ["0C", "05"], on_save)
            picker.window.geometry("980x700")
            root.update()
            picker_canvas = picker.region.canvas.winfo_width()
            picker_inner = picker.region.inner.winfo_width()
            self.assertGreater(picker_canvas, 600)
            self.assertGreaterEqual(picker_inner, picker_canvas - 8)
            picker.window.geometry("1280x720")
            root.update()
            self.assertGreaterEqual(picker.region.inner.winfo_width(), picker.region.canvas.winfo_width() - 8)
            picker.select_all()
            picker.save()
            self.assertTrue(saved.get("automatic"))
            self.assertIn("TFT", saved.get("order") or [])
        except tk.TclError as exc:
            self.skipTest(str(exc))
        finally:
            root.destroy()


class RawCommandTests(unittest.TestCase):
    def test_console_command_round_trip_and_clear_guard(self) -> None:
        from obd.link import Link, ScanError

        class MemPort:
            def __init__(self):
                self.commands = []
                self._rx = bytearray()
                self.baudrate = 115200

            def reset_input_buffer(self):
                self._rx.clear()

            def write(self, data: bytes) -> int:
                text = data.decode("ascii", "replace").strip().upper()
                self.commands.append(text)
                self._rx.extend(b"ELM327 v1.5\r>")
                return len(data)

            def read(self, size: int = 1) -> bytes:
                if not self._rx:
                    return b""
                chunk = bytes(self._rx[: max(1, size)])
                del self._rx[: max(1, size)]
                return chunk

            @property
            def in_waiting(self) -> int:
                return len(self._rx)

            def close(self) -> None:
                return None

        link = Link()
        link.ser = MemPort()
        lines = link.raw_command("ATI")
        self.assertTrue(any("ELM327" in line for line in lines))
        with self.assertRaises(ScanError):
            link.raw_command("04")


if __name__ == "__main__":
    unittest.main()
