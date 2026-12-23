"""OBD dashboard. Double-click scan.bat, or run this file."""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from obd.link import (  # noqa: E402
    decode_codes,
    decode_freeze_dtc,
    decode_mil,
    mode06_supported,
    parse_mode06,
    parse_pid_stream,
    payloads,
    readiness_rows,
    reading_from,
    judge_test,
)


def self_test() -> None:
    bitmap = payloads(["7E8 06 41 00 BF BE B9 93"], True)
    assert bitmap[0][1] == bytes([0x41, 0x00, 0xBF, 0xBE, 0xB9, 0x93]), bitmap

    live = payloads(
        [
            "7E8 10 0C 41 0C 00 00 0D 00",
            "7E8 21 05 37 11 00 0B 00 00",
        ],
        True,
    )
    packed = parse_pid_stream(live[0][1])
    assert packed["0C"] == bytes([0x00, 0x00]), packed
    assert packed["05"] == bytes([0x37]), packed
    assert packed["0B"] == bytes([0x00]), packed
    coolant = reading_from("05", packed["05"], "us")
    assert coolant is not None and coolant.text == "59 F", coolant
    rpm = reading_from("0C", bytes([0x13, 0x74]), "us")
    assert rpm is not None and rpm.text == "1245 rpm", rpm

    coded = payloads(["7E8 04 43 01 04 56"], True)[0][1]
    assert decode_codes(coded, True) == ["P0456"], coded
    mil = decode_mil(payloads(["7E8 06 41 01 81 07 E5 04"], True)[0][1])
    assert mil["mil"] and mil["count"] == 1
    rows = readiness_rows(bytes([0x41, 0x01, 0x81, 0x07, 0xE5, 0x04]), "since codes cleared")
    evap = next(row for row in rows if row.name == "Evaporative system")
    catalyst = next(row for row in rows if row.name == "Catalyst")
    assert evap.supported and not evap.complete
    assert catalyst.supported and catalyst.complete

    freeze = payloads(["7E8 05 42 02 00 04 56", "7E8 05 42 0C 00 13 74"], True)
    assert decode_freeze_dtc(freeze[0][1]) == "P0456"
    assert reading_from("0C", freeze[1][1][3:], "us").text == "1245 rpm"

    vin_frames = payloads(
        [
            "7E8 10 14 49 02 01 31 46 41",
            "7E8 21 4B 45 30 42 44 31 32",
            "7E8 22 33 34 35 36 37 38 39",
        ],
        True,
    )
    from obd.link import ascii_field
    assert ascii_field(vin_frames[0][1], 0x02) == "1FAKE0BD123456789"

    support = mode06_supported(payloads(["7E8 06 46 00 CC 00 00 01"], True)[0][1])
    assert support == {0x01, 0x02, 0x05, 0x06, 0x20}, support

    monitor = payloads(
        [
            "7E8 10 2E 46 02 07 0B 01 EA",
            "7E8 21 00 00 01 FD 02 08 0B",
            "7E8 22 03 37 02 D5 FF FF 02",
            "7E8 23 81 04 14 5B 00 96 FF",
            "7E8 24 FF 02 82 01 00 01 00",
            "7E8 25 00 00 0E 02 83 8A 09",
            "7E8 26 6A 00 00 09 6A 8A 09",
        ],
        True,
    )
    # The Liberty's oxygen-monitor reply is not a whole number of standard
    # 8-byte tests. Judging it produced false failures, so it must be ignored.
    assert parse_mode06(monitor[0][1]) == []
    oxygen = parse_mode06(bytes.fromhex("4602070B01EA000001FD"))
    assert oxygen, oxygen
    value, minimum, maximum, result = judge_test(*oxygen[0][2:])
    assert result == "inside limits", (value, minimum, maximum, result)
    assert value.startswith("0.490"), value
    evap = parse_mode06(bytes.fromhex("46398735000000000000"))
    assert evap and judge_test(*evap[0][2:])[3] == "not run"

    iso = payloads(["48 6B 10 43 01 71 00 00 00 00"], False)
    assert decode_codes(iso[0][1], False) == ["P0171"], iso

    # J1850 VPW (2001 GM): 3-byte header, tester address 0x6B, then the service.
    vpw = payloads(["48 6B 10 41 00 BE 3E A8 13"], False)
    assert vpw[0][0] == "10" and vpw[0][1][:2] == bytes([0x41, 0x00]), vpw
    # J1850 PWM uses priority 0x41, which must not be read as the service byte.
    pwm = payloads(["41 6B 10 41 00 BE 1F B8 11"], False)
    assert pwm[0][1][:2] == bytes([0x41, 0x00]), pwm
    assert payloads(["41 6B 10 41 00 BE 1F B8 11"], True) == []
    # KWP with a separate length byte, and 29-bit CAN with spaces (CAF on and off).
    kwp = payloads(["80 F1 10 05 41 00 BE 1F B8"], False)
    assert kwp[0][1] == bytes([0x41, 0x00, 0xBE, 0x1F, 0xB8]), kwp
    can29 = payloads(["18 DA F1 10 06 41 00 BF BE B9 93"], True)
    assert can29[0][1] == bytes([0x41, 0x00, 0xBF, 0xBE, 0xB9, 0x93]), can29
    can29_caf = payloads(["18 DA F1 10 41 00 BF BE B9 93"], True)
    assert can29_caf[0][1] == bytes([0x41, 0x00, 0xBF, 0xBE, 0xB9, 0x93]), can29_caf
    _log_test()
    _chart_test()
    from obd.link import sample_period
    assert sample_period(1) == 1.0
    assert sample_period("2") == 0.5
    assert sample_period(0) == 10.0
    assert sample_period("sweep") == 0.0
    from obd.derived import derive
    from obd.link import Reading
    from obd.speed import recommend
    boosted = derive({
        "0B": Reading("0B", "Manifold pressure", "120 kPa", 120, 0, 255),
        "33": Reading("33", "Barometric pressure", "100 kPa", 100, 70, 110),
    }, "metric", supported={"0B", "33"})
    boost = next(item for item in boosted if item.pid == "DBO")
    assert boost.number == 20, boost
    assert "std baro" not in boost.label
    assert recommend(0.2).code == "2"
    assert recommend(3.0).label == "Every sweep"
    _diagnostics_test()
    _overhaul_test()
    print("parser checks passed")


