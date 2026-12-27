"""Trip tire_before / tire_after use fresh in-trip TPMS, not the parked cache."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ingest
from process import (
    _tires_around,
    connect as process_connect,
    format_ts,
    main as process_main,
    process_db,
    recompute_trip_tires,
)
from process.alerts import check_trip_end

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
VID = "car-tires"
T0 = datetime(2026, 12, 20, 21, 0, tzinfo=timezone.utc)
PSI_PER_BAR = 14.5038


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def sig(t: datetime, name: str, value) -> dict:
    return {"vehicle_id": VID, "timestamp": iso(t), "name": name, "value": value}


def tpms(t: datetime, fl: float, fr: float, rl: float, rr: float) -> list[dict]:
    return [
        sig(t, "TpmsPressureFl", fl),
        sig(t, "TpmsPressureFr", fr),
        sig(t, "TpmsPressureRl", rl),
        sig(t, "TpmsPressureRr", rr),
    ]


def cand(t: datetime, fl: float, fr: float, rl: float, rr: float):
    return (t, fl, fr, rl, rr)


def drive_span(start: datetime, minutes: int, odo0: float, km: float) -> tuple[list[dict], datetime]:
    rows = [sig(start, "Gear", "D"), sig(start, "Odometer", odo0), sig(start, "VehicleSpeed", 30.0)]
    end_drive = start + timedelta(minutes=minutes)
    rows += [
        sig(end_drive, "Odometer", odo0 + km),
        sig(end_drive, "VehicleSpeed", 0.0),
        sig(end_drive + timedelta(seconds=5), "Gear", "P"),
    ]
    return rows, end_drive + timedelta(seconds=5)


def _fn(name: str) -> str:
    i = HTML.index("function " + name + "(")
    return HTML[i:HTML.index("\n    }\n", i) + 6]


class TiresAroundTests(unittest.TestCase):
    def test_overnight_park_uses_first_and_last_fresh_readings(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=25)
        stale = (2.90, 2.90, 2.88, 2.90)
        fresh_start = (2.62, 2.63, 2.60, 2.61)
        fresh_end = (2.78, 2.79, 2.76, 2.77)
        candidates = [
            cand(start - timedelta(hours=9), *stale),
            cand(start - timedelta(seconds=4), *stale),  # wake rebroadcast at/before start
            cand(start + timedelta(seconds=8), *stale),  # echo after shift-out
            cand(start + timedelta(minutes=2), *fresh_start),
            cand(end - timedelta(minutes=1), *fresh_end),
        ]
        before, after = _tires_around(candidates, start, end)
        self.assertIsNotNone(before)
        self.assertIsNotNone(after)
        b, a = json.loads(before), json.loads(after)
        self.assertEqual(b["ts"], format_ts(start + timedelta(minutes=2)))
        self.assertAlmostEqual(b["fl"], 2.62)
        self.assertEqual(a["ts"], format_ts(end - timedelta(minutes=1)))
        self.assertAlmostEqual(a["fl"], 2.78)
        self.assertNotEqual(b["ts"], format_ts(start - timedelta(seconds=4)))

    def test_short_move_with_one_fresh_reading_sets_before_none(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=3)
        stale = (2.90, 2.90, 2.88, 2.90)
        fresh = (2.64, 2.64, 2.62, 2.63)
        candidates = [
            cand(start - timedelta(hours=8), *stale),
            cand(start + timedelta(seconds=5), *stale),
            cand(start + timedelta(minutes=2), *fresh),
        ]
        before, after = _tires_around(candidates, start, end)
        self.assertIsNone(before)
        got = json.loads(after)
        self.assertEqual(got["ts"], format_ts(start + timedelta(minutes=2)))
        self.assertAlmostEqual(got["rl"], 2.62)

    def test_no_fresh_update_leaves_both_empty(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=20)
        stale = (2.90, 2.90, 2.88, 2.90)
        candidates = [
            cand(start - timedelta(hours=8), *stale),
            cand(start - timedelta(seconds=2), *stale),
            cand(start + timedelta(seconds=6), *stale),
        ]
        self.assertEqual(_tires_around(candidates, start, end), (None, None))

    def test_back_to_back_unchanged_pressure_keeps_later_matching_readings(self) -> None:
        start = T0 + timedelta(minutes=40)
        end = start + timedelta(minutes=18)
        warm = (2.80, 2.81, 2.79, 2.80)
        candidates = [
            cand(start - timedelta(minutes=8), *warm),
            cand(start + timedelta(seconds=12), *warm),
            cand(start + timedelta(minutes=9), *warm),
            cand(end - timedelta(seconds=20), *warm),
        ]
        before, after = _tires_around(candidates, start, end)
        b, a = json.loads(before), json.loads(after)
        self.assertEqual(b["ts"], format_ts(start + timedelta(seconds=12)))
        self.assertEqual(a["ts"], format_ts(end - timedelta(seconds=20)))
        self.assertAlmostEqual(b["fr"], 2.81)
        self.assertAlmostEqual(a["fr"], 2.81)

    def test_pre_start_cache_is_never_tire_before(self) -> None:
        start = T0
        end = start + timedelta(minutes=15)
        candidates = [cand(start - timedelta(minutes=20), 2.7, 2.7, 2.7, 2.7)]
        self.assertEqual(_tires_around(candidates, start, end), (None, None))


class ProcessTripTireTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "t.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def store(self, rows: list[dict]) -> None:
        conn = ingest.connect(self.db)
        ingest.store_signals(conn, rows)
        conn.close()

    def trips(self) -> list[dict]:
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM trips ORDER BY start_ts")]
        finally:
            conn.close()

    def test_processed_overnight_trip_records_fresh_before_and_after(self) -> None:
        start = T0 + timedelta(hours=10)
        rows = [
            sig(T0, "Gear", "P"),
            sig(T0, "Odometer", 100.0),
            sig(T0, "LifetimeEnergyUsed", 10.0),
            sig(T0, "BatteryLevel", 70.0),
        ]
        rows += tpms(start - timedelta(seconds=3), 2.90, 2.90, 2.88, 2.90)
        drive, end = drive_span(start, 20, 100.0, 8.0)
        rows += drive
        rows += tpms(start + timedelta(seconds=7), 2.90, 2.90, 2.88, 2.90)
        rows += tpms(start + timedelta(minutes=2), 2.62, 2.63, 2.60, 2.61)
        rows += tpms(start + timedelta(minutes=18), 2.78, 2.79, 2.76, 2.77)
        self.store(rows)
        process_db(self.db, seed=False, now=end + timedelta(minutes=4))
        trip = self.trips()[0]
        before, after = json.loads(trip["tire_before"]), json.loads(trip["tire_after"])
        self.assertAlmostEqual(before["fl"], 2.62)
        self.assertAlmostEqual(after["fl"], 2.78)
        self.assertNotAlmostEqual(before["fl"], 2.90)

    def test_recompute_tires_updates_only_tire_columns(self) -> None:
        start = T0 + timedelta(hours=10)
        rows = [
            sig(T0, "Gear", "P"),
            sig(T0, "Odometer", 100.0),
            sig(T0, "LifetimeEnergyUsed", 10.0),
            sig(T0, "BatteryLevel", 70.0),
        ]
        rows += tpms(start - timedelta(seconds=3), 2.90, 2.90, 2.88, 2.90)
        drive, end = drive_span(start, 20, 100.0, 8.0)
        rows += drive
        rows += tpms(start + timedelta(minutes=2), 2.62, 2.63, 2.60, 2.61)
        rows += tpms(start + timedelta(minutes=18), 2.78, 2.79, 2.76, 2.77)
        self.store(rows)
        process_db(self.db, seed=False, now=end + timedelta(minutes=4))
        conn = process_connect(self.db)
        stale = json.dumps({"ts": format_ts(start - timedelta(seconds=3)), "fl": 2.90, "fr": 2.90, "rl": 2.88, "rr": 2.90})
        conn.execute("UPDATE trips SET tire_before = ?, km = 99.0", (stale,))
        conn.commit()
        n = recompute_trip_tires(conn)
        conn.commit()
        km, before_raw, after_raw = conn.execute(
            "SELECT km, tire_before, tire_after FROM trips"
        ).fetchone()
        conn.close()
        self.assertEqual(n, 1)
        self.assertAlmostEqual(km, 99.0)
        self.assertAlmostEqual(json.loads(before_raw)["fl"], 2.62)
        self.assertAlmostEqual(json.loads(after_raw)["fl"], 2.78)
        self.assertEqual(process_main(["--db", self.db, "--recompute-tires", "--no-seed"]), 0)


class TireOnlyAfterDisplayTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_only_after_card_shows_one_reading_without_arrows(self) -> None:
        src = (
            "let pressureUnit = 'psi'; const PSI_PER_BAR = 14.5038;\n"
            "function carTopSvg(){ return ''; }\n"
            + _fn("fmtTrim") + _fn("psiNum") + _fn("tirePairText") + _fn("tireCompareHtml")
            + "const after = {fl:2.64, fr:2.64, rl:2.62, rr:2.63};\n"
            "const out = {\n"
            "  card: tireCompareHtml(null, after),\n"
            "  pair: tirePairText(null, 2.64),\n"
            "  emptyBefore: tireCompareHtml({}, after)\n"
            "};\n"
            "process.stdout.write(JSON.stringify(out));"
        )
        got = json.loads(subprocess.run(
            ["node", "-e", src], capture_output=True, text=True, check=True
        ).stdout)
        psi = f"{2.64 * PSI_PER_BAR:.1f}"
        self.assertEqual(got["pair"], psi + " psi")
        self.assertNotIn("→", got["card"])
        self.assertNotIn("주행 전 → 후", got["card"])
        self.assertIn(">" + psi + " psi<", got["card"])
        self.assertNotIn("→", got["emptyBefore"])
        self.assertNotIn("주행 전 → 후", got["emptyBefore"])

    def test_trip_end_alert_shows_one_pressure_set(self) -> None:
        start = T0 + timedelta(hours=10)
        rows = [
            sig(T0, "Gear", "P"),
            sig(T0, "Odometer", 100.0),
            sig(T0, "LifetimeEnergyUsed", 10.0),
            sig(T0, "BatteryLevel", 70.0),
        ]
        rows += tpms(start - timedelta(seconds=3), 2.90, 2.90, 2.88, 2.90)
        drive, end = drive_span(start, 3, 100.0, 1.2)
        rows += drive
        rows += tpms(start + timedelta(minutes=2), 2.64, 2.64, 2.62, 2.63)
        self.store_db = tempfile.TemporaryDirectory()
        db = str(Path(self.store_db.name) / "a.db")
        conn = ingest.connect(db)
        ingest.store_signals(conn, rows)
        conn.close()
        sent: list = []

        def sender(payload):
            sent.append(payload)
            return True, "http 200"

        process_db(db, seed=False, alerts=True, now=end + timedelta(minutes=4), sender=sender)
        conn = process_connect(db)
        before, after = conn.execute("SELECT tire_before, tire_after FROM trips").fetchone()
        self.assertIsNone(before)
        self.assertIsNotNone(after)
        ends = [p for p in sent if p["kind"] == "trip_end"]
        if not ends:
            from process import _load_events
            check_trip_end(conn, VID, _load_events(conn, VID), end + timedelta(minutes=4), sender)
            ends = [p for p in sent if p["kind"] == "trip_end"]
        conn.close()
        self.store_db.cleanup()
        self.assertEqual(len(ends), 1)
        msg = ends[0]["message"]
        self.assertIn("38.3/38.3/38/38.1 psi", msg)
        self.assertNotIn("주행 전", msg)
        tire_line = next(part for part in msg.split(" · ") if part.startswith("공기압"))
        self.assertNotIn("→", tire_line)


if __name__ == "__main__":
    unittest.main()
