"""GET /api/tpms: last 48 hours of raw TPMS and outside temperature for the Home sheet."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ingest import connect, store_signals
from process import ensure_process_schema, format_ts
from web import make_server, serve_in_thread
from web.tpms_history import compact_series, tpms_history

VID = "v-tpms"


def iso(dt: datetime) -> str:
    return format_ts(dt)


def sig(ts: datetime, name: str, value) -> dict:
    return {"vehicle_id": VID, "ts": iso(ts), "name": name, "value": value}


class CompactTests(unittest.TestCase):
    def test_drops_repeats_but_keeps_wake(self) -> None:
        points = [
            ("2026-12-29T00:00:00Z", 2.90),
            ("2026-12-29T01:00:00Z", 2.90),
            ("2026-12-29T02:00:00Z", 2.90),
            ("2026-12-29T03:00:00Z", 2.95),
        ]
        kept = compact_series(points, ["2026-12-29T02:00:00Z"])
        self.assertEqual(
            [row["ts"] for row in kept],
            ["2026-12-29T00:00:00Z", "2026-12-29T02:00:00Z", "2026-12-29T03:00:00Z"],
        )


class TpmsHistoryApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "signals.db")
        conn = connect(self.db)
        ensure_process_schema(conn)
        conn.close()
        self.server = None
        self.port = None

    def tearDown(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        self.tmp.cleanup()

    def _store(self, rows: list[dict]) -> None:
        conn = connect(self.db)
        try:
            store_signals(conn, rows)
        finally:
            conn.close()

    def _trip(self, start: datetime, end: datetime) -> None:
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT INTO trips (vehicle_id, start_ts, end_ts, km) VALUES (?, ?, ?, ?)",
                (VID, iso(start), iso(end), 8.0),
            )
            conn.commit()
        finally:
            conn.close()

    def _serve(self) -> None:
        self.server = make_server(
            self.db, host="127.0.0.1", port=0, process_interval=0, seed=False
        )
        serve_in_thread(self.server)
        self.port = self.server.server_address[1]

    def _get(self, path: str) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_endpoint_window_dedupe_wake_and_temp(self) -> None:
        now = datetime.now(timezone.utc)
        t0 = now - timedelta(days=8)
        t_before = now - timedelta(days=6)
        trip_start = now - timedelta(hours=6)
        trip_end = now - timedelta(hours=5)
        rows = [
            sig(t0, "TpmsPressureFl", 2.80),
            sig(t0, "TpmsPressureFr", 2.81),
            sig(t0, "TpmsPressureRl", 2.79),
            sig(t0, "TpmsPressureRr", 2.78),
            sig(t_before, "TpmsPressureFl", 2.84),
            sig(t_before, "TpmsPressureFr", 2.83),
            sig(t_before, "TpmsPressureRl", 2.82),
            sig(t_before, "TpmsPressureRr", 2.81),
            sig(t_before + timedelta(minutes=10), "TpmsPressureFl", 2.84),
            sig(trip_start, "TpmsPressureFl", 2.84),
            sig(trip_start, "TpmsPressureFr", 2.83),
            sig(trip_start + timedelta(minutes=20), "TpmsPressureFl", 2.92),
            sig(trip_start + timedelta(minutes=20), "TpmsPressureFr", 2.91),
            sig(trip_start + timedelta(minutes=20), "TpmsPressureRl", 2.90),
            sig(trip_start + timedelta(minutes=20), "TpmsPressureRr", 2.89),
            sig(trip_end + timedelta(minutes=2), "TpmsPressureFl", 2.92),
            sig(now - timedelta(hours=1), "OutsideTemp", 4.5),
            sig(now - timedelta(minutes=30), "OutsideTemp", 4.5),
            sig(now - timedelta(minutes=10), "OutsideTemp", 5.0),
            sig(now - timedelta(hours=2), "Gear", "P"),
            sig(now - timedelta(minutes=5), "Gear", "P"),
        ]
        self._store(rows)
        self._trip(trip_start, trip_end)
        self._serve()

        status, body = self._get("/api/tpms")
        self.assertEqual(status, 200)
        self.assertEqual(body["vehicle_id"], VID)
        self.assertEqual(body["hours"], 168)
        self.assertEqual(body["unit"], "bar")
        self.assertEqual(body["recommended_psi"], 42)
        self.assertEqual(body["low_psi"], 39.0)
        self.assertFalse(body["empty"])
        self.assertNotIn("start_place", json.dumps(body))
        self.assertNotIn("lat", json.dumps(body))

        fl = body["wheels"]["fl"]
        stamps = [row["ts"] for row in fl]
        self.assertNotIn(iso(t0), stamps)
        self.assertIn(iso(t_before), stamps)
        self.assertIn(iso(trip_start), stamps)  # wake echo kept even though value unchanged
        self.assertIn(iso(trip_start + timedelta(minutes=20)), stamps)
        self.assertEqual(body["prior"]["fl"]["ts"], iso(t0))
        self.assertAlmostEqual(fl[0]["bar"], 2.84, places=3)

        temps = body["outside_temp"]
        self.assertEqual(len(temps), 2)
        self.assertAlmostEqual(temps[0]["c"], 4.5, places=1)
        self.assertAlmostEqual(temps[1]["c"], 5.0, places=1)

        self.assertNotIn("trips", body)

        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._get("/api/tires")
        self.assertEqual(cm.exception.code, 404)

    def test_empty_when_no_recent_tpms(self) -> None:
        old = datetime.now(timezone.utc) - timedelta(days=8)
        self._store([
            sig(old, "TpmsPressureFl", 2.9),
            sig(old, "OutsideTemp", 3.0),
            {"vehicle_id": VID, "ts": iso(datetime.now(timezone.utc)), "name": "Gear", "value": "P"},
        ])
        self._serve()
        status, body = self._get("/api/tpms")
        self.assertEqual(status, 200)
        self.assertTrue(body["empty"])
        self.assertEqual(body["wheels"]["fl"], [])
        self.assertEqual(body["prior"]["fl"]["bar"], 2.9)

    def test_open_trip_span_uses_latest_gear(self) -> None:
        now = datetime.now(timezone.utc)
        start = now - timedelta(minutes=25)
        self._store([
            sig(now - timedelta(hours=2), "Gear", "P"),
            sig(start, "Gear", "D"),
            sig(start + timedelta(minutes=1), "TpmsPressureFl", 2.88),
            sig(start + timedelta(minutes=1), "TpmsPressureFr", 2.87),
            sig(start + timedelta(minutes=1), "TpmsPressureRl", 2.86),
            sig(start + timedelta(minutes=1), "TpmsPressureRr", 2.85),
        ])
        conn = sqlite3.connect(self.db)
        try:
            payload = tpms_history(conn, VID, now=now)
        finally:
            conn.close()
        self.assertNotIn("trips", payload)
        self.assertFalse(payload["empty"])
        self.assertIn(iso(start + timedelta(minutes=1)), [row["ts"] for row in payload["wheels"]["fl"]])

    def test_html_swipes_home_tire_card_to_graph(self) -> None:
        html = (Path(__file__).resolve().parents[1] / "web" / "static" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertIn('id="tire-pager"', html)
        self.assertIn('id="tire-page-hist"', html)
        self.assertIn('id="tire-dots"', html)
        self.assertIn("최근 7일", html)
        self.assertIn("function loadTireHist(", html)
        self.assertIn("function stepAfterPoints(", html)
        self.assertIn("function tireBandPoints(", html)
        self.assertIn("tire-plot-hit", html)
        self.assertIn('stroke-width="1.25"', html)
        self.assertNotIn("tire-dot-hit", html)
        draw = html[html.index("function drawTireHist("):html.index("function tireHistHtml(")]
        self.assertNotIn("chart-legend", draw)
        self.assertNotIn("w.color", draw)
        self.assertIn("function tireDayTicks(", html)
        self.assertIn('apiPath("/api/tpms", {hours: 168})', html)
        self.assertNotIn('id="tire-overlay"', html)
        self.assertNotIn("function openTireSheet(", html)
        draw = html[html.index("function drawTireHist("):html.index("function tireHistHtml(")]
        self.assertNotIn("bindCrosshair(box", draw)
        self.assertNotIn("dash:", html[html.index("const TIRE_WHEELS"):html.index("const TIRE_BATCH_MS")])
        self.assertIn('v.toFixed(1) + \' psi\'', html)
        self.assertIn("tempNear(", html)
        self.assertIn("저장된 공기압이에요.", html)


if __name__ == "__main__":
    unittest.main()
