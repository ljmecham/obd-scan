"""VIN decode, auto-profile creation, log naming/library, and GitHub log push."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from subprocess import CompletedProcess

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obd.garage import adopt_or_create
from obd.gitlogs import GitLogError, github_url, push_logs
from obd.library import format_duration, list_logs, log_filename, summarize_log, write_sidecar
from obd.link import join_info, payloads
from obd.logbook import DriveLog, load_csv
from obd.vin import clean_vin, decode_vin, offline_decode, parse_nhtsa, profile_slug


LIBERTY_VIN = "1C4PJMAK0CW123456"
AUDI_VIN = "WAUZZZ8E55A123456"


class VinParseTests(unittest.TestCase):
    def test_can_multiframe_vin_is_reassembled_and_cleaned(self) -> None:
        lines = [
            "7E8 10 14 49 02 01 31 43 34",
            "7E8 21 50 4A 4D 41 4B 30 43",
            "7E8 22 57 31 32 33 34 35 36",
        ]
        messages = payloads(lines, True)
        vin = clean_vin(join_info(messages, 0x02))
        self.assertEqual(vin, LIBERTY_VIN)

    def test_offline_decode_names_a_2012_liberty_without_wifi(self) -> None:
        info = offline_decode(LIBERTY_VIN)
        self.assertEqual(info["year"], "2012")
        self.assertEqual(info["make"], "Jeep")
        self.assertEqual(info["model"], "Liberty")
        self.assertEqual(info["displacement_l"], "3.7")
        self.assertIn("2012 Jeep Liberty", info["name"])
        self.assertEqual(info["source"], "offline")

    def test_nhtsa_payload_and_cache_are_used_before_the_network(self) -> None:
        payload = {
            "Results": [{
                "Make": "JEEP",
                "Model": "Liberty",
                "ModelYear": "2012",
                "DisplacementL": "3.7",
                "EngineCylinders": "6",
            }]
        }
        parsed = parse_nhtsa(payload, LIBERTY_VIN)
        self.assertEqual(parsed["name"], "2012 Jeep Liberty 3.7L 6 cyl")

        class FakeResponse:
            def read(self):
                return json.dumps(payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        calls = []

        def opener(request, timeout=0):
            calls.append(timeout)
            return FakeResponse()

        cache = {}
        first = decode_vin(LIBERTY_VIN, online=True, opener=opener, cache=cache)
        self.assertEqual(first["source"], "nhtsa")
        self.assertEqual(first["model"], "Liberty")
        self.assertEqual(len(calls), 1)
        second = decode_vin(LIBERTY_VIN, online=True, opener=opener, cache=cache)
        self.assertEqual(second["make"], "Jeep")
        self.assertEqual(len(calls), 1)

    def test_offline_mode_skips_nhtsa(self) -> None:
        def opener(*_args, **_kwargs):
            raise AssertionError("offline decode must not call NHTSA")

        info = decode_vin(LIBERTY_VIN, online=False, opener=opener, cache={})
        self.assertEqual(info["source"], "offline")
        self.assertEqual(info["make"], "Jeep")


class AutoProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        import obd.garage as garage

        self.garage = garage
        self.folder = tempfile.mkdtemp()
        self._original = garage.garage_path
        garage.garage_path = lambda: os.path.join(self.folder, "garage.json")

    def tearDown(self) -> None:
        self.garage.garage_path = self._original

    def test_matching_vin_switches_and_a_new_vin_creates_a_profile(self) -> None:
        data = {
            "active": "liberty",
            "vehicles": [
                {"id": "liberty", "name": "2012 Jeep Liberty 3.7L 42RLE", "vin": "", "preset": "liberty-2012", "dashboard": ["0C"]},
                {"id": "sonoma", "name": "2001 GMC Sonoma 4.3L 4L60E", "vin": "", "preset": "sonoma-2001", "dashboard": ["05"]},
            ],
        }
        vehicle, note = adopt_or_create(data, LIBERTY_VIN, "6", {"0C", "05"}, offline_decode(LIBERTY_VIN))
        self.assertEqual(note, "identified")
        self.assertEqual(vehicle["id"], "liberty")
        self.assertEqual(vehicle["vin"], LIBERTY_VIN)
        self.assertEqual(vehicle["tft_helper"], "42rle")

        data["active"] = "sonoma"
        created, note = adopt_or_create(data, AUDI_VIN, "6", {"0C"}, offline_decode(AUDI_VIN))
        self.assertEqual(note, "created")
        self.assertEqual(created["vin"], AUDI_VIN)
        self.assertEqual(data["active"], created["id"])
        self.assertTrue(any(item["id"] == "sonoma" for item in data["vehicles"]))

        data["active"] = "sonoma"
        matched, note = adopt_or_create(data, LIBERTY_VIN, "6", {"0C"}, offline_decode(LIBERTY_VIN))
        self.assertEqual(note, "switched")
        self.assertEqual(matched["id"], "liberty")

    def test_empty_liberty_profile_is_found_even_when_sonoma_is_selected(self) -> None:
        data = {
            "active": "sonoma",
            "vehicles": [
                {"id": "liberty", "name": "2012 Jeep Liberty 3.7L 42RLE", "vin": "", "preset": "liberty-2012", "dashboard": ["0C"]},
                {"id": "sonoma", "name": "2001 GMC Sonoma 4.3L 4L60E", "vin": "", "preset": "sonoma-2001", "dashboard": ["05"]},
            ],
        }
        vehicle, note = adopt_or_create(data, LIBERTY_VIN, "6", {"0C"}, offline_decode(LIBERTY_VIN))
        self.assertEqual(note, "switched")
        self.assertEqual(vehicle["id"], "liberty")
        self.assertEqual(vehicle["vin"], LIBERTY_VIN)
        self.assertEqual(len(data["vehicles"]), 2)

    def test_missing_vin_keeps_fingerprint_matching(self) -> None:
        data = {
            "active": "sonoma",
            "vehicles": [
                {"id": "sonoma", "name": "Sonoma", "vin": "", "fingerprint": "2|0C,0D", "dashboard": ["0C"]},
            ],
        }
        vehicle, note = adopt_or_create(data, "", "2", {"0C", "0D"})
        self.assertEqual(vehicle["id"], "sonoma")
        self.assertEqual(note, "")


class LogLibraryTests(unittest.TestCase):
    def test_log_name_sidecar_and_library_stats(self) -> None:
        folder = tempfile.mkdtemp()
        drive = DriveLog(
            "2012 Jeep Liberty 3.7L",
            "us",
            ["0C", "05", "RV"],
            directory=folder,
            meta={"vin": LIBERTY_VIN, "year": "2012", "make": "Jeep", "model": "Liberty", "vehicle": "2012 Jeep Liberty 3.7L"},
        )
        self.assertTrue(os.path.basename(drive.path).startswith("2012-jeep-liberty-3-7l_"))
        self.assertTrue(drive.path.endswith(".csv"))
        from obd.link import Reading

        drive.add([
            Reading("0C", "Engine speed", "800 rpm", 800, 0, 6000),
            Reading("05", "Coolant", "180 F", 180, -20, 260),
            Reading("RV", "Battery", "14.0 V", 14.0, 8, 16),
        ])
        drive.add([
            Reading("0C", "Engine speed", "1200 rpm", 1200, 0, 6000),
            Reading("05", "Coolant", "190 F", 190, -20, 260),
            Reading("RV", "Battery", "14.2 V", 14.2, 8, 16),
        ])
        path = drive.close()
        with open(os.path.splitext(path)[0] + ".json", encoding="utf-8") as handle:
            sidecar = json.loads(handle.read())
        self.assertEqual(sidecar["vin"], LIBERTY_VIN)
        self.assertEqual(sidecar["samples"], 2)
        summary = summarize_log(path)
        self.assertEqual(summary["samples"], 2)
        self.assertEqual(summary["stats"]["coolant"]["min"], 180)
        self.assertEqual(summary["stats"]["rpm"]["max"], 1200)
        listed = list_logs(folder)
        self.assertEqual(len(listed), 1)
        self.assertEqual(log_filename("2012 Jeep Liberty", "2026-12-22_14-30-00"), "2012-jeep-liberty_2026-12-22_14-30-00.csv")
        self.assertEqual(profile_slug("2012 Jeep Liberty 3.7L"), "2012-jeep-liberty-3-7l")
        self.assertEqual(format_duration(4.2), "4.2s")
        self.assertEqual(format_duration(75), "1:15")
        _fields, rows = load_csv(path)
        self.assertEqual(len(rows), 2)


class GitPushTests(unittest.TestCase):
    def test_github_url_from_https_and_ssh_remotes(self) -> None:
        self.assertEqual(
            github_url("https://github.com/ljmecham/obd-scan.git"),
            "https://github.com/ljmecham/obd-scan/tree/drive-logs",
        )
        self.assertEqual(
            github_url("git@github.com:ljmecham/obd-scan.git"),
            "https://github.com/ljmecham/obd-scan/tree/drive-logs",
        )

    def test_push_uses_a_separate_worktree_and_never_commits_on_main(self) -> None:
        folder = tempfile.mkdtemp()
        repo = os.path.join(folder, "repo")
        worktree = os.path.join(folder, "logs-branch")
        os.makedirs(repo)
        log = os.path.join(folder, "2012-jeep-liberty_2026-12-22_14-30-00.csv")
        with open(log, "w", encoding="utf-8") as handle:
            handle.write("time_s,Coolant (F)\n0,180\n")
        write_sidecar(log, {"vin": LIBERTY_VIN, "vehicle": "2012 Jeep Liberty"})

        calls = []

        def runner(args, cwd=None, capture_output=True, text=True, timeout=0):
            calls.append((tuple(args), cwd))
            stdout = ""
            code = 0
            if args[:3] == ["git", "remote", "get-url"]:
                stdout = "https://github.com/ljmecham/obd-scan.git\n"
            elif args[:3] == ["git", "clone", "--branch"]:
                return CompletedProcess(args, 1, "", "Remote branch drive-logs not found")
            elif args[:2] == ["git", "clone"]:
                os.makedirs(worktree, exist_ok=True)
                os.makedirs(os.path.join(worktree, ".git"), exist_ok=True)
            elif args[:3] == ["git", "status", "--porcelain"]:
                stdout = "A  2012-jeep-liberty/2012-jeep-liberty_2026-12-22_14-30-00.csv\n"
            elif args[:2] == ["git", "rev-parse"]:
                stdout = "abc123def456\n"
            elif "commit" in args and cwd == repo:
                raise AssertionError("must not commit on main")
            return CompletedProcess(args, code, stdout, "")

        result = push_logs([log], note="Liberty warmup", repo=repo, worktree=worktree, runner=runner)
        self.assertEqual(result["commit"], "abc123def456")
        self.assertIn("drive-logs", result["url"])
        self.assertTrue(any(call[0][:3] == ("git", "checkout", "--orphan") for call in calls))
        self.assertTrue(any(call[0][:3] == ("git", "push", "-u") for call in calls))
        self.assertFalse(any(call[1] == repo and "commit" in call[0] for call in calls))
        copied = os.path.join(worktree, "2012-jeep-liberty", os.path.basename(log))
        self.assertTrue(os.path.exists(copied))

    def test_missing_logs_raise_a_clear_error(self) -> None:
        with self.assertRaises(GitLogError):
            push_logs([], repo=tempfile.mkdtemp(), worktree=tempfile.mkdtemp(), runner=lambda *a, **k: CompletedProcess(a, 0, "", ""))


if __name__ == "__main__":
    unittest.main()
