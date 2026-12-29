"""Trip tire_before / tire_after: pre-start reading before, first post-park batch after."""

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
from ledger.tires import estimate_bar
from process import (
    Events,
    _tires_around,
    _trip_tires,
    connect as process_connect,
    format_ts,
    main as process_main,
    parse_ts,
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


def events_from(rows: list[dict]) -> Events:
    parsed = [(parse_ts(r["timestamp"]), r["name"], r["value"]) for r in rows]
    parsed.sort(key=lambda item: (item[0], item[1]))
    return Events(parsed)


def wheel(t: datetime, name: str, value: float) -> dict:
    return sig(t, name, value)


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


def parked_wake_drive(
    start: datetime,
    minutes: int,
    *,
    sleep_at: datetime | None = None,
    wake_tpms: tuple[float, float, float, float] | None = None,
    wake_at: datetime | None = None,
    post_tpms: tuple[float, float, float, float] | None = None,
    post_at: datetime | None = None,
    later_tpms: tuple[float, float, float, float] | None = None,
    later_at: datetime | None = None,
    odo0: float = 100.0,
    km: float = 8.0,
) -> tuple[list[dict], datetime]:
    sleep_at = sleep_at or (start - timedelta(hours=8))
    rows = [
        sig(sleep_at, "Gear", "P"),
        sig(sleep_at, "Odometer", odo0),
        sig(sleep_at, "LifetimeEnergyUsed", 10.0),
        sig(sleep_at, "BatteryLevel", 70.0),
    ]
    if wake_tpms is not None:
        wake_at = wake_at or (start - timedelta(minutes=3))
        rows += [sig(wake_at, "Gear", "P"), sig(wake_at, "BatteryLevel", 70.0)]
        rows += tpms(wake_at, *wake_tpms)
    drive, end = drive_span(start, minutes, odo0, km)
    rows += drive
    if post_tpms is not None:
        post_at = post_at or (end + timedelta(minutes=2))
        rows += tpms(post_at, *post_tpms)
    if later_tpms is not None:
        later_at = later_at or (end + timedelta(minutes=15))
        rows += tpms(later_at, *later_tpms)
    return rows, end


class TiresAroundTests(unittest.TestCase):
    def test_wake_before_and_first_post_park_after(self) -> None:
        start = T0 + timedelta(hours=10)
        cold = (2.62, 2.63, 2.60, 2.61)
        warm = (2.78, 2.79, 2.76, 2.77)
        later = (2.74, 2.75, 2.72, 2.73)
        rows, end = parked_wake_drive(
            start, 25, wake_tpms=cold, post_tpms=warm, later_tpms=later
        )
        before, after = _trip_tires(events_from(rows), start, end)
        b, a = json.loads(before), json.loads(after)
        self.assertEqual(b["ts"], format_ts(start - timedelta(minutes=3)))
        self.assertAlmostEqual(b["fl"], 2.62)
        self.assertEqual(a["ts"], format_ts(end + timedelta(minutes=2)))
        self.assertAlmostEqual(a["fl"], 2.78)
        self.assertNotAlmostEqual(a["fl"], 2.74)

    def test_second_post_park_batch_is_not_after(self) -> None:
        start = T0 + timedelta(hours=10)
        rows, end = parked_wake_drive(
            start,
            22,
            wake_tpms=(2.70, 2.70, 2.68, 2.69),
            post_tpms=(2.84, 2.83, 2.82, 2.84),
            later_tpms=(2.80, 2.80, 2.79, 2.80),
        )
        before, after = _trip_tires(events_from(rows), start, end)
        self.assertAlmostEqual(json.loads(before)["fl"], 2.70)
        got = json.loads(after)
        self.assertEqual(got["ts"], format_ts(end + timedelta(minutes=2)))
        self.assertAlmostEqual(got["rl"], 2.82)

    def test_cached_reading_three_minutes_before_start_is_tire_before(self) -> None:
        start = T0 + timedelta(hours=10)
        stale = (2.90, 2.90, 2.88, 2.90)
        warm = (2.84, 2.83, 2.82, 2.84)
        sleep_at = start - timedelta(hours=8)
        rows = [
            sig(sleep_at, "Gear", "P"),
            *tpms(sleep_at, *stale),
            sig(start - timedelta(minutes=3), "Gear", "P"),
            *tpms(start - timedelta(minutes=3), *stale),
        ]
        drive, end = drive_span(start, 20, 100.0, 8.0)
        rows += drive
        rows += tpms(end + timedelta(minutes=2), *warm)
        before, after = _trip_tires(events_from(rows), start, end)
        got_before = json.loads(before)
        self.assertEqual(got_before["ts"], format_ts(start - timedelta(minutes=3)))
        self.assertAlmostEqual(got_before["fl"], 2.90)
        got = json.loads(after)
        self.assertEqual(got["ts"], format_ts(end + timedelta(minutes=2)))
        self.assertAlmostEqual(got["fl"], 2.84)

    def test_two_post_park_batches_without_wake_reading_do_not_pair_as_before_after(self) -> None:
        start = T0 + timedelta(hours=10)
        sleep_at = start - timedelta(hours=8)
        rows = [sig(sleep_at, "Gear", "P")]
        drive, end = drive_span(start, 20, 100.0, 8.0)
        rows += drive
        rows += tpms(end + timedelta(minutes=2), 2.84, 2.83, 2.82, 2.84)
        rows += tpms(end + timedelta(minutes=16), 2.81, 2.80, 2.79, 2.81)
        before, after = _trip_tires(events_from(rows), start, end)
        self.assertIsNone(before)
        got = json.loads(after)
        self.assertEqual(got["ts"], format_ts(end + timedelta(minutes=2)))
        self.assertAlmostEqual(got["fl"], 2.84)

    def test_wake_reading_forty_one_minutes_before_start_is_tire_before(self) -> None:
        start = T0 + timedelta(hours=10)
        rows, end = parked_wake_drive(
            start,
            20,
            wake_tpms=(2.62, 2.63, 2.60, 2.61),
            wake_at=start - timedelta(minutes=41),
            post_tpms=(2.78, 2.79, 2.76, 2.77),
        )
        before, after = _trip_tires(events_from(rows), start, end)
        got = json.loads(before)
        self.assertEqual(got["ts"], format_ts(start - timedelta(minutes=41)))
        self.assertAlmostEqual(got["fl"], 2.62)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.78)

    def test_three_hour_old_reading_with_six_degree_drop_is_adjusted_down(self) -> None:
        start = T0 + timedelta(hours=10)
        measured = (2.90, 2.88, 2.86, 2.89)
        rows, end = parked_wake_drive(
            start,
            20,
            wake_tpms=measured,
            wake_at=start - timedelta(hours=3),
            post_tpms=(2.78, 2.79, 2.76, 2.77),
        )
        rows += [
            sig(start - timedelta(hours=3), "OutsideTemp", 12.0),
            sig(start, "OutsideTemp", 6.0),
        ]
        before, after = _trip_tires(events_from(rows), start, end)
        got = json.loads(before)
        self.assertEqual(got["ts"], format_ts(start - timedelta(hours=3)))
        for wheel, bar in zip(("fl", "fr", "rl", "rr"), measured):
            expected = estimate_bar(bar, 12.0, 6.0)
            self.assertIsNotNone(expected)
            self.assertLess(expected, bar)
            self.assertAlmostEqual(got[wheel], expected)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.78)

    def test_three_hour_old_reading_with_small_temp_change_stays_unadjusted(self) -> None:
        start = T0 + timedelta(hours=10)
        measured = (2.90, 2.88, 2.86, 2.89)
        rows, end = parked_wake_drive(
            start,
            20,
            wake_tpms=measured,
            wake_at=start - timedelta(hours=3),
            post_tpms=(2.78, 2.79, 2.76, 2.77),
        )
        rows += [
            sig(start - timedelta(hours=3), "OutsideTemp", 12.0),
            sig(start, "OutsideTemp", 10.5),
        ]
        before, after = _trip_tires(events_from(rows), start, end)
        got = json.loads(before)
        self.assertEqual(got["ts"], format_ts(start - timedelta(hours=3)))
        self.assertAlmostEqual(got["fl"], 2.90)
        self.assertAlmostEqual(got["rl"], 2.86)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.78)

    def test_reading_within_sixty_minutes_keeps_unadjusted_before(self) -> None:
        start = T0 + timedelta(hours=10)
        measured = (2.62, 2.63, 2.60, 2.61)
        rows, end = parked_wake_drive(
            start,
            20,
            wake_tpms=measured,
            wake_at=start - timedelta(minutes=20),
            post_tpms=(2.78, 2.79, 2.76, 2.77),
        )
        rows += [
            sig(start - timedelta(minutes=20), "OutsideTemp", 12.0),
            sig(start, "OutsideTemp", 6.0),
        ]
        before, after = _trip_tires(events_from(rows), start, end)
        got = json.loads(before)
        self.assertEqual(got["ts"], format_ts(start - timedelta(minutes=20)))
        self.assertAlmostEqual(got["fl"], 2.62)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.78)

    def test_no_prior_parked_reading_keeps_fallback(self) -> None:
        start = T0 + timedelta(hours=10)
        rows = [sig(start - timedelta(hours=8), "Gear", "P")]
        drive, end = drive_span(start, 20, 100.0, 8.0)
        rows += drive
        rows += tpms(end + timedelta(minutes=2), 2.78, 2.79, 2.76, 2.77)
        before, after = _trip_tires(events_from(rows), start, end)
        self.assertIsNone(before)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.78)

    def test_previous_trip_post_park_batch_is_next_before(self) -> None:
        first_start = T0 + timedelta(hours=10)
        first_rows, first_end = parked_wake_drive(
            first_start,
            18,
            wake_tpms=(2.62, 2.63, 2.60, 2.61),
        )
        second_start = first_end + timedelta(minutes=7)
        post_at = second_start - timedelta(minutes=6)
        rows = first_rows + tpms(post_at, 2.80, 2.81, 2.79, 2.80)
        second_drive, second_end = drive_span(second_start, 16, 108.0, 7.0)
        rows += second_drive
        rows += tpms(second_end + timedelta(minutes=2), 2.86, 2.85, 2.84, 2.86)
        _first_before, first_after = _trip_tires(events_from(rows), first_start, first_end)
        self.assertEqual(json.loads(first_after)["ts"], format_ts(post_at))
        before, after = _trip_tires(events_from(rows), second_start, second_end)
        got = json.loads(before)
        self.assertEqual(got["ts"], format_ts(post_at))
        self.assertAlmostEqual(got["fl"], 2.80)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.86)

    def test_reading_before_previous_trip_end_is_not_tire_before(self) -> None:
        first_start = T0 + timedelta(hours=10)
        first_rows, first_end = parked_wake_drive(
            first_start,
            18,
            wake_tpms=(2.62, 2.63, 2.60, 2.61),
        )
        first_rows += tpms(first_end - timedelta(minutes=1), 2.70, 2.71, 2.69, 2.70)
        second_start = first_end + timedelta(minutes=20)
        second_drive, second_end = drive_span(second_start, 16, 108.0, 7.0)
        rows = first_rows + second_drive
        rows += tpms(second_end + timedelta(minutes=2), 2.86, 2.85, 2.84, 2.86)
        before, after = _trip_tires(events_from(rows), second_start, second_end)
        self.assertIsNone(before)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.86)

    def test_short_move_with_one_fresh_reading_sets_before_none(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=3)
        stale = (2.90, 2.90, 2.88, 2.90)
        fresh = (2.64, 2.64, 2.62, 2.63)
        candidates = [
            cand(start + timedelta(minutes=2), *fresh),
        ]
        before, after = _tires_around(candidates, start, end)
        self.assertIsNone(before)
        got = json.loads(after)
        self.assertEqual(got["ts"], format_ts(start + timedelta(minutes=2)))
        self.assertAlmostEqual(got["rl"], 2.62)

    def test_in_trip_fallback_keeps_first_and_last_when_no_wake_or_park_batch(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=25)
        stale = (2.90, 2.90, 2.88, 2.90)
        fresh_start = (2.62, 2.63, 2.60, 2.61)
        fresh_end = (2.78, 2.79, 2.76, 2.77)
        candidates = [
            cand(start + timedelta(minutes=2), *fresh_start),
            cand(end - timedelta(minutes=1), *fresh_end),
        ]
        before, after = _tires_around(candidates, start, end)
        b, a = json.loads(before), json.loads(after)
        self.assertEqual(b["ts"], format_ts(start + timedelta(minutes=2)))
        self.assertAlmostEqual(b["fl"], 2.62)
        self.assertEqual(a["ts"], format_ts(end - timedelta(minutes=1)))
        self.assertAlmostEqual(a["fl"], 2.78)

    def test_staggered_wake_burst_waits_for_all_four_wheels(self) -> None:
        start = T0 + timedelta(hours=10)
        sleep_at = start - timedelta(hours=8)
        wake = start - timedelta(minutes=4)
        rows = [
            sig(sleep_at, "Gear", "P"),
            *tpms(sleep_at, 2.90, 2.90, 2.88, 2.90),
            sig(wake, "Gear", "P"),
            wheel(wake, "TpmsPressureFl", 2.75),
            wheel(wake + timedelta(seconds=1), "TpmsPressureFr", 2.77),
            wheel(wake + timedelta(seconds=2), "TpmsPressureRr", 2.80),
            wheel(wake + timedelta(seconds=30), "TpmsPressureRl", 2.74),
        ]
        drive, end = drive_span(start, 20, 100.0, 8.0)
        rows += drive
        rows += tpms(end + timedelta(minutes=2), 2.82, 2.83, 2.81, 2.84)
        before, after = _trip_tires(events_from(rows), start, end)
        b = json.loads(before)
        self.assertEqual(b["ts"], format_ts(wake + timedelta(seconds=30)))
        self.assertAlmostEqual(b["fl"], 2.75)
        self.assertAlmostEqual(b["rl"], 2.74)
        self.assertNotAlmostEqual(b["rl"], 2.88)
        self.assertAlmostEqual(json.loads(after)["rl"], 2.81)

    def test_staggered_start_burst_waits_for_all_four_wheels(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=25)
        sleep_at = start - timedelta(hours=8)
        rows = [sig(sleep_at, "Gear", "P")]
        # FL/FR/RR arrive first; RL still holds the parked 2.88 until +210s.
        rows += [
            wheel(start + timedelta(seconds=180), "TpmsPressureFl", 2.75),
            wheel(start + timedelta(seconds=181), "TpmsPressureFr", 2.77),
            wheel(start + timedelta(seconds=182), "TpmsPressureRr", 2.80),
            wheel(start + timedelta(seconds=210), "TpmsPressureRl", 2.75),
        ]
        rows += tpms(end - timedelta(minutes=1), 2.82, 2.83, 2.81, 2.84)
        before, after = _trip_tires(events_from(rows), start, end)
        b, a = json.loads(before), json.loads(after)
        self.assertEqual(b["ts"], format_ts(start + timedelta(seconds=210)))
        self.assertAlmostEqual(b["fl"], 2.75)
        self.assertAlmostEqual(b["fr"], 2.77)
        self.assertAlmostEqual(b["rl"], 2.75)
        self.assertAlmostEqual(b["rr"], 2.80)
        self.assertNotAlmostEqual(b["rl"], 2.88)
        self.assertEqual(a["ts"], format_ts(end - timedelta(minutes=1)))
        self.assertAlmostEqual(a["rl"], 2.81)

    def test_short_trip_one_staggered_burst_is_after_only(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=3)
        sleep_at = start - timedelta(hours=8)
        rows = [sig(sleep_at, "Gear", "P")]
        rows += [
            wheel(start + timedelta(seconds=40), "TpmsPressureFl", 2.70),
            wheel(start + timedelta(seconds=41), "TpmsPressureFr", 2.71),
            wheel(start + timedelta(seconds=42), "TpmsPressureRr", 2.72),
            wheel(start + timedelta(seconds=70), "TpmsPressureRl", 2.69),
        ]
        before, after = _trip_tires(events_from(rows), start, end)
        self.assertIsNone(before)
        got = json.loads(after)
        self.assertEqual(got["ts"], format_ts(start + timedelta(seconds=70)))
        self.assertAlmostEqual(got["fl"], 2.70)
        self.assertAlmostEqual(got["rl"], 2.69)
        self.assertNotAlmostEqual(got["rl"], 2.88)

    def test_missing_wheel_does_not_leak_parked_cache(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=20)
        sleep_at = start - timedelta(hours=8)
        rows = [sig(sleep_at, "Gear", "P")]
        rows += [
            wheel(start + timedelta(minutes=2), "TpmsPressureFl", 2.70),
            wheel(start + timedelta(minutes=2, seconds=1), "TpmsPressureFr", 2.71),
            wheel(start + timedelta(minutes=2, seconds=2), "TpmsPressureRr", 2.72),
            wheel(end - timedelta(minutes=1), "TpmsPressureFl", 2.80),
            wheel(end - timedelta(minutes=1), "TpmsPressureFr", 2.81),
            wheel(end - timedelta(minutes=1), "TpmsPressureRr", 2.82),
        ]
        before, after = _trip_tires(events_from(rows), start, end)
        self.assertIsNone(before)
        self.assertIsNone(after)

    def test_identical_rebroadcast_right_after_start_is_not_fresh(self) -> None:
        start = T0 + timedelta(hours=10)
        end = start + timedelta(minutes=20)
        stale = (2.90, 2.90, 2.88, 2.90)
        candidates = [
            cand(start - timedelta(hours=8), *stale),
            cand(start + timedelta(seconds=6), *stale),
        ]
        before, after = _tires_around(candidates, start, end)
        self.assertIsNone(after)
        got = json.loads(before)
        self.assertEqual(got["ts"], format_ts(start - timedelta(hours=8)))
        self.assertAlmostEqual(got["fl"], 2.90)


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
        rows, end = parked_wake_drive(
            start,
            20,
            sleep_at=T0,
            wake_tpms=(2.62, 2.63, 2.60, 2.61),
            post_tpms=(2.78, 2.79, 2.76, 2.77),
            later_tpms=(2.74, 2.75, 2.72, 2.73),
        )
        rows += tpms(start + timedelta(seconds=7), 2.90, 2.90, 2.88, 2.90)
        self.store(rows)
        process_db(self.db, seed=False, now=end + timedelta(minutes=16))
        trip = self.trips()[0]
        before, after = json.loads(trip["tire_before"]), json.loads(trip["tire_after"])
        self.assertAlmostEqual(before["fl"], 2.62)
        self.assertAlmostEqual(after["fl"], 2.78)
        self.assertNotAlmostEqual(after["fl"], 2.74)

    def test_recompute_tires_updates_only_tire_columns(self) -> None:
        start = T0 + timedelta(hours=10)
        rows, end = parked_wake_drive(
            start,
            20,
            sleep_at=T0,
            wake_tpms=(2.62, 2.63, 2.60, 2.61),
            post_tpms=(2.78, 2.79, 2.76, 2.77),
        )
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

    def test_recompute_tires_applies_temperature_adjusted_before(self) -> None:
        start = T0 + timedelta(hours=10)
        measured = (2.90, 2.88, 2.86, 2.89)
        rows, end = parked_wake_drive(
            start,
            20,
            sleep_at=T0,
            wake_tpms=measured,
            wake_at=start - timedelta(hours=3),
            post_tpms=(2.78, 2.79, 2.76, 2.77),
        )
        rows += [
            sig(start - timedelta(hours=3), "OutsideTemp", 12.0),
            sig(start, "OutsideTemp", 6.0),
        ]
        self.store(rows)
        process_db(self.db, seed=False, now=end + timedelta(minutes=4))
        conn = process_connect(self.db)
        conn.execute("UPDATE trips SET tire_before = NULL, km = 99.0")
        conn.commit()
        n = recompute_trip_tires(conn)
        conn.commit()
        km, before_raw = conn.execute("SELECT km, tire_before FROM trips").fetchone()
        conn.close()
        self.assertEqual(n, 1)
        self.assertAlmostEqual(km, 99.0)
        expected = estimate_bar(2.90, 12.0, 6.0)
        self.assertAlmostEqual(json.loads(before_raw)["fl"], expected)

    def test_processed_staggered_wheels_do_not_store_partial_before(self) -> None:
        start = T0 + timedelta(hours=10)
        sleep_at = T0
        wake = start - timedelta(minutes=3)
        rows = [
            sig(sleep_at, "Gear", "P"),
            sig(sleep_at, "Odometer", 100.0),
            sig(sleep_at, "LifetimeEnergyUsed", 10.0),
            sig(sleep_at, "BatteryLevel", 70.0),
            sig(wake, "Gear", "P"),
            wheel(wake, "TpmsPressureFl", 2.75),
            wheel(wake + timedelta(seconds=1), "TpmsPressureFr", 2.77),
            wheel(wake + timedelta(seconds=2), "TpmsPressureRr", 2.80),
            wheel(wake + timedelta(seconds=28), "TpmsPressureRl", 2.74),
        ]
        drive, end = drive_span(start, 20, 100.0, 8.0)
        rows += drive
        rows += [
            wheel(end + timedelta(minutes=2), "TpmsPressureFl", 2.82),
            wheel(end + timedelta(minutes=2, seconds=1), "TpmsPressureFr", 2.83),
            wheel(end + timedelta(minutes=2, seconds=2), "TpmsPressureRr", 2.84),
            wheel(end + timedelta(minutes=2, seconds=25), "TpmsPressureRl", 2.81),
        ]
        self.store(rows)
        process_db(self.db, seed=False, now=end + timedelta(minutes=4))
        trip = self.trips()[0]
        before, after = json.loads(trip["tire_before"]), json.loads(trip["tire_after"])
        self.assertEqual(before["ts"], format_ts(wake + timedelta(seconds=28)))
        self.assertAlmostEqual(before["rl"], 2.74)
        self.assertNotAlmostEqual(before["rl"], 2.88)
        self.assertEqual(after["ts"], format_ts(end + timedelta(minutes=2, seconds=25)))
        self.assertAlmostEqual(after["rl"], 2.81)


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


