"""v1.23.0: the 전비 card on the 주행 tab becomes 「주행 패턴」 ([추이] monthly km, [패턴] weekday x hour)."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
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
        self.assertIn('const APP_VERSION = "v1.23.0"', HTML)
        self.assertIn('{ version: "1.23.0"', HTML)
        self.assertIn('{ version: "1.22.1"', HTML)
        self.assertIn("현재 버전은 v1.23.0입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.23.0`", DESIGN)
        self.assertTrue(CHANGELOG.split("\n## ")[1].startswith("v1.23.0"))


class CardMarkupTests(unittest.TestCase):
    def test_card_replaces_eff_and_has_two_tabs(self) -> None:
        i = HTML.index('id="tab-trips"')
        end = HTML.index('id="tab-charges"')
        trips = HTML[i:end]
        self.assertIn('id="trips-pattern"', trips)
        self.assertNotIn('id="trips-eff"', HTML)
        self.assertNotIn("function drawDrvTrend(", HTML)
        card = trips[trips.index('id="trips-pattern"'):]
        self.assertLess(card.index('data-pat-view="trend"'), card.index('data-pat-view="pattern"'))
        self.assertIn(">추이</button>", card)
        self.assertIn(">패턴</button>", card)
        self.assertIn('data-i18n-en="Driving pattern">주행 패턴</h2>', card)
        # map card stays above, pattern card is the last card of the tab
        self.assertLess(trips.index('id="trips-map-card"'), trips.index('id="trips-pattern"'))

    def test_refresh_uses_trend_payload_and_period(self) -> None:
        i = HTML.index("async function refreshTrips(")
        body = HTML[i:HTML.index("\n    }\n", i)]
        self.assertIn('fetchJson(apiPath("/api/trips/trend", q))', body)
        self.assertIn("renderPattern(trend, r);", body)

    def test_theme_repaint(self) -> None:
        i = HTML.index("function repaintThemeSurfaces(")
        self.assertIn("if (patData) paintPattern();", HTML[i:HTML.index("\n    }\n", i)])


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


_STUB = r"""
const els = {};
function el(id) {
  if (!els[id]) els[id] = { id, innerHTML: "", textContent: "", hidden: false, _cls: new Set(),
    classList: { toggle(c, on) { if (on) els[id]._cls.add(c); else els[id]._cls.delete(c); }, add(c) { els[id]._cls.add(c); } },
    querySelectorAll() { return []; }, addEventListener() {}, setAttribute() {} };
  return els[id];
}
const document = { getElementById: el, querySelectorAll: () => [] };
const localStorage = { getItem: () => null, setItem() {} };
let LANG = "ko";
function uiLang() { return LANG; }
function seoulToday() { return "2026-12-09"; }
function tone(n) { return "#" + n; }
function escHtml(v) { return String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;"); }
function fmt(n, d) { return Number(n).toFixed(d || 0).replace(/\.0+$/, ""); }
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PatternScriptTests(unittest.TestCase):
    def _run(self, tail: str) -> dict:
        i = HTML.index("    // ---------------------------------------------------------------- 주행 패턴")
        j = HTML.index("    async function refreshBattery() {")
        data = {
            "trip_count": 4,
            "monthly": [{"month": "2026-11", "km": 15.0, "trips": 2}, {"month": "2026-12", "km": 20.0, "trips": 1}],
            "pattern": {"km": [[0.0] * 24 for _ in range(7)], "trips": [[0] * 24 for _ in range(7)]},
        }
        for d, h, km in ((5, 8, 12.0), (5, 18, 3.0), (1, 0, 20.0), (0, 18, 5.5)):
            data["pattern"]["km"][d][h] = km
            data["pattern"]["trips"][d][h] = 1
        src = _STUB + HTML[i:j] + "\nconst DATA = " + json.dumps(data) + ";\n" + tail
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_trend_bars_and_month_tap(self) -> None:
        out = self._run("""
renderPattern(DATA, {from: "2026-11-01", to: "2026-12-09"});
const a = els["pat-month"].innerHTML;
patMonthPick = "2026-12"; drawPatMonth();
process.stdout.write(JSON.stringify({bars: (a.match(/class="pat-bar"/g) || []).length, nov: a.includes(">11월<"),
  note: els["pat-month-note"].textContent, trendHidden: els["pat-trend-view"].hidden, patHidden: els["pat-pattern-view"].hidden}));
""")
        self.assertEqual(out["bars"], 2)
        self.assertTrue(out["nov"])
        self.assertEqual(out["note"], "12월 · 20 km · 1회")
        self.assertFalse(out["trendHidden"])
        self.assertTrue(out["patHidden"])

    def test_linked_filters(self) -> None:
        out = self._run("""
renderPattern(DATA, {from: "2026-11-01", to: "2026-12-09"});
showPatView("pattern");
const bars = (id) => (els[id].innerHTML.match(/class="pat-bar"/g) || []).length;
const axis = (els["pat-hour"].innerHTML.match(/>(\\d+)시</g) || []);
const all = sumOf(patSums(patGrid()));
function sumOf(s) { return { wd: s.wd.map(v => v.km), hr: s.hr.map(v => v.km) }; }
patPick("wd", 5, { n: 2 });                // 토요일
const sat = sumOf(patSums(patGrid())); const satText = els["pat-filter"].innerHTML;
patPick("hr", 18, { n: 1 });               // + 18시
const both = sumOf(patSums(patGrid())); const bothText = els["pat-filter"].innerHTML;
patPick("wd", 5, { n: 1 });                // 토요일 again clears it, 18시 stays
const hrOnly = sumOf(patSums(patGrid()));
patPick("hr", 18, { n: 1 });
patPick("hr", 3, { n: 0 });                // empty bar: nothing picked
process.stdout.write(JSON.stringify({wdBars: bars("pat-week"), hrBars: bars("pat-hour"), axis,
  all, sat, satText, both, bothText, hrOnly, sel: patSel, patHidden: els["pat-pattern-view"].hidden}));
""")
        self.assertEqual(out["wdBars"], 7)
        self.assertEqual(out["hrBars"], 24)
        self.assertEqual(out["axis"], [">0시<", ">6시<", ">12시<", ">18시<"])
        self.assertEqual(out["all"]["wd"], [5.5, 20.0, 0, 0, 0, 15.0, 0])
        self.assertEqual(out["all"]["hr"][18], 8.5)
        # 토요일: hours show Saturday only; weekdays unchanged
        self.assertEqual(out["sat"]["hr"][18], 3.0)
        self.assertEqual(out["sat"]["hr"][0], 0)
        self.assertEqual(out["sat"]["wd"], out["all"]["wd"])
        self.assertIn("토요일만", out["satText"])
        self.assertIn("15 km · 2회", out["satText"])
        self.assertIn("전체 보기", out["satText"])
        # + 18시: weekdays show 18시 only
        self.assertEqual(out["both"]["wd"], [5.5, 0, 0, 0, 0, 3.0, 0])
        self.assertIn("토요일 · 18시만", out["bothText"])
        self.assertEqual(out["hrOnly"]["hr"], out["all"]["hr"])
        self.assertEqual(out["sel"], {"wd": None, "hr": None})
        self.assertFalse(out["patHidden"])

    def test_empty_and_english(self) -> None:
        out = self._run("""
renderPattern(null, {recent: 5});
const empty = { shown: !els["pat-empty"]._cls.has("hidden"), t: els["pat-trend-view"].hidden, p: els["pat-pattern-view"].hidden };
LANG = "en";
renderPattern(DATA, {recent: 5});
showPatView("pattern");
process.stdout.write(JSON.stringify({empty, week: els["pat-week"].innerHTML.includes(">Sat<"),
  hour: els["pat-hour"].innerHTML.includes(">18:00<"), filter: els["pat-filter"].innerHTML}));
""")
        self.assertEqual(out["empty"], {"shown": True, "t": True, "p": True})
        self.assertTrue(out["week"])
        self.assertTrue(out["hour"])
        self.assertIn("All · 40.5 km · 4 trips", out["filter"])


if __name__ == "__main__":
    unittest.main()