def _diagnostics_test() -> None:
    from obd.alerts import AlertChime, play_tone
    from obd.dtcs import detail
    from obd.guided import score_vacuum
    from obd.summary import format_summary

    info = detail("P0171")
    assert info["source"] == "catalog"
    assert info["causes"] and info["checks"]
    assert "cylinder 4" in detail("P0304")["explanation"]
    assert detail("P1999")["source"] == "group"
    played: list[int] = []
    chime = AlertChime(cooldown=45, player=lambda: played.append(1))
    assert chime.notify("coolant", now=0)
    assert not chime.notify("coolant", now=10)
    assert chime.notify("coolant", now=45)
    assert chime.notify("charging", now=10)
    assert play_tone(None) == "silent"
    leak = score_vacuum(
        [{"rpm": 800, "total": 18} for _ in range(6)] + [{"rpm": 2500, "total": 3} for _ in range(5)]
    )
    assert leak["verdict"] == "Suspected Vacuum Leak", leak
    text = format_summary(
        vehicle_name="Jeep Liberty",
        vin="1C4PJMAK0CW123456",
        protocol="ISO 15765-4 CAN",
        codes={"mil": {"on": True, "count": 1}, "stored": [{"code": "P0456", "description": "very small leak"}], "pending": [], "permanent": []},
    )
    assert "Jeep Liberty" in text and "P0456" in text


def _overhaul_test() -> None:
    from obd.catalog import category_for, preset_pids
    from obd.dipstick import target_mm
    from obd.layout import gauge_columns, picker_columns
    from obd.presets import starter_vehicle
    from obd.session import SessionStats

    assert abs(target_mm(70) - 23.0) < 1e-6
    assert abs(target_mm(200) - 76.0) < 1e-6
    assert target_mm(40) is None
    assert starter_vehicle("liberty-2012")["tft_helper"] == "42rle"
    assert starter_vehicle("sonoma-2001")["protocol"] == "2"
    assert category_for("TFT") == "Transmission"
    assert preset_pids("warmup", ["05", "TFT"]) == ["TFT", "05"]
    assert gauge_columns(1280) >= 4
    assert picker_columns(980) >= 3
    from obd.vin import clean_vin, offline_decode
    from obd.library import log_filename
    assert clean_vin("1C4PJMAK0CW123456") == "1C4PJMAK0CW123456"
    assert offline_decode("1C4PJMAK0CW123456")["model"] == "Liberty"
    assert log_filename("2012 Jeep Liberty", "2026-12-22_14-30-00").startswith("2012-jeep-liberty_")
    stats = SessionStats()
    stats.note("0C", 800)
    stats.note("0C", 1200)
    assert stats.get("0C")["max"] == 1200


