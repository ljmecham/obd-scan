"""Transmission fluid temperature requests, scaling, and header restore.

Mode 01 has no TFT PID. A 2012 Jeep Liberty 42RLE answers a manufacturer
request; these tests stand in for that PCM with a scripted adapter.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.link import Link, convert, payloads
from obd.packs import eval_formula, load_packs, pack_by_id, response_payload
from obd.tft import (
    CHRYSLER_CANDIDATES,
    TFT_PID,
    candidates_for,
    decode_reply,
    payload_temp_f,
    reading_from_tft,
)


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


# 180 F * 64 = 11520 = 0x2D00. 70 F * 64 = 4480 = 0x1180.
B010_180F = "7E8 05 62 B0 10 2D 00"
B010_70F = "7E8 05 62 B0 10 11 80"


class ScaleTests(unittest.TestCase):
    def test_b010_two_byte_scale_is_degrees_f(self) -> None:
        candidate = CHRYSLER_CANDIDATES[0]
        self.assertEqual(candidate.pid, "B010")
        self.assertEqual(candidate.header, "7E0")
        self.assertAlmostEqual(payload_temp_f(candidate, bytes([0x2D, 0x00])), 180.0)
        self.assertAlmostEqual(payload_temp_f(candidate, bytes([0x11, 0x80])), 70.0)
        self.assertEqual(eval_formula("AB/64", bytes([0x2D, 0x00])), 180.0)
        us = reading_from_tft(180.0, "us")
        self.assertEqual(us.pid, TFT_PID)
        self.assertEqual(us.text, "180 F")
        metric = reading_from_tft(180.0, "metric")
        self.assertEqual(metric.text, "82 C")
        self.assertEqual(convert(180, "F", "us"), (180, "F"))

    def test_insane_or_short_payloads_are_rejected(self) -> None:
        candidate = CHRYSLER_CANDIDATES[0]
        self.assertIsNone(payload_temp_f(candidate, bytes([0x2D])))
        self.assertIsNone(payload_temp_f(candidate, bytes([0xFF, 0xFF])))
        self.assertIsNone(decode_reply(["NO DATA"], True, candidate))
        self.assertIsNone(decode_reply(["7F 22 31"], True, candidate))

    def test_mode_21_and_mode_22_replies_are_parsed_on_can(self) -> None:
        frames = payloads(["7E8 05 62 B0 10 2D 00"], True)
        self.assertEqual(frames[0][1], bytes([0x62, 0xB0, 0x10, 0x2D, 0x00]))
        mode21 = payloads(["7E9 04 61 18 2D 00"], True)
        self.assertEqual(mode21[0][1], bytes([0x61, 0x18, 0x2D, 0x00]))
        payload = response_payload(["7E8 05 62 B0 10 2D 00"], True, "22", "B010")
        self.assertEqual(payload, bytes([0x2D, 0x00]))
        self.assertAlmostEqual(
            decode_reply(["7E8 05 62 B0 10 2D 00"], True, CHRYSLER_CANDIDATES[0]),
            180.0,
        )

    def test_liberty_can_asks_chrysler_first_and_sonoma_vpw_asks_gm(self) -> None:
        chrysler = candidates_for("6", "1C4PJMAK0CW123456")
        self.assertEqual(chrysler[0].pid, "B010")
        self.assertEqual(chrysler[0].header, "7E0")
        gm = candidates_for("2", "")
        self.assertEqual(gm[0].pid, "1940")
        self.assertEqual(candidates_for("3", ""), ())
        packs = load_packs()
        chrysler_pack = pack_by_id(packs, "chrysler")
        self.assertIsNotNone(chrysler_pack)
        self.assertEqual(chrysler_pack.pids[0].pid, "B010")
        self.assertEqual(eval_formula(chrysler_pack.pids[0].formula, bytes([0x2D, 0x00])), 180.0)


class ProbeTests(unittest.TestCase):
    def _can_link(self, answer) -> tuple[Link, MemPort]:
        link = Link()
        port = MemPort(answer)
        link.ser = port
        link.is_can = True
        link.protocol_id = "6"
        link.facts.vin = "1C4PJMAK0CW123456"
        link.facts.supported = {"0C", "05"}
        return link, port

    def test_liberty_b010_on_7e0_is_kept_and_the_header_is_restored(self) -> None:
        header = {"value": "7DF"}

        def answer(cmd: str) -> str:
            if cmd.startswith("ATSH"):
                header["value"] = cmd[4:]
                return "OK"
            if cmd == "3E00":
                return "7E8 02 7E 00"
            if cmd == "22B010" and header["value"] == "7E0":
                return B010_180F
            if cmd == "0105":
                return "7E8 03 41 05 78"
            return "NO DATA"

        link, port = self._can_link(answer)
        found = link.probe_tft("6", link.facts.vin)
        self.assertIsNotNone(found)
        self.assertEqual(found.pid, "B010")
        self.assertEqual(found.header, "7E0")
        self.assertIn("ATSH7E0", port.commands)
        self.assertEqual(port.commands[-1], "ATSH7DF")
        reading = link.poll_tft("us")
        self.assertIsNotNone(reading)
        self.assertEqual(reading.text, "180 F")
        self.assertEqual(port.commands[-1], "ATSH7DF")
        coolant = link.poll(["05"], "us")
        self.assertEqual(coolant[0].text, "176 F")
        self.assertEqual(link.facts.supported, {"0C", "05"})

    def test_a_miss_on_7e0_falls_through_and_still_restores_the_header(self) -> None:
        header = {"value": "7DF"}

        def answer(cmd: str) -> str:
            if cmd.startswith("ATSH"):
                header["value"] = cmd[4:]
                return "OK"
            if cmd == "3E00":
                return "NO DATA"
            if cmd == "22B010" and header["value"] == "7E1":
                return "7E9 05 62 B0 10 11 80"
            return "NO DATA"

        link, port = self._can_link(answer)
        found = link.probe_tft("6", link.facts.vin)
        self.assertIsNotNone(found)
        self.assertEqual(found.header, "7E1")
        reading = link.poll_tft("us")
        self.assertEqual(reading.text, "70 F")
        self.assertIn("ATSH7DF", port.commands)
        self.assertEqual(port.commands[-1], "ATSH7DF")

    def test_no_tft_reply_leaves_mode_01_alone_and_records_the_requests_tried(self) -> None:
        def answer(cmd: str) -> str:
            if cmd.startswith("ATSH") or cmd == "3E00":
                return "OK"
            if cmd == "010C":
                return "7E8 04 41 0C 0C 9C"
            return "NO DATA"

        link, port = self._can_link(answer)
        self.assertIsNone(link.probe_tft("6", link.facts.vin))
        self.assertIsNone(link.tft_candidate)
        self.assertIn("22B010@7E0", link.tft_note)
        self.assertIn("Mode 01 has no TFT PID", link.tft_note)
        self.assertEqual(port.commands[-1], "ATSH7DF")
        rpm = link.poll(["0C"], "us")
        self.assertEqual(rpm[0].text, "807 rpm")

    def test_gm_1940_on_vpw_scales_as_coolant_style_celsius(self) -> None:
        def answer(cmd: str) -> str:
            if cmd == "221940":
                return "48 6B 10 62 19 40 7A"
            return "NO DATA"

        link = Link()
        port = MemPort(answer)
        link.ser = port
        link.is_can = False
        link.protocol_id = "2"
        found = link.probe_tft("2", "")
        self.assertIsNotNone(found)
        self.assertEqual(found.pid, "1940")
        self.assertNotIn("ATSH7E0", port.commands)
        reading = link.poll_tft("us")
        # 0x7A - 40 = 82 C = 180 F
        self.assertEqual(reading.text, "180 F")


if __name__ == "__main__":
    unittest.main()
