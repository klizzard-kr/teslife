"""Driving tire_low waits for fresh in-trip TPMS on all four wheels."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from ledger.tires import PSI_PER_BAR, driving_tpms_waiting, four_wheels_fresh_since
from process import connect as process_connect, format_ts, parse_ts
from process import alerts as A
from process import maintenance as m
from web import live_payload

VID = "VTIREDRIVE"
T0 = parse_ts("2026-12-27T00:30:00Z")
START = T0 + timedelta(hours=8)


def _bar(psi: float) -> float:
    return psi / PSI_PER_BAR


class DriveDb(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = process_connect(Path(self.tmp.name) / "signals.db")
        self.conn.row_factory = sqlite3.Row
        self.sent: list[dict] = []

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def sender(self, payload):
        self.sent.append(payload)
        return True, "http 200"

    def put(self, ts: datetime, name: str, value) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO signals (vehicle_id, ts, name, value) VALUES (?, ?, ?, ?)",
                (VID, format_ts(ts), name, json.dumps(value, separators=(",", ":"))),
            )

    def put_tpms(
        self,
        ts: datetime,
        fl: float,
        fr: float,
        rl: float,
        rr: float,
        gear: str | None = None,
        temp: float | None = None,
    ) -> None:
        self.put(ts, "TpmsPressureFl", _bar(fl))
        self.put(ts, "TpmsPressureFr", _bar(fr))
        self.put(ts, "TpmsPressureRl", _bar(rl))
        self.put(ts, "TpmsPressureRr", _bar(rr))
        if gear is not None:
            self.put(ts, "Gear", gear)
        if temp is not None:
            self.put(ts, "OutsideTemp", temp)

    def put_wheel(self, ts: datetime, wheel: str, psi: float) -> None:
        names = {
            "fl": "TpmsPressureFl",
            "fr": "TpmsPressureFr",
            "rl": "TpmsPressureRl",
            "rr": "TpmsPressureRr",
        }
        self.put(ts, names[wheel], _bar(psi))

    def cold(self, ts: datetime, fl: float, fr: float, rl: float, rr: float, temp: float) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO tire_readings (vehicle_id, ts, fl, fr, rl, rr, outside_temp, phase) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (VID, format_ts(ts), _bar(fl), _bar(fr), _bar(rl), _bar(rr), temp, "cold"),
            )

    def parked_cold_cache(self) -> None:
        self.put_tpms(T0, 37.7, 37.7, 37.3, 37.7, gear="P", temp=-2.0)
        self.cold(T0, 37.7, 37.7, 37.3, 37.7, -2.0)
        wake = T0 + timedelta(hours=6)
        self.put_tpms(wake, 37.7, 37.7, 37.3, 37.7, gear="P", temp=7.5)

    def start_drive(self) -> None:
        self.put(START, "Gear", "D")
        self.put(START, "VehicleSpeed", 20.0)

    def run_low(self, now: datetime) -> list[str]:
        n = len(self.sent)
        m.check_tire_low(self.conn, VID, None, now, self.sender)
        return [p["message"] for p in self.sent[n:]]

    def live(self) -> dict:
        return live_payload(self.conn, VID, 2.6)


class FreshGateTests(DriveDb):
    def test_stale_pre_trip_cache_is_not_fresh(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        now = START + timedelta(minutes=1)
        self.assertTrue(driving_tpms_waiting(self.conn, VID, now=now))
        self.assertFalse(four_wheels_fresh_since(self.conn, VID, START, now))

    def test_staggered_two_wheels_are_not_fresh(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        self.put_wheel(START + timedelta(seconds=20), "fr", 41.0)
        self.put_wheel(START + timedelta(seconds=21), "rr", 41.0)
        now = START + timedelta(seconds=25)
        self.assertTrue(driving_tpms_waiting(self.conn, VID, now=now))
        self.assertFalse(four_wheels_fresh_since(self.conn, VID, START, now))

    def test_all_four_fresh_after_stagger(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        self.put_wheel(START + timedelta(seconds=20), "fr", 41.0)
        self.put_wheel(START + timedelta(seconds=21), "rr", 41.0)
        self.put_wheel(START + timedelta(seconds=50), "fl", 41.0)
        self.put_wheel(START + timedelta(seconds=51), "rl", 40.6)
        now = START + timedelta(seconds=55)
        self.assertFalse(driving_tpms_waiting(self.conn, VID, now=now))
        self.assertTrue(four_wheels_fresh_since(self.conn, VID, START, now))


class DrivingAlertTests(DriveDb):
    def test_stale_cached_low_does_not_fire(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        now = START + timedelta(minutes=1)
        self.assertEqual(self.run_low(now), [])
        live = self.live()
        self.assertTrue(live["trip_in_progress"])
        self.assertEqual(live["tire_alert"]["basis"], "waiting")
        self.assertTrue(live["tire_alert"]["waiting"])
        self.assertFalse(live["tire_alert"]["alert"])
        judged = A.low_pressure_eval(self.conn, VID, now=now)
        self.assertFalse(judged["ready"])
        self.assertEqual(judged["low"], [])

    def test_staggered_partial_fresh_does_not_fire(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        self.put_wheel(START + timedelta(seconds=20), "fr", 41.0)
        self.put_wheel(START + timedelta(seconds=21), "rr", 41.0)
        now = START + timedelta(seconds=25)
        self.assertEqual(self.run_low(now), [])
        live = self.live()
        self.assertEqual(live["tire_alert"]["basis"], "waiting")
        self.assertFalse(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], [])

    def test_all_four_fresh_normal_does_not_fire(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        now = START + timedelta(minutes=2)
        self.put_tpms(now, 41.0, 41.0, 40.6, 41.0, gear="D", temp=8.0)
        self.assertEqual(self.run_low(now + timedelta(seconds=5)), [])
        live = self.live()
        self.assertFalse(live["tire_alert"]["waiting"])
        self.assertEqual(live["tire_alert"]["basis"], "displayed")
        self.assertFalse(live["tire_alert"]["alert"])

    def test_all_four_fresh_genuine_low_fires(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        now = START + timedelta(minutes=2)
        self.put_tpms(now, 37.7, 41.0, 40.6, 41.0, gear="D", temp=8.0)
        out = self.run_low(now + timedelta(seconds=5))
        self.assertEqual(len(out), 1)
        self.assertIn("앞 왼쪽이 39 psi보다 낮아요", out[0])
        data = self.sent[-1].get("data") or {}
        self.assertEqual(data.get("low")[0]["wheel"], "fl")
        self.assertAlmostEqual(data["tires_psi"]["fl"], 37.7, places=1)
        self.assertAlmostEqual(data["tires_psi"]["fr"], 41.0, places=1)
        live = self.live()
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], ["fl"])

    def test_mid_trip_puncture_fires_immediately(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        ready = START + timedelta(minutes=2)
        self.put_tpms(ready, 41.0, 41.0, 40.6, 41.0, gear="D", temp=8.0)
        self.assertEqual(self.run_low(ready + timedelta(seconds=5)), [])
        drop = ready + timedelta(minutes=10)
        self.put_wheel(drop, "rl", 36.2)
        out = self.run_low(drop + timedelta(seconds=2))
        self.assertEqual(len(out), 1)
        self.assertIn("뒤 왼쪽이 39 psi보다 낮아요", out[0])
        live = self.live()
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], ["rl"])

    def test_parked_estimate_still_clears_and_fires(self) -> None:
        self.put_tpms(T0, 37.7, 37.7, 37.7, 37.7, gear="P", temp=-2.0)
        self.cold(T0, 37.7, 37.7, 37.7, 37.7, -2.0)
        self.put_tpms(T0 + timedelta(hours=6), 37.7, 37.7, 37.7, 37.7, gear="P", temp=7.5)
        live = self.live()
        self.assertFalse(live["trip_in_progress"])
        self.assertTrue(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "estimated")
        self.assertFalse(live["tire_alert"]["alert"])
        self.assertEqual(self.run_low(T0 + timedelta(hours=6, minutes=1)), [])

        self.put_tpms(T0 + timedelta(hours=7), 36.0, 36.0, 36.0, 36.0, gear="P", temp=-2.0)
        self.cold(T0 + timedelta(hours=7), 36.0, 36.0, 36.0, 36.0, -2.0)
        self.put_tpms(T0 + timedelta(hours=12), 36.0, 36.0, 36.0, 36.0, gear="P", temp=7.5)
        live = self.live()
        self.assertTrue(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "estimated")
        self.assertTrue(live["tire_alert"]["alert"])
        out = self.run_low(T0 + timedelta(hours=12, minutes=1))
        self.assertEqual(len(out), 1)
        self.assertIn("공기압이 낮아요", out[0])
        data = self.sent[-1].get("data") or {}
        self.assertEqual(data.get("basis"), "estimated")
        self.assertIn("tires_psi", data)


class WakeEchoTests(DriveDb):
    def test_same_cache_rebroadcast_in_wake_window_still_waits(self) -> None:
        self.parked_cold_cache()
        self.start_drive()
        echo = START + timedelta(seconds=8)
        self.put_tpms(echo, 37.7, 37.7, 37.3, 37.7, gear="D")
        now = START + timedelta(seconds=10)
        self.assertTrue(driving_tpms_waiting(self.conn, VID, now=now))
        self.assertEqual(self.run_low(now), [])
        live = self.live()
        self.assertFalse(live["tire_alert"]["alert"])


if __name__ == "__main__":
    unittest.main()
