"""Connect-path regressions for a 2001 GMC Sonoma on SAE J1850 VPW.

The truck answers 0100 immediately and has no stored codes. Live gauges must
appear without waiting on Mode 02, and a screen-update error must not freeze
the Connecting pill.
"""

from __future__ import annotations

import os
import queue
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.app import _freeze_is_possible
from obd.link import Link


SONOMA_0100 = "48 6B 10 41 00 BF BF F9 14 E7"


class MemPort:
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
        if text:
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


def _link(answer, supported=("04", "05", "0C", "0D", "11")) -> tuple[Link, MemPort]:
    port = MemPort(answer)
    link = Link()
    link.ser = port
    link.is_can = False
    link.facts.supported = set(supported)
    return link, port


class FreezeShortCircuitTests(unittest.TestCase):
    def test_no_freeze_dtc_does_not_walk_the_other_pids(self) -> None:
        cases = {
            "NO DATA": "NO DATA",
            "empty": "",
            "text 0000": "0000",
            "frame 0000": "48 6B 10 42 02 00 00 00",
        }
        for name, reply in cases.items():
            with self.subTest(name=name):
                link, port = _link(lambda cmd, reply=reply: reply if cmd == "020200" else "NO DATA")
                started = time.monotonic()
                code, readings = link.read_freeze("us")
                elapsed = time.monotonic() - started
                self.assertIsNone(code)
                self.assertEqual(readings, [])
                self.assertEqual(port.commands, ["020200"])
                self.assertLess(elapsed, 1.0)

    def test_a_stored_freeze_dtc_still_reads_the_snapshot(self) -> None:
        def answer(cmd: str) -> str:
            if cmd == "020200":
                return "48 6B 10 42 02 00 01 71"
            if cmd == "020C00":
                return "48 6B 10 42 0C 00 0C 9C"
            return "NO DATA"

        link, port = _link(answer)
        code, readings = link.read_freeze("us")
        self.assertEqual(code, "P0171")
        self.assertEqual(port.commands[0], "020200")
        self.assertIn("020C00", port.commands)
        self.assertIn("020400", port.commands)
        by_pid = {reading.pid: reading for reading in readings}
        self.assertEqual(by_pid["0C"].text, "807 rpm")

    def test_freeze_is_skipped_only_when_nothing_is_stored_and_the_mil_is_off(self) -> None:
        self.assertFalse(_freeze_is_possible({"mil": {"on": False, "count": 0}, "stored": []}))
        self.assertFalse(_freeze_is_possible({}))
        self.assertTrue(_freeze_is_possible(None))
        self.assertTrue(_freeze_is_possible({"mil": {"on": True, "count": 1}, "stored": []}))
        self.assertTrue(_freeze_is_possible({"mil": {"on": False, "count": 0}, "stored": [{"code": "P0171"}]}))


class SonomaPort(MemPort):
    """ELM327 v1.4b that answers the Sonoma's real 0100 frame on J1850 VPW only."""

    def __init__(self, stored: bool = False):
        super().__init__(self._answer)
        self.stored = stored
        self.protocol = ""

    def _answer(self, cmd: str) -> str:
        if cmd == "ATZ":
            self.protocol = ""
            return "ELM327 v1.4b"
        if cmd.startswith("ATSP"):
            self.protocol = cmd[4:]
            return "OK"
        if cmd in ("ATE0", "ATL0", "ATS1", "ATH1", "ATCAF1", "ATAT1", "ATAT2", "ATPC", "ATCFC1", "ATNL", "ATAL"):
            return "OK"
        if cmd == "ATDPN":
            return "2" if self.protocol == "2" else "A0"
        if cmd == "ATDP":
            return "SAE J1850 VPW" if self.protocol == "2" else "?"
        if cmd == "ATRV":
            return "13.8V"
        if cmd in ("STDI", "STI"):
            return "?"
        if cmd == "0100":
            if self.protocol == "2":
                return SONOMA_0100
            return "UNABLE TO CONNECT"
        if cmd == "0101":
            if self.stored:
                return "48 6B 10 41 01 81 07 E5 00"
            return "48 6B 10 41 01 00 07 E5 00"
        if cmd == "03":
            if self.stored:
                return "48 6B 10 43 01 71 00 00"
            return "48 6B 10 43 00 00 00 00"
        if cmd == "020200":
            if self.stored:
                return "48 6B 10 42 02 00 01 71"
            return "NO DATA"
        if cmd.startswith("AT"):
            return "OK"
        return "NO DATA"


