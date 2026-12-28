"""Temperature-adjusted tire pressure: gas law, measurement time, Home, alerts, UI."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ledger.tires import (
    ATM_BAR,
    PSI_PER_BAR,
    adjustment_active,
    displayed_psi,
    estimate_bar,
    estimate_psi,
    measured_tpms_ts,
    tire_temp_snapshot,
)
from process import connect as process_connect, format_ts, parse_ts
from process import alerts as A
from process import maintenance as m
from web import live_payload

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "static" / "i18n.js").read_text(encoding="utf-8")
VID = "VTIRETEMP"
T0 = parse_ts("2026-12-27T00:30:00Z")  # 09:30 KST


def _bar(psi: float) -> float:
    return psi / PSI_PER_BAR


class GasLawTests(unittest.TestCase):
    def test_warming_raises_gauge_pressure(self) -> None:
        measured = _bar(37.7)
        est = estimate_bar(measured, -2.0, 7.5)
        self.assertIsNotNone(est)
        self.assertAlmostEqual(displayed_psi(est), 39.5, places=1)
        self.assertGreater(est, measured)
        psi = estimate_psi(measured, -2.0, 7.5)
        self.assertAlmostEqual(psi, est * PSI_PER_BAR, places=6)

    def test_cooling_lowers_gauge_pressure(self) -> None:
        measured = _bar(42.0)
        est = estimate_bar(measured, 20.0, 5.0)
        self.assertIsNotNone(est)
        self.assertLess(est, measured)
        kelvin_ratio = (5.0 + 273.15) / (20.0 + 273.15)
        expected = ((measured + ATM_BAR) * kelvin_ratio) - ATM_BAR
        self.assertAlmostEqual(est, expected, places=9)

    def test_formula_matches_absolute_pressure(self) -> None:
        measured = 2.6
        est = estimate_bar(measured, 0.0, 10.0)
        expected = ((2.6 + 1.01325) * (10.0 + 273.15) / (0.0 + 273.15)) - 1.01325
        self.assertAlmostEqual(est, expected, places=9)

    def test_none_and_extreme_temps(self) -> None:
        self.assertIsNone(estimate_bar(2.6, None, 10.0))
        self.assertIsNone(estimate_bar(2.6, 10.0, None))
        self.assertIsNone(estimate_bar(None, 10.0, 12.0))
        self.assertIsNone(estimate_bar(2.6, -200.0, 10.0))
        self.assertIsNone(estimate_bar(2.6, 10.0, -201.0))
        self.assertIsNone(estimate_psi(2.6, None, 7.5))

    def test_activation_threshold(self) -> None:
        self.assertFalse(adjustment_active(False, -2.0, 0.9))   # 2.9 °C
        self.assertTrue(adjustment_active(False, -2.0, 1.0))    # 3.0 °C
        self.assertTrue(adjustment_active(False, 7.5, -2.0))
        self.assertFalse(adjustment_active(True, -2.0, 7.5))    # driving
        self.assertFalse(adjustment_active(False, None, 7.5))
        self.assertFalse(adjustment_active(False, -2.0, None))
        self.assertFalse(adjustment_active(False, -200.0, 7.5))


class MeasurementDb(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = process_connect(Path(self.tmp.name) / "signals.db")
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

    def put_tpms(self, ts: datetime, psi: float, temp: float | None = None, gear: str = "P") -> None:
        bar = _bar(psi)
        for name in ("TpmsPressureFl", "TpmsPressureFr", "TpmsPressureRl", "TpmsPressureRr"):
            self.put(ts, name, bar)
        self.put(ts, "Gear", gear)
        if temp is not None:
            self.put(ts, "OutsideTemp", temp)

    def rebroadcast(self, ts: datetime, psi: float, temp: float) -> None:
        """Parked wake-up: same cached pressures, new timestamps."""
        self.put_tpms(ts, psi, temp=temp, gear="P")


class MeasurementTimeTests(MeasurementDb):
    def test_plateau_ignores_parked_rebroadcasts(self) -> None:
        self.put_tpms(T0, 37.7, temp=-2.0)
        self.rebroadcast(T0 + timedelta(hours=3), 37.7, temp=2.0)
        self.rebroadcast(T0 + timedelta(hours=8), 37.7, temp=7.5)
        self.assertEqual(measured_tpms_ts(self.conn, VID), format_ts(T0))
        snap = tire_temp_snapshot(self.conn, VID, trip_in_progress=False)
        self.assertEqual(snap["measured_ts"], format_ts(T0))
        self.assertEqual(snap["measured_temp_c"], -2.0)
        self.assertEqual(snap["current_temp_c"], 7.5)
        self.assertTrue(snap["active"])
        self.assertAlmostEqual(displayed_psi(snap["estimated_bar"]["fl"]), 39.5, places=1)

    def test_new_tuple_resets_measurement_time(self) -> None:
        self.put_tpms(T0, 37.7, temp=-2.0)
        later = T0 + timedelta(hours=10)
        self.put_tpms(later, 40.0, temp=8.0)
        self.rebroadcast(later + timedelta(hours=2), 40.0, temp=9.0)
        self.assertEqual(measured_tpms_ts(self.conn, VID), format_ts(later))

    def test_fallback_matching_tire_reading(self) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO tire_readings (vehicle_id, ts, fl, fr, rl, rr, outside_temp, phase) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (VID, format_ts(T0), _bar(37.7), _bar(37.7), _bar(37.7), _bar(37.7), -2.0, "cold"),
            )
        # No TpmsPressure* rows: fall back to the matching stored reading.
        self.assertEqual(measured_tpms_ts(self.conn, VID), format_ts(T0))

    def test_inactive_when_delta_small_or_driving(self) -> None:
        self.put_tpms(T0, 37.7, temp=-2.0)
        self.put(T0 + timedelta(hours=1), "OutsideTemp", 0.5)
        snap = tire_temp_snapshot(self.conn, VID, trip_in_progress=False)
        self.assertFalse(snap["active"])
        self.put(T0 + timedelta(hours=2), "OutsideTemp", 7.5)
        driving = tire_temp_snapshot(self.conn, VID, trip_in_progress=True)
        self.assertFalse(driving["active"])
        parked = tire_temp_snapshot(self.conn, VID, trip_in_progress=False)
        self.assertTrue(parked["active"])


class HomeAlertTests(MeasurementDb):
    def setUp(self) -> None:
        super().setUp()
        self.conn.row_factory = sqlite3.Row

    def test_warming_clears_stale_low_warning(self) -> None:
        self.put_tpms(T0, 37.7, temp=-2.0)
        self.rebroadcast(T0 + timedelta(hours=6), 37.7, temp=7.5)
        live = live_payload(self.conn, VID, 2.6)
        self.assertTrue(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "estimated")
        self.assertFalse(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], [])

    def test_warming_still_low_after_estimate(self) -> None:
        self.put_tpms(T0, 36.0, temp=-2.0)
        self.rebroadcast(T0 + timedelta(hours=6), 36.0, temp=7.5)
        live = live_payload(self.conn, VID, 2.6)
        self.assertTrue(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "estimated")
        self.assertTrue(live["tire_alert"]["alert"])
        self.assertEqual(live["tire_alert"]["wheels"], ["fl", "fr", "rl", "rr"])
        est = live["tire_temp"]["estimated_psi"]["fl"]
        self.assertLess(est, 39.0)
        self.assertGreater(est, 37.0)

    def test_inactive_keeps_displayed_basis(self) -> None:
        self.put_tpms(T0, 37.7, temp=10.0)
        self.put(T0 + timedelta(hours=1), "OutsideTemp", 11.0)
        live = live_payload(self.conn, VID, 2.6)
        self.assertFalse(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "displayed")
        self.assertTrue(live["tire_alert"]["alert"])

    def test_driving_does_not_adjust(self) -> None:
        self.put_tpms(T0, 37.7, temp=-2.0, gear="P")
        start = T0 + timedelta(hours=4)
        self.put(start, "Gear", "D")
        live = live_payload(self.conn, VID, 2.6)
        self.assertTrue(live["trip_in_progress"])
        self.assertFalse(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "waiting")
        self.assertFalse(live["tire_alert"]["alert"])
        fresh = start + timedelta(minutes=2)
        self.put_tpms(fresh, 37.7, temp=7.5, gear="D")
        live = live_payload(self.conn, VID, 2.6)
        self.assertTrue(live["trip_in_progress"])
        self.assertFalse(live["tire_temp"]["active"])
        self.assertEqual(live["tire_alert"]["basis"], "displayed")
        self.assertTrue(live["tire_alert"]["alert"])


class AlertEvalTests(MeasurementDb):
    def test_low_pressure_eval_uses_estimate_when_parked(self) -> None:
        self.put_tpms(T0, 37.7, temp=-2.0)
        self.rebroadcast(T0 + timedelta(hours=6), 37.7, temp=7.5)
        got = A.low_pressure_eval(self.conn, VID)
        self.assertEqual(got["basis"], "estimated")
        self.assertEqual(got["low"], [])
        self.put_tpms(T0 + timedelta(hours=7), 36.0, temp=-2.0)
        self.rebroadcast(T0 + timedelta(hours=12), 36.0, temp=7.5)
        got = A.low_pressure_eval(self.conn, VID)
        self.assertEqual(got["basis"], "estimated")
        self.assertEqual(got["low"], ["fl", "fr", "rl", "rr"])

    def test_check_tire_low_includes_temps_when_estimate_fires(self) -> None:
        self.put_tpms(T0, 36.0, temp=-2.0)
        self.rebroadcast(T0 + timedelta(hours=6), 36.0, temp=7.5)
        m.check_tire_low(self.conn, VID, None, T0 + timedelta(hours=6, minutes=1), self.sender)
        self.assertEqual(len(self.sent), 1)
        msg = self.sent[0]["message"]
        self.assertIn("공기압이 낮아요", msg)
        self.assertIn("39", msg)
        self.assertIn("-2", msg)
        self.assertIn("7.5", msg)
        data = self.sent[0].get("data") or {}
        self.assertEqual(data.get("basis"), "estimated")
        self.assertEqual(data.get("measured_temp_c"), -2.0)
        self.assertEqual(data.get("current_temp_c"), 7.5)

    def test_check_tire_low_quiet_when_estimate_recovers(self) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO tire_readings (vehicle_id, ts, fl, fr, rl, rr, outside_temp, phase) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (VID, format_ts(T0), _bar(37.7), _bar(37.7), _bar(37.7), _bar(37.7), -2.0, "cold"),
            )
        self.put_tpms(T0, 37.7, temp=-2.0)
        self.rebroadcast(T0 + timedelta(hours=6), 37.7, temp=7.5)
        m.check_tire_low(self.conn, VID, None, T0 + timedelta(hours=6, minutes=1), self.sender)
        self.assertEqual(self.sent, [])

    def test_tpms_hardware_warning_unchanged(self) -> None:
        from process import Events
        ev = Events([(T0, k, v) for k, v in sorted({
            "TpmsSoftWarnings": True,
            "TpmsPressureFl": 2.4,
            "TpmsPressureFr": 2.9,
            "TpmsPressureRl": 2.9,
            "TpmsPressureRr": 2.9,
        }.items())])
        A.check_tpms_warning(self.conn, VID, ev, T0, self.sender)
        self.assertTrue(self.sent[-1]["message"].startswith("차 공기압 경고"))


class UiTests(unittest.TestCase):
    def test_home_markup_and_styles(self) -> None:
        self.assertIn('id="e-fl"', HTML)
        self.assertIn('class="te"', HTML)
        self.assertIn('id="tire-meta"', HTML)
        self.assertIn(".tire-cell .te", HTML)
        self.assertIn(".tire-meta", HTML)
        self.assertIn("function paintTireTemp(", HTML)
        self.assertIn("현재 약 ", HTML)
        self.assertIn("기준 예상", HTML)
        self.assertIn("/static/i18n.js?v=16", HTML)
        self.assertIn("paintTireTemp(live)", HTML)
        self.assertLess(HTML.index('id="home-tires"'), HTML.index('id="tire-meta"'))
        self.assertLess(HTML.index('id="tire-meta"'), HTML.index('id="tire-note"'))

    def test_i18n_english_strings(self) -> None:
        self.assertIn('"어제": "Yesterday"', I18N)
        self.assertIn('Now ~$1', I18N)
        self.assertIn("est. at $3", I18N)
        if not shutil.which("node"):
            self.skipTest("node not installed")
        src = I18N + """
TeslifeI18n.setLanguage("en", false);
process.stdout.write(JSON.stringify({
  now: TeslifeI18n.t("현재 약 39.5"),
  bar: TeslifeI18n.t("현재 약 2.72"),
  meta: TeslifeI18n.t("측정 12/27 09:30 (-2°C) · 현재 7.5°C 기준 예상"),
  today: TeslifeI18n.t("측정 오늘 09:30 (-2°C) · 현재 7.5°C 기준 예상")
}));
"""
        out = json.loads(subprocess.run(["node", "-e", src], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["now"], "Now ~39.5")
        self.assertEqual(out["bar"], "Now ~2.72")
        self.assertEqual(out["meta"], "Measured 12/27 09:30 (-2°C) · est. at 7.5°C")
        self.assertEqual(out["today"], "Measured Today 09:30 (-2°C) · est. at 7.5°C")


if __name__ == "__main__":
    unittest.main()
