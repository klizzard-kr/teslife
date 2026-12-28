"""Driving tire_low: fresh in-trip TPMS, stale cache hold, and timeout fallbacks."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from ledger.tires import PSI_PER_BAR, driving_low_pressure_eval
from process import connect as process_connect, format_ts, parse_ts
from process import alerts as A
from process import maintenance as m
from web import live_payload

VID = "VTIREDRIVE"
T0 = parse_ts("2026-12-27T00:30:00Z")
PARK_TEMP = -2.0
DRIVE_TEMP = 7.5
COLD = {"fl": 37.7, "fr": 37.7, "rl": 37.3, "rr": 37.7}
FRESH_OK = {"fl": 41.0, "fr": 41.0, "rl": 40.6, "rr": 41.0}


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

    def put(self, ts, name: str, value) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO signals (vehicle_id, ts, name, value) VALUES (?, ?, ?, ?)",
                (VID, format_ts(ts), name, json.dumps(value, separators=(",", ":"))),
            )

    def put_wheels(self, ts, psi: dict[str, float], *, gear: str | None = None, temp: float | None = None) -> None:
        names = {"fl": "TpmsPressureFl", "fr": "TpmsPressureFr", "rl": "TpmsPressureRl", "rr": "TpmsPressureRr"}
        for wheel, name in names.items():
            if wheel in psi:
                self.put(ts, name, _bar(psi[wheel]))
        if gear is not None:
            self.put(ts, "Gear", gear)
        if temp is not None:
            self.put(ts, "OutsideTemp", temp)

    def park_cold(self, psi: dict[str, float] | None = None) -> None:
        values = psi or COLD
        self.put_wheels(T0, values, gear="P", temp=PARK_TEMP)
        with self.conn:
            self.conn.execute(
                "INSERT INTO tire_readings (vehicle_id, ts, fl, fr, rl, rr, outside_temp, phase) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    VID,
                    format_ts(T0),
                    _bar(values["fl"]),
                    _bar(values["fr"]),
                    _bar(values["rl"]),
                    _bar(values["rr"]),
                    PARK_TEMP,
                    "cold",
                ),
            )

    def start_drive(self, start, *, temp: float = DRIVE_TEMP) -> None:
        self.put(start, "Gear", "D")
        self.put(start, "OutsideTemp", temp)

    def eval_at(self, now):
        return A.low_pressure_eval(self.conn, VID, now=now)

    def live_at(self, now):
        return live_payload(self.conn, VID, 2.6, now=now)

    def alert_at(self, now) -> list[str]:
        n = len(self.sent)
        m.check_tire_low(self.conn, VID, None, now, self.sender)
        return [p["message"] for p in self.sent[n:]]


class DrivingTireLowTests(DriveDb):
    def test_stale_cold_cache_waits_when_estimate_recovers(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        now = start + timedelta(minutes=20)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(got["low"], [])
        self.assertEqual(got["basis"], "estimated")
        self.assertFalse(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], [])
        self.assertEqual(self.alert_at(now), [])

    def test_stale_cache_alerts_when_estimate_still_low(self) -> None:
        low = {"fl": 36.0, "fr": 36.0, "rl": 36.0, "rr": 36.0}
        self.park_cold(low)
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        now = start + timedelta(minutes=20)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(got["low"], ["fl", "fr", "rl", "rr"])
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], ["fl", "fr", "rl", "rr"])
        out = self.alert_at(now)
        self.assertEqual(len(out), 1)
        self.assertIn("공기압이 낮아요", out[0])
        data = self.sent[-1].get("data") or {}
        self.assertEqual(data.get("basis"), "estimated")
        self.assertIn("low", data)

    def test_staggered_fresh_ok_holds_stale_cache(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        first = start + timedelta(minutes=23)
        self.put_wheels(first, {"fr": 41.0, "rr": 41.0})
        now = first + timedelta(seconds=30)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(sorted(got["fresh_wheels"]), ["fr", "rr"])
        self.assertEqual(got["low"], [])
        self.assertFalse(live["tire_alert"]["alert"])
        self.assertEqual(self.alert_at(now), [])

    def test_staggered_same_temp_holds_stale_until_partial_timeout(self) -> None:
        same = {"fl": 38.5, "fr": 38.5, "rl": 38.5, "rr": 38.5}
        self.put_wheels(T0, same, gear="P", temp=0.0)
        with self.conn:
            self.conn.execute(
                "INSERT INTO tire_readings (vehicle_id, ts, fl, fr, rl, rr, outside_temp, phase) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (VID, format_ts(T0), _bar(38.5), _bar(38.5), _bar(38.5), _bar(38.5), 0.0, "cold"),
            )
        start = T0 + timedelta(hours=10)
        self.start_drive(start, temp=0.0)
        first = start + timedelta(minutes=23)
        self.put_wheels(first, {"fr": 40.5, "rr": 40.5})
        during = first + timedelta(seconds=30)
        got = self.eval_at(during)
        live = self.live_at(during)
        self.assertEqual(sorted(got["fresh_wheels"]), ["fr", "rr"])
        self.assertEqual(got["low"], [])
        self.assertFalse(live["tire_alert"]["alert"])
        self.assertEqual(self.alert_at(during), [])
        later = first + timedelta(seconds=181)
        got = self.eval_at(later)
        live = self.live_at(later)
        self.assertEqual(sorted(got["low"]), ["fl", "rl"])
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(sorted(live["tire_alert"]["wheels"]), ["fl", "rl"])
        out = self.alert_at(later)
        self.assertEqual(len(out), 1)
        self.assertIn("앞 왼쪽", out[0])
        self.assertIn("뒤 왼쪽", out[0])

    def test_fresh_low_wheel_alerts_before_others_arrive(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        first = start + timedelta(minutes=23)
        self.put_wheels(first, {"fr": 38.2})
        now = first + timedelta(seconds=5)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(got["fresh_wheels"], ["fr"])
        self.assertEqual(got["low"], ["fr"])
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], ["fr"])
        out = self.alert_at(now)
        self.assertEqual(len(out), 1)
        self.assertIn("앞 오른쪽이 39 psi보다 낮아요", out[0])
        data = self.sent[-1].get("data") or {}
        self.assertEqual([row["wheel"] for row in data.get("low") or []], ["fr"])
        self.assertNotIn("basis", data)

    def test_partial_timeout_evaluates_stale_wheels(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        first = start + timedelta(minutes=23)
        self.put_wheels(first, {"fr": 41.0, "rr": 41.0})
        now = first + timedelta(seconds=181)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(sorted(got["low"]), ["fl", "rl"])
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(sorted(live["tire_alert"]["wheels"]), ["fl", "rl"])
        out = self.alert_at(now)
        self.assertEqual(len(out), 1)
        self.assertIn("앞 왼쪽", out[0])
        self.assertIn("뒤 왼쪽", out[0])

    def test_total_timeout_evaluates_when_no_fresh_wheel(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        now = start + timedelta(seconds=1801)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(got["fresh_wheels"], [])
        self.assertEqual(got["low"], ["fl", "fr", "rl", "rr"])
        self.assertEqual(got["basis"], "displayed")
        self.assertTrue(live["tire_alert"]["alert"])
        out = self.alert_at(now)
        self.assertEqual(len(out), 1)
        self.assertIn("공기압이 낮아요", out[0])

    def test_all_fresh_normal_readings_stay_quiet(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        first = start + timedelta(minutes=23)
        self.put_wheels(first, FRESH_OK)
        now = first + timedelta(seconds=2)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(sorted(got["fresh_wheels"]), ["fl", "fr", "rl", "rr"])
        self.assertEqual(got["low"], [])
        self.assertFalse(live["tire_alert"]["alert"])
        self.assertEqual(self.alert_at(now), [])

    def test_fresh_drop_mid_trip_alerts_immediately(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        first = start + timedelta(minutes=23)
        self.put_wheels(first, FRESH_OK)
        drop = first + timedelta(minutes=8)
        self.put_wheels(drop, {"fl": 38.4})
        now = drop + timedelta(seconds=1)
        got = self.eval_at(now)
        live = self.live_at(now)
        self.assertEqual(got["low"], ["fl"])
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], ["fl"])
        out = self.alert_at(now)
        self.assertEqual(len(out), 1)
        self.assertIn("앞 왼쪽이 39 psi보다 낮아요", out[0])

    def test_parked_temperature_alert_unchanged(self) -> None:
        self.park_cold({"fl": 36.0, "fr": 36.0, "rl": 36.0, "rr": 36.0})
        later = T0 + timedelta(hours=6)
        self.put_wheels(later, {"fl": 36.0, "fr": 36.0, "rl": 36.0, "rr": 36.0}, gear="P", temp=DRIVE_TEMP)
        live = live_payload(self.conn, VID, 2.6)
        got = A.low_pressure_eval(self.conn, VID)
        self.assertFalse(live["trip_in_progress"])
        self.assertTrue(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "estimated")
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(got["basis"], "estimated")
        self.assertEqual(got["low"], ["fl", "fr", "rl", "rr"])
        out = self.alert_at(later + timedelta(minutes=1))
        self.assertEqual(len(out), 1)
        data = self.sent[-1].get("data") or {}
        self.assertEqual(data.get("basis"), "estimated")

    def test_wake_echo_is_not_fresh(self) -> None:
        self.park_cold()
        start = T0 + timedelta(hours=10)
        self.start_drive(start)
        echo = start + timedelta(seconds=8)
        self.put_wheels(echo, COLD)
        now = start + timedelta(minutes=10)
        got = driving_low_pressure_eval(self.conn, VID, now=now)
        self.assertEqual(got["fresh_wheels"], [])
        self.assertEqual(got["low"], [])


if __name__ == "__main__":
    unittest.main()