def _stop_live(app) -> None:
    thread = app.live_thread
    for _ in range(3):
        app.link.stop.set()
        if thread is None or not thread.is_alive():
            return
        thread.join(timeout=1.5)


class _AppCase(unittest.TestCase):
    def setUp(self) -> None:
        try:
            import tkinter as tk
        except Exception as exc:
            self.skipTest(f"tkinter is not available: {exc}")
        self.tk = tk
        self.folder = tempfile.mkdtemp()
        import obd.app as appmod
        import obd.garage as garage
        import obd.history as history
        import obd.journal as journal

        self.appmod = appmod
        self.garage = garage
        self.history = history
        self.journal = journal
        self._paths = (garage.garage_path, history.history_path, journal.journal_path)
        self._dialogs = (
            appmod.messagebox.showwarning,
            appmod.messagebox.showinfo,
            appmod.messagebox.askyesno,
            appmod.messagebox.askstring if hasattr(appmod.messagebox, "askstring") else None,
        )
        garage.garage_path = lambda: os.path.join(self.folder, "garage.json")
        history.history_path = lambda: os.path.join(self.folder, "history.json")
        journal.journal_path = lambda: os.path.join(self.folder, "journal.json")
        appmod.messagebox.showwarning = lambda *args, **kwargs: None
        appmod.messagebox.showinfo = lambda *args, **kwargs: None
        appmod.messagebox.askyesno = lambda *args, **kwargs: False
        try:
            self.app = appmod.App()
        except tk.TclError as exc:
            self._restore()
            self.skipTest(str(exc))
        self.app.connect = lambda: None
        self.app.scan_ports = lambda: None
        self._cancel_after()

    def tearDown(self) -> None:
        if getattr(self, "app", None) is not None:
            _stop_live(self.app)
            self._cancel_after()
            try:
                self.app.root.destroy()
            except self.tk.TclError:
                pass
        self._restore()

    def _restore(self) -> None:
        if not hasattr(self, "_paths"):
            return
        self.garage.garage_path, self.history.history_path, self.journal.journal_path = self._paths
        warning, info, ask, _askstring = self._dialogs
        self.appmod.messagebox.showwarning = warning
        self.appmod.messagebox.showinfo = info
        self.appmod.messagebox.askyesno = ask

    def _cancel_after(self) -> None:
        try:
            pending = self.app.root.tk.call("after", "info")
        except self.tk.TclError:
            return
        for item in pending:
            try:
                self.app.root.after_cancel(item)
            except self.tk.TclError:
                pass

    def _take_events(self) -> list:
        found = []
        while True:
            try:
                found.append(self.app.events.get_nowait())
            except queue.Empty:
                return found


class DrainTests(_AppCase):
    def test_drain_survives_a_handler_error_and_still_connects(self) -> None:
        def boom(_payload) -> None:
            raise RuntimeError("history tree exploded")

        self.app._show_codes = boom
        self.app.events.put(("codes", {"stored": [], "mil": {"on": False}}))
        self.app._drain()
        self.assertIn("history tree exploded", self.app.status.cget("text"))
        self.assertFalse(self.app.connected)
        self.assertTrue(self.app.root.tk.call("after", "info"))
        self.app.events.put(("connected", "COM3"))
        self.app._drain()
        self.assertTrue(self.app.connected)
        self.assertEqual(self.app.pill.cget("text"), "Connected")
        self.assertIn("Connected on COM3", self.app.status.cget("text"))
        self.assertEqual(self.app.connect_button.cget("state"), "normal")

    def test_repeated_scans_and_duplicate_ids_do_not_raise(self) -> None:
        app = self.app
        app._show_codes({})
        app._show_codes({"stored": None, "mil": None})
        app._show_codes({"mil": {"on": False, "count": 0}, "stored": [], "pending": [], "permanent": []})
        app._show_ready(None)
        app._show_freeze(None, None)
        app._remember_freeze(None, None)
        app._rebuild_gauges()
        self.assertEqual(app.alert.cget("text"), "No stored codes")

        stored = self.history.load()
        self.assertGreaterEqual(len(stored["entries"]), 2)
        clone = dict(stored["entries"][0])
        stored["entries"].append(clone)
        self.history.save(stored)
        self.journal.add_entry(
            {"date": "2026-06-01", "title": "Plugs", "notes": "", "mileage": "120000"},
            app._selected(),
        )
        journal = self.journal.load()
        journal["entries"][0]["id"] = clone.get("id") or "same-id"
        if not clone.get("id"):
            clone["id"] = "same-id"
            stored["entries"][0]["id"] = "same-id"
            stored["entries"][-1]["id"] = "same-id"
            self.history.save(stored)
        self.journal.save(journal)

        app._refresh_history()
        app._refresh_journal()
        app._show_codes({"mil": {"on": False, "count": 0}, "stored": [], "pending": [], "permanent": []})
        app._refresh_history()
        app._refresh_journal()
        self.assertGreaterEqual(len(app.history_tree.get_children()), 2)
        self.assertGreaterEqual(len(app.timeline.get_children()), 2)
        self.assertEqual(app.alert.cget("text"), "No stored codes")

    def test_primary_buttons_use_dark_text_on_the_accent(self) -> None:
        wanted = {"Guided tests", "Mark event", "Apply recommended"}
        found = {}

        def walk(widget) -> None:
            for child in widget.winfo_children():
                if isinstance(child, self.tk.Button) and child.cget("text") in wanted:
                    found[child.cget("text")] = child
                walk(child)

        walk(self.app.root)
        self.assertEqual(set(found), wanted)
        for name, button in found.items():
            self.assertEqual(button.cget("fg").lower(), "#0b1220", name)
            self.assertEqual(button.cget("disabledforeground").lower(), "#0b1220", name)
            self.assertEqual(button.cget("bg").lower(), "#6ea8fe", name)


