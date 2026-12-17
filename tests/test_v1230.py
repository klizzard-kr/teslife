"""v1.23.0: the 전비 card on the 주행 tab becomes 「주행 패턴」 ([추이] monthly km, [패턴] weekday x hour)."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ledger import connect as ledger_connect  # noqa: E402
from process import ensure_process_schema  # noqa: E402
from web import menu  # noqa: E402

HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs/DESIGN.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VID = "VINPATTERN"


class VersionTests(unittest.TestCase):
    def test_version_strings(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)
        self.assertIn('{ version: "1.23.0"', HTML)
        self.assertIn('{ version: "1.22.1"', HTML)
        self.assertIn("현재 버전은 v1.24.10입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.10`", DESIGN)
        self.assertIn("\n## v1.23.0\n", CHANGELOG)


class ServerAggregationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "signals.db"
        c = sqlite3.connect(db)
        ensure_process_schema(c)
        c.close()
        self.conn = ledger_connect(db)
        self.addCleanup(self.conn.close)

    def trip(self, start: str, km: float) -> None:
        self.conn.execute("INSERT INTO trips (vehicle_id, start_ts, end_ts, km, kwh) VALUES (?,?,?,?,?)",
                          (VID, start, start, km, km / 6))
        self.conn.commit()

    def test_monthly_and_week_hour_grid(self) -> None:
        # 2026-11-06 23:30 UTC = 11-07 (Sat) 08:30 KST; 11-30 15:10 UTC = 12-01 (Tue) 00:10 KST
        self.trip("2026-11-06T23:30:00Z", 12.0)
        self.trip("2026-11-07T00:10:00Z", 3.0)      # Sat 09:10 KST
        self.trip("2026-11-30T15:10:00Z", 20.0)     # Tue 00:10 KST, counts in December
        self.trip("2027-02-01T03:00:00Z", 5.5)      # Mon 12:00 KST
        t = menu.trips_trend(self.conn, VID, "2026-11-01", "2027-03-15")
        self.assertEqual([m["month"] for m in t["monthly"]], ["2026-11", "2026-12", "2027-01", "2027-02", "2027-03"])
        self.assertEqual([m["km"] for m in t["monthly"]], [15.0, 20.0, 0.0, 5.5, 0.0])
        self.assertEqual([m["trips"] for m in t["monthly"]], [2, 1, 0, 1, 0])
        km, n = t["pattern"]["km"], t["pattern"]["trips"]
        self.assertEqual((len(km), len(km[0]), len(n), len(n[0])), (7, 24, 7, 24))
        self.assertEqual(km[5][8], 12.0)
        self.assertEqual(km[5][9], 3.0)
        self.assertEqual(km[1][0], 20.0)
        self.assertEqual(km[0][12], 5.5)
        self.assertEqual(sum(map(sum, n)), 4)
        self.assertAlmostEqual(sum(map(sum, km)), 40.5)
        # the older keys stay
        for k in ("trend", "unit", "trip_count", "km_per_kwh"):
            self.assertIn(k, t)

    def test_period_and_recent_respected(self) -> None:
        self.trip("2026-11-02T01:00:00Z", 4.0)
        self.trip("2026-11-20T01:00:00Z", 6.0)
        t = menu.trips_trend(self.conn, VID, "2026-11-10", "2026-11-30")
        self.assertEqual(t["monthly"], [{"month": "2026-11", "km": 6.0, "trips": 1}])
        self.assertEqual(sum(map(sum, t["pattern"]["trips"])), 1)
        r = menu.trips_trend(self.conn, VID, None, None, recent=1)
        self.assertEqual(sum(map(sum, r["pattern"]["km"])), 6.0)

    def test_empty(self) -> None:
        t = menu.trips_trend(self.conn, VID, "2026-11-01", "2026-11-30")
        self.assertEqual(t["monthly"], [])
        self.assertEqual(t["pattern"]["km"], [[0.0] * 24 for _ in range(7)])
        self.assertEqual(t["trip_count"], 0)


# The card markup and script checks moved to tests/test_v1240.py (v1.24.0 merges the tabs into one card).


if __name__ == "__main__":
    unittest.main()
