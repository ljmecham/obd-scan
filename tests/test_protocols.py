"""Protocol framing and a scripted adapter for pre-CAN and CAN vehicles.

The scripted port stands in for an ELM327 / OBDLink. A 2001 GMC Sonoma
answers only on SAE J1850 VPW and rejects mode 09. A 2005 Audi A4 answers
on CAN 11-bit 500 kbaud, including a batched live request and a VIN.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.garage import model_year
from obd.link import (
    Link,
    ScanError,
    _pid_rejected,
    decode_codes,
    interpret,
    join_info,
    parse_protocol_number,
    payloads,
    protocol_from_description,
    supported_from_bitmap,
)
from obd.logbook import DriveLog, load_csv


SONOMA_PAGE0 = (0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x11, 0x14, 0x15, 0x1C, 0x1F, 0x20)
SONOMA_PAGE1 = (0x21, 0x2F, 0x31, 0x33)
AUDI_PIDS = (0x04, 0x05, 0x0C, 0x0D, 0x11)
AUDI_VIN = "WAUZZZ8E55A123456"


def bitmap(pids: tuple[int, ...], base: int) -> str:
    data = [0, 0, 0, 0]
    for pid in pids:
        if base < pid <= base + 0x20:
            offset = pid - base - 1
            data[offset // 8] |= 0x80 >> (offset % 8)
    return " ".join(f"{byte:02X}" for byte in data)


def frame(header: str, service: str, pid: int, body: str) -> str:
    return f"{header} {service} {pid:02X} {body}".strip()


class FakeSerial:
    def __init__(self, profile: "VehicleSim"):
        self.profile = profile
        self.baudrate = 115200
        self.timeout = 0.1
        self.write_timeout = 2
        self._rx = bytearray()

    def reset_input_buffer(self) -> None:
        self._rx.clear()

    def write(self, data: bytes) -> int:
        text = data.decode("ascii", "replace").strip()
        if not text:
            self._rx.extend(b"\r>")
            return len(data)
        reply = self.profile.answer(text)
        self._rx.extend(reply.encode("ascii") + b"\r>")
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


class VehicleSim:
    """One scripted car. `kind` is sonoma, audi, kwp, partial, or dead."""

    def __init__(self, kind: str):
        self.kind = kind
        self.commands: list[str] = []
        self.protocol = ""
        self.long_messages = False

    def answer(self, cmd: str) -> str:
        self.commands.append(cmd.upper())
        cu = cmd.upper().strip()
        if cu == "ATZ":
            self.protocol = ""
            self.long_messages = False
            return "ELM327 v1.5"
        if cu == "ATAL":
            self.long_messages = True
            return "OK"
        if cu == "ATNL":
            self.long_messages = False
            return "OK"
        if cu.startswith("ATSP"):
            self.protocol = cu[4:]
            return "OK"
        if cu in ("ATE0", "ATL0", "ATS1", "ATH1", "ATCAF1", "ATAT1", "ATAT2", "ATPC", "ATCFC1"):
            return "OK"
        if cu == "ATDPN":
            return self._number()
        if cu == "ATDP":
            return self._description()
        if cu == "ATRV":
            return "12.4V"
        if cu == "STDI":
            return "OBDLink EX"
        if cu == "STI":
            return "STN2120"
        if cu == "0100" or (cu.startswith("01") and len(cu) == 4 and cu[2:] == "00"):
            return self._support(0x00)
        if cu == "0120":
            return self._support(0x20)
        if cu.startswith("01") and len(cu) > 4:
            return self._batch(cu)
        if cu.startswith("01") and len(cu) == 4:
            return self._pid(int(cu[2:], 16))
        if cu.startswith("09"):
            return self._mode09(cu)
        if cu == "03":
            return self._codes()
        if cu in ("07", "0A", "04") or cu.startswith("02") or cu.startswith("06"):
            return "NO DATA"
        if cu.startswith("AT"):
            return "OK"
        return "NO DATA"

    def _number(self) -> str:
        if self.kind == "audi" and self.protocol in ("0", "6"):
            return "A6"
        if self.kind == "partial" and self.protocol in ("0", "6"):
            return "A6"
        if self.kind == "sonoma" and self.protocol == "2":
            return "2"
        if self.kind == "kwp" and self.protocol == "5":
            return "5"
        return "A0"

    def _description(self) -> str:
        if self.kind in ("audi", "partial") and self.protocol in ("0", "6"):
            return "ISO 15765-4 (CAN 11/500)"
        if self.kind == "sonoma" and self.protocol == "2":
            return "SAE J1850 VPW"
        if self.kind == "kwp" and self.protocol == "5":
            return "ISO 14230-4 (KWP FAST)"
        return "?"

    def _support(self, base: int) -> str:
        if self.kind == "sonoma":
            # Long-message mode makes the adapter miss the end of a J1850 frame.
            if self.long_messages or self.protocol != "2":
                return "FB ERROR" if self.long_messages else "UNABLE TO CONNECT"
            pids = SONOMA_PAGE0 if base == 0 else SONOMA_PAGE1 if base == 0x20 else ()
            if not pids:
                return "NO DATA"
            return frame("48 6B 10", "41", base, bitmap(pids, base))
        if self.kind == "audi" and self.protocol in ("0", "6") and base == 0:
            return frame("7E8", "41", 0, bitmap(AUDI_PIDS, 0))
        if self.kind == "partial" and self.protocol in ("0", "6") and base == 0:
            return frame("7E8", "41", 0, bitmap((0x0C, 0x0D), 0))
        if self.kind == "kwp" and self.protocol == "5" and base == 0:
            return frame("87 F1 10", "41", 0, bitmap((0x01, 0x0C, 0x0D), 0))
        return "UNABLE TO CONNECT"

    def _pid(self, pid: int) -> str:
        if self.kind == "sonoma" and self.protocol == "2" and not self.long_messages:
            values = {
                0x01: "00 07 E5 00",
                0x05: "78",
                0x0C: "0C 9C",
                0x0D: "45",
            }
            if pid in values:
                return frame("48 6B 10", "41", pid, values[pid])
            if pid == 0x22:
                return "48 6B 10 7F 01 12"
            return "NO DATA"
        if self.kind in ("audi", "partial") and self.protocol in ("0", "6"):
            values = {0x05: "78", 0x0C: "0C 9C", 0x0D: "45"}
            if pid in values:
                return frame("7E8", "41", pid, values[pid])
            if pid == 0x22:
                return "7E8 03 7F 01 12"
        return "NO DATA"

    def _batch(self, cmd: str) -> str:
        if self.kind == "audi" and cmd == "010C0D05":
            return "7E8 41 0C 0C 9C 0D 45 05 78"
        if self.kind == "partial" and cmd == "010C0D":
            # Only the first PID comes back. The link has to ask for the rest.
            return "7E8 41 0C 0C 9C"
        if self.kind == "sonoma":
            return "NO DATA"
        return "NO DATA"

    def _mode09(self, cmd: str) -> str:
        if self.kind == "audi" and cmd == "0900":
            return "7E8 49 00 40 00 00 00"
        if self.kind == "audi" and cmd == "0902":
            chars = " ".join(f"{ord(ch):02X}" for ch in AUDI_VIN)
            return f"7E8 49 02 01 {chars}"
        return "NO DATA"

    def _codes(self) -> str:
        if self.kind == "sonoma" and self.protocol == "2":
            return "48 6B 10 43 00 00 00 00"
        if self.kind == "audi":
            return "7E8 02 43 00"
        return "NO DATA"


def connect(kind: str) -> tuple[Link, VehicleSim]:
    sim = VehicleSim(kind)
    original = __import__("obd.link", fromlist=["serial"]).serial.Serial

    def factory(*_args, **_kwargs):
        return FakeSerial(sim)

    import obd.link as link_module

    link_module.serial.Serial = factory
    try:
        adapter = Link()
        adapter.open("COM9")
    finally:
        link_module.serial.Serial = original
    return adapter, sim


class FramingTests(unittest.TestCase):
    def test_j1850_vpw_header(self) -> None:
        messages = payloads(["48 6B 10 41 00 BE 3E A8 13"], False)
        self.assertEqual(messages[0][0], "10")
        self.assertEqual(messages[0][1][:2], bytes([0x41, 0x00]))
        self.assertIn(0x0C, supported_from_bitmap(0x00, messages[0][1]))

    def test_j1850_pwm_priority_is_not_the_service(self) -> None:
        line = ["41 6B 10 41 00 BE 1F B8 11"]
        messages = payloads(line, False)
        self.assertEqual(messages[0][1][:2], bytes([0x41, 0x00]))
        # The same line fed to the CAN framer used to become a false hit
        # because the priority byte is 0x41.
        self.assertEqual(payloads(line, True), [])
        self.assertEqual(interpret(line, None)[0][1][:2], bytes([0x41, 0x00]))

    def test_iso9141_and_kwp_headers(self) -> None:
        iso = payloads(["48 6B 10 43 01 71 00 00 00 00"], False)
        self.assertEqual(decode_codes(iso[0][1], False), ["P0171"])
        embedded = payloads(["87 F1 10 41 00 BE 1F B8 11"], False)
        self.assertEqual(embedded[0][0], "10")
        self.assertEqual(embedded[0][1][0], 0x41)
        separate = payloads(["80 F1 10 05 41 00 BE 1F B8"], False)
        self.assertEqual(separate[0][1], bytes([0x41, 0x00, 0xBE, 0x1F, 0xB8]))

    def test_can_11_and_29_bit(self) -> None:
        pci = payloads(["7E8 06 41 00 BF BE B9 93"], True)
        caf = payloads(["7E8 41 00 BF BE B9 93"], True)
        self.assertEqual(pci[0][1], caf[0][1])
        spaced = payloads(["18 DA F1 10 06 41 00 BF BE B9 93"], True)
        caf29 = payloads(["18 DA F1 10 41 00 BF BE B9 93"], True)
        packed = payloads(["18DAF110 06 41 00 BF BE B9 93"], True)
        expected = bytes([0x41, 0x00, 0xBF, 0xBE, 0xB9, 0x93])
        self.assertEqual(spaced[0][1], expected)
        self.assertEqual(caf29[0][1], expected)
        self.assertEqual(packed[0][1], expected)
        self.assertEqual(spaced[0][0], "18DAF110")

    def test_can_29_bit_multiframe(self) -> None:
        lines = [
            "18 DA F1 10 10 0C 41 0C 00 00 0D 00",
            "18 DA F1 10 21 05 37 11 00 0B 00 00",
        ]
        data = payloads(lines, True)[0][1]
        self.assertEqual(data[0], 0x41)
        self.assertEqual(data[1], 0x0C)

    def test_j1850_vin_frames_join(self) -> None:
        lines = [
            "48 6B 10 49 02 01 31 47 31 4A 43",
            "48 6B 10 49 02 02 35 34 34 34 52",
        ]
        self.assertEqual(join_info(payloads(lines, False), 0x02), "1G1JC5444R")

    def test_searching_glued_to_a_vpw_frame_is_kept(self) -> None:
        messages = payloads(["SEARCHING... 48 6B 10 41 00 BE 3E A8 13"], False)
        self.assertEqual(messages[0][1][1], 0x00)

    def test_busy_reply_does_not_count_as_unsupported(self) -> None:
        self.assertTrue(_pid_rejected(["7E8 03 7F 01 12"]))
        self.assertTrue(_pid_rejected(["48 6B 10 7F 01 11"]))
        self.assertFalse(_pid_rejected(["7E8 03 7F 01 21"]))
        self.assertFalse(_pid_rejected(["7E8 03 7F 01 78"]))
        self.assertFalse(_pid_rejected(["NO DATA"]))

    def test_protocol_number_parsing(self) -> None:
        self.assertEqual(parse_protocol_number("A6"), "6")
        self.assertEqual(parse_protocol_number("A2"), "2")
        self.assertEqual(parse_protocol_number("2"), "2")
        self.assertEqual(parse_protocol_number("AUTO"), "")
        self.assertEqual(protocol_from_description("SAE J1850 VPW"), "2")
        self.assertEqual(protocol_from_description("ISO 15765-4 (CAN 11/500)"), "6")
        self.assertEqual(protocol_from_description("ISO 14230-4 (KWP FAST)"), "5")
        self.assertEqual(protocol_from_description("ISO 15765-4 CAN 29-bit 250k"), "9")


class AdapterTests(unittest.TestCase):
    def test_sonoma_vpw_connects_without_vin_or_fuel_rail(self) -> None:
        adapter, sim = connect("sonoma")
        try:
            facts = adapter.initialize()
            self.assertEqual(facts.protocol_id, "2")
            self.assertFalse(adapter.is_can)
            self.assertEqual(facts.detected_how, "fallback")
            self.assertIn("0C", facts.supported)
            self.assertIn("0D", facts.supported)
            self.assertIn("05", facts.supported)
            self.assertNotIn("22", facts.supported)
            self.assertNotIn("23", facts.supported)
            self.assertNotIn("10", facts.supported)
            self.assertEqual(facts.vin, "")
            self.assertFalse(facts.info_supported)
            self.assertNotIn("ATAL", sim.commands)
            self.assertEqual([c for c in sim.commands if c.startswith("ATSP")], ["ATSP0", "ATSP6", "ATSP2"])
            self.assertNotIn("0902", sim.commands)
            self.assertNotIn("0904", sim.commands)
            codes = adapter.read_codes()
            self.assertFalse(codes["mil"]["on"])
            self.assertEqual(codes["stored"], [])
            self.assertNotIn("0A", sim.commands)
            adapter.read_readiness()
            self.assertNotIn("0141", sim.commands)
            readings = adapter.poll(["0C", "0D", "05", "22", "23", "10", "RV"], "us")
            by_pid = {reading.pid: reading for reading in readings}
            self.assertEqual(by_pid["0C"].text, "807 rpm")
            self.assertEqual(by_pid["0D"].text, "43 mph")
            self.assertEqual(by_pid["05"].text, "176 F")
            self.assertEqual(by_pid["RV"].text, "12.4 V")
            self.assertNotIn("22", by_pid)
            multi = [cmd for cmd in sim.commands if cmd.startswith("01") and len(cmd) > 4]
            self.assertEqual(multi, [])
            folder = tempfile.mkdtemp()
            drive = DriveLog("Sonoma", "us", ["0C", "0D", "05"], directory=folder)
            drive.add(readings)
            _fields, rows = load_csv(drive.close())
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["Engine speed (rpm)"], "807")
        finally:
            adapter.close()

    def test_explicit_negative_drops_that_pid_only(self) -> None:
        adapter, sim = connect("sonoma")
        try:
            adapter.initialize()
            adapter.facts.supported.add("22")
            readings = adapter.poll(["22", "0C"], "us")
            self.assertNotIn("22", adapter.facts.supported)
            self.assertEqual([reading.pid for reading in readings], ["0C"])
            self.assertIn("0122", sim.commands)
        finally:
            adapter.close()

    def test_saved_vpw_is_tried_before_automatic(self) -> None:
        adapter, sim = connect("sonoma")
        try:
            facts = adapter.initialize(prefer="2")
            self.assertEqual(facts.protocol_id, "2")
            self.assertEqual(facts.detected_how, "selected")
            self.assertEqual([c for c in sim.commands if c.startswith("ATSP")], ["ATSP2"])
        finally:
            adapter.close()

    def test_wrong_saved_protocol_falls_through_to_vpw(self) -> None:
        adapter, sim = connect("sonoma")
        try:
            facts = adapter.initialize(prefer="6")
            self.assertEqual(facts.protocol_id, "2")
            self.assertEqual(facts.detected_how, "fallback")
            self.assertEqual([c for c in sim.commands if c.startswith("ATSP")], ["ATSP6", "ATSP0", "ATSP2"])
        finally:
            adapter.close()

    def test_audi_can_auto_vin_and_batch(self) -> None:
        adapter, sim = connect("audi")
        try:
            facts = adapter.initialize()
            self.assertEqual(facts.protocol_id, "6")
            self.assertTrue(adapter.is_can)
            self.assertEqual(facts.detected_how, "auto")
            self.assertEqual(facts.vin, AUDI_VIN)
            self.assertEqual(model_year(facts.vin), "2005")
            self.assertTrue(facts.info_supported)
            self.assertNotIn("ATAL", sim.commands)
            self.assertEqual([c for c in sim.commands if c.startswith("ATSP")], ["ATSP0"])
            readings = adapter.poll(["0C", "0D", "05"], "us")
            self.assertEqual([reading.pid for reading in readings], ["0C", "0D", "05"])
            self.assertIn("010C0D05", sim.commands)
            self.assertNotIn("010C", sim.commands)
            self.assertEqual(readings[0].text, "807 rpm")
        finally:
            adapter.close()

    def test_partial_can_batch_falls_back_to_single_pids(self) -> None:
        adapter, _sim = connect("partial")
        try:
            adapter.initialize()
            readings = adapter.poll(["0C", "0D"], "us")
            by_pid = {reading.pid: reading.text for reading in readings}
            self.assertEqual(by_pid["0C"], "807 rpm")
            self.assertEqual(by_pid["0D"], "43 mph")
            self.assertFalse(adapter.batch_ok)
        finally:
            adapter.close()

    def test_kwp_enables_long_messages_only_after_the_bus_is_known(self) -> None:
        adapter, sim = connect("kwp")
        try:
            facts = adapter.initialize()
            self.assertEqual(facts.protocol_id, "5")
            self.assertFalse(adapter.is_can)
            self.assertIn("ATAL", sim.commands)
            self.assertLess(sim.commands.index("ATSP5"), sim.commands.index("ATAL"))
            self.assertNotIn("ATAL", sim.commands[: sim.commands.index("ATSP5")])
        finally:
            adapter.close()

    def test_nothing_answers_names_the_buses_that_were_tried(self) -> None:
        adapter, _sim = connect("dead")
        try:
            with self.assertRaises(ScanError) as caught:
                adapter.initialize()
            message = str(caught.exception)
            self.assertIn("SAE J1850 VPW", message)
            self.assertIn("CAN 11-bit 500k", message)
            self.assertIn("Automatic", message)
        finally:
            adapter.close()


if __name__ == "__main__":
    unittest.main()