def _psi_text(bar: float) -> str:
    return f"{bar * PSI_PER_BAR:.1f}"


def _node_tire_html(src_body: str) -> dict:
    src = (
        "let pressureUnit = 'psi'; const PSI_PER_BAR = 14.5038;\n"
        "function carTopSvg(){ return ''; }\n"
        + _fn("fmtTrim") + _fn("psiNum") + _fn("tirePairText") + _fn("tireCompareHtml")
        + src_body
        + "process.stdout.write(JSON.stringify(out));"
    )
    return json.loads(subprocess.run(
        ["node", "-e", src], capture_output=True, text=True, check=True
    ).stdout)


class TireUnchangedDisplayTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_all_four_wheels_unchanged_show_one_value_without_phase(self) -> None:
        same = "{fl:2.60, fr:2.60, rl:2.60, rr:2.60}"
        got = _node_tire_html(
            "const before = " + same + ";\n"
            "const after = " + same + ";\n"
            "const out = {\n"
            "  pair: tirePairText(2.60, 2.60),\n"
            "  card: tireCompareHtml(before, after)\n"
            "};\n"
        )
        psi = _psi_text(2.60)
        self.assertEqual(psi, "37.7")
        self.assertEqual(got["pair"], "37.7 psi")
        self.assertNotIn("→", got["card"])
        self.assertNotIn("주행 전 → 후", got["card"])
        self.assertEqual(got["card"].count(">37.7 psi<"), 4)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_mixed_wheels_keep_arrows_only_where_the_display_changed(self) -> None:
        got = _node_tire_html(
            "const before = {fl:2.60, fr:2.60, rl:2.60, rr:2.60};\n"
            "const after = {fl:2.70, fr:2.70, rl:2.60, rr:2.60};\n"
            "const out = {\n"
            "  changed: tirePairText(2.60, 2.70),\n"
            "  same: tirePairText(2.60, 2.60),\n"
            "  card: tireCompareHtml(before, after)\n"
            "};\n"
        )
        self.assertEqual(_psi_text(2.70), "39.2")
        self.assertEqual(got["changed"], "37.7 → 39.2")
        self.assertEqual(got["same"], "37.7 psi")
        self.assertIn("주행 전 → 후", got["card"])
        self.assertIn(">37.7 → 39.2<", got["card"])
        self.assertEqual(got["card"].count(">37.7 → 39.2<"), 2)
        self.assertEqual(got["card"].count(">37.7 psi<"), 2)
        self.assertNotIn("37.7 → 37.7", got["card"])

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_bar_unit_compares_the_displayed_rounded_values(self) -> None:
        got = _node_tire_html(
            "pressureUnit = 'bar';\n"
            "const same = {fl:2.60, fr:2.60, rl:2.60, rr:2.60};\n"
            "const rounded = {fl:2.601, fr:2.604, rl:2.60, rr:2.60};\n"
            "const out = {\n"
            "  pair: tirePairText(2.60, 2.60),\n"
            "  card: tireCompareHtml(same, same),\n"
            "  roundedPair: tirePairText(2.601, 2.604),\n"
            "  roundedCard: tireCompareHtml(same, rounded),\n"
            "  psiPair: (pressureUnit = 'psi', tirePairText(2.601, 2.604))\n"
            "};\n"
        )
        self.assertEqual(got["pair"], "2.6 bar")
        self.assertNotIn("→", got["card"])
        self.assertNotIn("주행 전 → 후", got["card"])
        self.assertEqual(got["card"].count(">2.6 bar<"), 4)
        # 2.601 and 2.604 both show as 2.6 bar, so bar mode treats them as unchanged.
        self.assertEqual(got["roundedPair"], "2.6 bar")
        self.assertNotIn("→", got["roundedCard"])
        self.assertNotIn("주행 전 → 후", got["roundedCard"])
        # The same raw values differ at psi's one-decimal display.
        self.assertEqual(got["psiPair"], "37.7 → 37.8")


