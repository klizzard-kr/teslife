"""v1.24.0: one 「주행 패턴」 card with 월별 · 요일별 · 시간대별 bars that all filter each other."""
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
VID = "VINPATTERN2"


class VersionTests(unittest.TestCase):
    def test_version_strings(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.0"', HTML)
        self.assertIn('{ version: "1.24.0"', HTML)
        self.assertIn('{ version: "1.23.2"', HTML)
        self.assertIn("현재 버전은 v1.24.0입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.0`", DESIGN)
        self.assertTrue(CHANGELOG.split("\n## ")[1].startswith("v1.24.0"))


class CardMarkupTests(unittest.TestCase):
    def card(self) -> str:
        i = HTML.index('<section class="card" id="trips-pattern">')
        return HTML[i:HTML.index("</section>", i)]

    def test_one_card_three_charts_no_tabs(self) -> None:
        card = self.card()
        order = [card.index(k) for k in ('id="pat-filter"', 'id="pat-month"', 'id="pat-week"', 'id="pat-hour"')]
        self.assertEqual(order, sorted(order))
        for gone in ("pat-seg", "data-pat-view", "pat-trend-view", "pat-pattern-view", "pat-month-note", ">추이<", ">패턴<"):
            self.assertNotIn(gone, card)
        for gone in ("showPatView", "drawPatMonth", "drawPatPattern", "let patView", '.pat-seg'):
            self.assertNotIn(gone, HTML)
        self.assertIn('localStorage.removeItem("teslife-pat-view")', HTML)
        self.assertIn('data-i18n-en="By month">월별</p>', card)

    def test_map_code_untouched(self) -> None:
        # the map fix of v1.23.x stays as it was
        base = (ROOT / "web/static/naver-map.js").read_text(encoding="utf-8")
        self.assertTrue(base)
        self.assertIn("function drawRoadLevels(", HTML)

    def test_refresh_uses_trend_payload_and_period(self) -> None:
        i = HTML.index("async function refreshTrips(")
        body = HTML[i:HTML.index("\n    }\n", i)]
        self.assertIn('fetchJson(apiPath("/api/trips/trend", q))', body)
        self.assertIn("renderPattern(trend, r);", body)


class ServerMonthGridTests(unittest.TestCase):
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

    def test_month_grids_sum_to_totals(self) -> None:
        self.trip("2026-11-06T23:30:00Z", 12.0)   # 11-07 Sat 08:30 KST
        self.trip("2026-11-07T00:10:00Z", 3.0)    # Sat 09:10
        self.trip("2026-11-30T15:10:00Z", 20.0)   # 12-01 Tue 00:10, December
        self.trip("2026-12-05T09:00:00Z", 0.03)   # Sat 18:00, a parking shuffle
        t = menu.trips_trend(self.conn, VID, "2026-11-01", "2027-01-31")
        months = t["pattern"]["months"]
        self.assertEqual(sorted(months), ["2026-11", "2026-12"])          # no empty month in the map
        self.assertEqual([m["month"] for m in t["monthly"]], ["2026-11", "2026-12", "2027-01"])
        self.assertEqual(months["2026-11"]["km"][5][8], 12.0)
        self.assertEqual(months["2026-11"]["km"][5][9], 3.0)
        self.assertEqual(months["2026-12"]["km"][1][0], 20.0)
        self.assertEqual(months["2026-12"]["trips"][5][18], 1)
        for k in ("km", "trips"):
            total = [[sum(months[m][k][d][h] for m in months) for h in range(24)] for d in range(7)]
            for d in range(7):
                for h in range(24):
                    self.assertAlmostEqual(total[d][h], t["pattern"][k][d][h])
        for m in t["monthly"]:
            g = months.get(m["month"])
            self.assertEqual(sum(map(sum, g["trips"])) if g else 0, m["trips"])
            self.assertAlmostEqual(round(sum(map(sum, g["km"])), 2) if g else 0, m["km"])

    def test_empty(self) -> None:
        t = menu.trips_trend(self.conn, VID, "2026-11-01", "2026-11-30")
        self.assertEqual(t["pattern"]["months"], {})


_STUB = r"""
const els = {};
function el(id) {
  if (!els[id]) els[id] = { id, innerHTML: "", textContent: "", hidden: false, _cls: new Set(),
    classList: { toggle(c, on) { if (on) els[id]._cls.add(c); else els[id]._cls.delete(c); }, add(c) { els[id]._cls.add(c); } },
    querySelectorAll() { return []; }, addEventListener() {}, setAttribute() {} };
  return els[id];
}
const document = { getElementById: el, querySelectorAll: () => [] };
const removed = [];
const localStorage = { getItem: () => null, setItem() {}, removeItem(k) { removed.push(k); } };
let LANG = "ko";
function uiLang() { return LANG; }
function seoulToday() { return "2026-12-09"; }
function tone(n) { return "#" + n; }
function escHtml(v) { return String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;"); }
function fmt(n, d) { return Number(n).toFixed(d || 0).replace(/\.0+$/, ""); }
"""


def _grid():
    return {"km": [[0.0] * 24 for _ in range(7)], "trips": [[0] * 24 for _ in range(7)]}


def _data() -> dict:
    nov, dec = _grid(), _grid()
    for g, d, h, km in ((nov, 5, 8, 12.0), (nov, 5, 18, 3.0), (dec, 1, 0, 20.0), (dec, 5, 18, 0.03), (dec, 0, 17, 5.5)):
        g["km"][d][h] += km
        g["trips"][d][h] += 1
    total = _grid()
    for g in (nov, dec):
        for d in range(7):
            for h in range(24):
                total["km"][d][h] += g["km"][d][h]
                total["trips"][d][h] += g["trips"][d][h]
    return {"trip_count": 5,
            "monthly": [{"month": "2026-10", "km": 0, "trips": 0}, {"month": "2026-11", "km": 15.0, "trips": 2},
                        {"month": "2026-12", "km": 25.53, "trips": 3}],
            "pattern": {**total, "months": {"2026-11": nov, "2026-12": dec}}}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PatternScriptTests(unittest.TestCase):
    def _run(self, tail: str) -> dict:
        i = HTML.index("    // ---------------------------------------------------------------- 주행 패턴")
        j = HTML.index("    async function refreshBattery() {")
        src = _STUB + HTML[i:j] + "\nconst DATA = " + json.dumps(_data()) + ";\n" + tail
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_three_charts_and_values(self) -> None:
        out = self._run(r"""
renderPattern(DATA, {from: "2026-10-01", to: "2026-12-09"});
const bars = (id) => (els[id].innerHTML.match(/class="pat-bar"/g) || []).length;
const vals = (id) => [...els[id].innerHTML.matchAll(/class="pat-val"[^>]*>([^<]*)</g)].map(x => x[1]);
process.stdout.write(JSON.stringify({m: bars("pat-month"), w: bars("pat-week"), h: bars("pat-hour"),
  mv: vals("pat-month"), wv: vals("pat-week"), hv: vals("pat-hour"),
  rot: (els["pat-hour"].innerHTML.match(/rotate\(-90 /g) || []).length,
  weekRot: /rotate/.test(els["pat-week"].innerHTML), axis: els["pat-hour"].innerHTML.match(/>(\d+)시</g),
  body: els["pat-body"].hidden, removed, filter: els["pat-filter"].innerHTML}));
""")
        self.assertEqual((out["m"], out["w"], out["h"]), (3, 7, 24))
        self.assertEqual(out["mv"], ["15", "25.5"])                 # empty October: no bar, no label
        self.assertEqual(out["wv"], ["5.5", "20", "15"])
        self.assertEqual(out["hv"], ["20", "12", "5.5", "3"])       # 18시: 3 + 0.03 -> 3
        self.assertEqual(out["rot"], 4)                             # every hour value written upward
        self.assertFalse(out["weekRot"])
        self.assertEqual(out["axis"], [">0시<", ">6시<", ">12시<", ">18시<"])
        self.assertFalse(out["body"])
        self.assertEqual(out["removed"], ["teslife-pat-view"])
        self.assertIn("전체 · 40.5 km · 5회", out["filter"])

    def test_small_values_read_lt_01(self) -> None:
        out = self._run(r"""
process.stdout.write(JSON.stringify([patKm(0.03), patKm(0.049), patKm(0.05), patKm(0), patKm(0.25), patKm(123.4)]));
""")
        self.assertEqual(out, ["<0.1", "<0.1", "0.1", "0", "0.3", "123"])

    def test_lt_label_is_escaped_in_bars(self) -> None:
        out = self._run(r"""
renderPattern(DATA, {from: "2026-10-01", to: "2026-12-09"});
patPick("m", "2026-12", {n: 3}); patPick("hr", 18, {n: 1});
process.stdout.write(JSON.stringify({w: els["pat-week"].innerHTML, raw: /><0\.1</.test(els["pat-week"].innerHTML)}));
""")
        self.assertIn(">&lt;0.1</text>", out["w"])
        self.assertFalse(out["raw"])

    def test_three_way_filter(self) -> None:
        out = self._run(r"""
renderPattern(DATA, {from: "2026-10-01", to: "2026-12-09"});
const S = () => { const s = patSums(patCube()); return {mo: s.mo.map(v => +v.km.toFixed(2)), wd: s.wd.map(v => +v.km.toFixed(2)),
  hr18: +s.hr[18].km.toFixed(2), hr0: s.hr[0].km, all: [+s.all.km.toFixed(2), s.all.n]}; };
const r = {};
patPick("m", "2026-12", {n: 3}); r.dec = S(); r.decText = els["pat-filter"].innerHTML;
patPick("wd", 5, {n: 1}); r.decSat = S(); r.decSatText = els["pat-filter"].innerHTML;
patPick("hr", 18, {n: 1}); r.all3 = S(); r.all3Text = els["pat-filter"].innerHTML;
patPick("m", "2026-12", {n: 1}); r.satHr = S();
patPick("m", "2026-10", {n: 0}); r.emptyIgnored = patSel.m;
renderPattern(DATA, {recent: 5}); r.cleared = patSel;
process.stdout.write(JSON.stringify(r));
""")
        dec = out["dec"]
        self.assertEqual(dec["mo"], [0, 15.0, 25.53])               # month bars ignore the month pick
        self.assertEqual(dec["wd"], [5.5, 20.0, 0, 0, 0, 0.03, 0])  # December only
        self.assertEqual(dec["hr18"], 0.03)
        self.assertEqual(dec["all"], [25.53, 3])
        self.assertIn("<strong>12월만</strong> · 25.5 km · 3회", out["decText"])
        sat = out["decSat"]
        self.assertEqual(sat["mo"], [0, 15.0, 0.03])                # Saturdays per month
        self.assertEqual(sat["hr0"], 0)                             # December Saturdays: nothing at 0시
        self.assertIn("12월 · 토요일만</strong> · &lt;0.1 km · 1회", out["decSatText"])
        self.assertEqual(out["all3"]["all"], [0.03, 1])
        self.assertIn("12월 · 토요일 · 18시만", out["all3Text"])
        self.assertIn("전체 보기", out["all3Text"])
        self.assertEqual(out["satHr"]["all"], [3.03, 2])            # month cleared, Sat 18시 stays
        self.assertIsNone(out["emptyIgnored"])
        self.assertEqual(out["cleared"], {"m": None, "wd": None, "hr": None})

    def test_empty_and_english(self) -> None:
        out = self._run(r"""
renderPattern(null, {recent: 5});
const empty = { shown: !els["pat-empty"]._cls.has("hidden"), body: els["pat-body"].hidden };
LANG = "en";
renderPattern(DATA, {from: "2026-10-01", to: "2026-12-09"});
patPick("m", "2026-11", {n: 2});
process.stdout.write(JSON.stringify({empty, week: els["pat-week"].innerHTML.includes(">Sat<"),
  hour: els["pat-hour"].innerHTML.includes(">18:00<"), month: els["pat-month"].innerHTML.includes(">Nov<"),
  filter: els["pat-filter"].innerHTML}));
""")
        self.assertEqual(out["empty"], {"shown": True, "body": True})
        self.assertTrue(out["week"] and out["hour"] and out["month"])
        self.assertIn("Nov only</strong> · 15 km · 2 trips", out["filter"])


if __name__ == "__main__":
    unittest.main()