class SonomaConnectTests(_AppCase):
    def _run(self, stored: bool) -> SonomaPort:
        port = SonomaPort(stored=stored)
        import obd.link as link_module

        original = link_module.serial.Serial
        link_module.serial.Serial = lambda *args, **kwargs: port
        try:
            self.app._connect_worker("COM3", "", "us")
            _stop_live(self.app)
        finally:
            link_module.serial.Serial = original
        return port

    def test_clean_connect_on_the_sonoma_0100_frame_without_a_freeze_frame(self) -> None:
        port = self._run(stored=False)
        self.assertEqual(self.app.link.facts.protocol_id, "2")
        self.assertEqual(self.app.link.facts.protocol, "SAE J1850 VPW")
        self.assertAlmostEqual(self.app.link.facts.voltage, 13.8)
        self.assertIn("0C", self.app.link.facts.supported)
        self.assertIn("11", self.app.link.facts.supported)
        self.assertIn("1C", self.app.link.facts.supported)
        self.assertIn("1E", self.app.link.facts.supported)
        self.assertNotIn("1F", self.app.link.facts.supported)
        self.assertNotIn("02", self.app.link.facts.supported)
        self.assertNotIn("21", self.app.link.facts.supported)
        self.assertNotIn("0120", port.commands)
        self.assertFalse(any(cmd.startswith("02") for cmd in port.commands))
        self.assertNotIn("0A", port.commands)
        events = self._take_events()
        kinds = [kind for kind, _payload in events]
        self.assertNotIn("connect-error", kinds)
        self.assertLess(kinds.index("connected"), kinds.index("codes"))
        statuses = [payload for kind, payload in events if kind == "status"]
        self.assertIn("Trying SAE J1850 VPW...", statuses)
        self.assertIn("Trying Automatic...", statuses)
        for event in events:
            self.app.events.put(event)
        self.app._drain()
        self.assertTrue(self.app.connected)
        self.assertEqual(self.app.pill.cget("text"), "Connected")
        self.assertIn("Connected on COM3", self.app.status.cget("text"))
        self.assertNotIn("Searching for the vehicle", self.app.status.cget("text"))
        self.assertEqual(self.app.alert.cget("text"), "No stored codes")
        self.assertIn("0C", self.app.gauges)
        self.assertTrue(self.app.gauges)

    def test_a_stored_code_still_reads_the_freeze_frame_after_the_gauges_are_released(self) -> None:
        port = self._run(stored=True)
        self.assertIn("020200", port.commands)
        events = self._take_events()
        kinds = [kind for kind, _payload in events]
        self.assertLess(kinds.index("connected"), kinds.index("codes"))
        self.assertLess(kinds.index("connected"), kinds.index("freeze"))
        for event in events:
            self.app.events.put(event)
        self.app._drain()
        self.assertTrue(self.app.connected)
        self.assertIn("P0171", self.app.alert.cget("text"))
        self.assertEqual(self.app.freeze_state[0], "P0171")


if __name__ == "__main__":
    unittest.main()