class TireUnchangedAlertTests(unittest.TestCase):
    def _run_trip_end(self, before_tpms, after_tpms, minutes: int = 20):
        start = T0 + timedelta(hours=10)
        rows = [
            sig(T0, "Gear", "P"),
            sig(T0, "Odometer", 100.0),
            sig(T0, "LifetimeEnergyUsed", 10.0),
            sig(T0, "BatteryLevel", 70.0),
        ]
        wake = start - timedelta(minutes=3)
        rows += [sig(wake, "Gear", "P")]
        rows += tpms(wake, *before_tpms)
        drive, end = drive_span(start, minutes, 100.0, 8.0)
        rows += drive
        rows += tpms(end + timedelta(seconds=40), *after_tpms)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = str(Path(tmp.name) / "a.db")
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
        ends = [p for p in sent if p["kind"] == "trip_end"]
        if not ends:
            from process import _load_events
            check_trip_end(conn, VID, _load_events(conn, VID), end + timedelta(minutes=4), sender)
            ends = [p for p in sent if p["kind"] == "trip_end"]
        conn.close()
        return before, after, ends

    def test_trip_end_alert_unchanged_pressures_stay_one_set(self) -> None:
        same = (2.60, 2.60, 2.60, 2.60)
        before, after, ends = self._run_trip_end(same, same)
        self.assertIsNotNone(before)
        self.assertIsNotNone(after)
        self.assertAlmostEqual(json.loads(before)["fl"], 2.60)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.60)
        self.assertEqual(len(ends), 1)
        msg = ends[0]["message"]
        self.assertIn("37.7/37.7/37.7/37.7 psi", msg)
        self.assertNotIn("주행 전", msg)
        tire_line = next(part for part in msg.split(" · ") if part.startswith("공기압"))
        self.assertNotIn("→", tire_line)
        self.assertIn("앞 왼쪽|37.7 psi", msg)
        self.assertNotIn("37.7 → 37.7", msg)

    def test_trip_end_alert_changed_pressures_stay_one_set(self) -> None:
        before_tpms = (2.60, 2.60, 2.60, 2.60)
        after_tpms = (2.70, 2.70, 2.60, 2.60)
        before, after, ends = self._run_trip_end(before_tpms, after_tpms)
        self.assertAlmostEqual(json.loads(before)["fl"], 2.60)
        self.assertAlmostEqual(json.loads(after)["fl"], 2.70)
        self.assertEqual(len(ends), 1)
        msg = ends[0]["message"]
        self.assertIn("39.2/39.2/37.7/37.7 psi", msg)
        self.assertNotIn("주행 전", msg)
        tire_line = next(part for part in msg.split(" · ") if part.startswith("공기압"))
        self.assertNotIn("→", tire_line)
        self.assertIn("앞 왼쪽|39.2 psi", msg)
        self.assertIn("뒤 왼쪽|37.7 psi", msg)
        self.assertNotIn("37.7 → 39.2", msg)


if __name__ == "__main__":
    unittest.main()