def _log_test() -> None:
    import tempfile

    from obd.link import Reading
    from obd.logbook import DriveLog, decimate, load_csv, series_points

    folder = tempfile.mkdtemp()
    drive = DriveLog("Audi", "us", ["0C", "05", "11"], directory=folder)
    drive.add([
        Reading("0C", "Engine speed", "800 rpm", 800, 0, 6000),
        Reading("05", "Coolant", "190 F", 190, -20, 260),
        Reading("11", "Throttle", "18 %", 18, 0, 100),
    ])
    drive.add([
        Reading("0C", "Engine speed", "0 rpm", 0, 0, 6000),
        Reading("05", "Coolant", "210 F", 210, -20, 260),
        Reading("11", "Throttle", "0 %", 0, 0, 100),
    ])
    path = drive.close()
    _fields, rows = load_csv(path)
    coolant = series_points(rows, "Coolant (F)")
    throttle = series_points(rows, "Throttle (%)")
    assert [point[1] for point in coolant] == [190.0, 210.0], coolant
    assert [point[1] for point in throttle] == [18.0, 0.0], throttle
    dense = [(index * 0.05, float(index % 50)) for index in range(4000)]
    reduced = decimate(dense, 80)
    assert len(reduced) < len(dense)
    assert max(point[1] for point in reduced) == max(point[1] for point in dense)
    assert min(point[1] for point in reduced) == min(point[1] for point in dense)


def _chart_test() -> None:
    import os
    import tempfile
    import tkinter as tk

    from obd.chart import ChartPage

    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "drive.csv")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write("time_s,iso,Coolant (F),Throttle (%)\n")
        for index in range(11):
            handle.write(f"{index * 30},2026-01-01T00:00:{index:02d},{180 + index},{index * 5}\n")
    root = tk.Tk()
    root.geometry("1000x700+0+0")
    frame = tk.Frame(root)
    frame.pack(fill="both", expand=True)
    page = ChartPage(frame, lambda parent, text, command: tk.Button(parent, text=text, command=command))
    page.load(path)
    root.update()
    texts = []
    for item in page.plot.find_all():
        if page.plot.type(item) == "text":
            texts.append(page.plot.itemcget(item, "text"))
    joined = " ".join(texts)
    assert "Time" in joined, texts
    assert "Coolant (F)" in joined, texts
    assert any(piece.replace(".", "", 1).isdigit() for piece in joined.split()), texts
    legend = " ".join(child.cget("text") for child in page.legend.winfo_children() if isinstance(child, tk.Label))
    assert "Coolant (F)" in legend, legend
    page.channel.set("Throttle (%)")
    page.draw()
    texts = [page.plot.itemcget(item, "text") for item in page.plot.find_all() if page.plot.type(item) == "text"]
    assert "Throttle (%)" in " ".join(texts)
    root.destroy()


def drive(port: str) -> int:
    from obd.garage import model_year
    from obd.link import Link, ScanError

    adapter = Link()
    try:
        adapter.open(port)
        facts = adapter.initialize()
        codes = adapter.read_codes()
        ready = adapter.read_readiness()
        freeze_code, freeze = adapter.read_freeze("us")
        sample = adapter.poll(["0C", "0D", "05", "0B", "11", "42", "33", "2F", "06", "RV"], "us")
    except ScanError as exc:
        print(exc)
        adapter.close()
        return 1

    print(facts.adapter)
    print(facts.protocol)
    print(f"VIN {facts.vin}  year {model_year(facts.vin)}")
    print(f"module {facts.module}")
    print(f"calibration {facts.calibration}")
    print(f"voltage {facts.voltage}")
    print(f"MIL {codes['mil']}")
    for name in ("stored", "pending", "permanent"):
        print(name, ", ".join(hit.code for hit in codes[name]) or "(none)")
    incomplete = [row.name for row in ready if row.cycle.startswith("since") and row.supported and not row.complete]
    print("not complete since clear:", ", ".join(incomplete) or "(none)")
    print(f"freeze {freeze_code}")
    for reading in freeze:
        print(f"  {reading.label}: {reading.text}")
    print("live")
    for reading in sample:
        print(f"  {reading.label}: {reading.text}")
    stored = {hit.code for hit in codes["stored"]}
    adapter.close()
    if "P0456" not in stored or not facts.vin.startswith("1C4"):
        print("DRIVE CHECK FAILED")
        return 1
    print("drive check passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="OBD dashboard for an OBDLink EX.")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--drive", action="store_true", help="connect once and print a report")
    parser.add_argument("--port", default="COM3")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if args.drive:
        return drive(args.port)
    from obd.app import run
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
