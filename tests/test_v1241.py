"""v1.24.1: the 「주행 패턴」 card is independent of the 주행 tab's 기간, like the battery card on 충전."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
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
VID = "VINPATTERN3"


def _fn(name: str) -> str:
    i = HTML.index(name)
    return HTML[i:HTML.index("\n    }\n", i)]


class VersionTests(unittest.TestCase):
    def test_version_strings(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.1"', HTML)
        self.assertIn('{ version: "1.24.1"', HTML)
        self.assertIn('{ version: "1.24.0"', HTML)
        self.assertIn("현재 버전은 v1.24.1입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.1`", DESIGN)
        self.assertTrue(CHANGELOG.split("\n## ")[1].startswith("v1.24.1"))


class IndependentCardTests(unittest.TestCase):
    def test_trips_refresh_does_not_fetch_the_pattern_with_the_period(self) -> None:
        body = _fn("async function refreshTrips(")
        self.assertNotIn("/api/trips/trend", body)
        self.assertIn("refreshPattern();", body)
        # the period still drives the list, the summary and the map
        for kept in ('fetchJson(apiPath("/api/trips/summary", q))', 'fetchJson(apiPath("/api/trips", listQ))',
                     'fetchJson(apiPath("/api/map/routes", q))'):
            self.assertIn(kept, body)

    def test_pattern_asks_for_all_trips_and_keeps_the_answer(self) -> None:
        body = _fn("async function refreshPattern(")
        self.assertIn('fetchJson(apiPath("/api/trips/trend"))', body)
        self.assertNotIn("periodQuery", body)
        self.assertIn("patRev === dataRev", body)          # cached until data_rev changes
        render = _fn("function renderPattern(")
        self.assertNotIn("patKey", HTML.replace("refreshPattern", ""))
        self.assertNotIn("patSel = { m: null", render)      # a new answer never clears the picks

    def test_empty_text_has_no_period(self) -> None:
        i = HTML.index('<section class="card" id="trips-pattern">')
        card = HTML[i:HTML.index("</section>", i)]
        self.assertIn('data-i18n-en="No trips yet">아직 주행 기록이 없어요</p>', card)
        self.assertNotIn("이 기간", card)

    def test_design_says_all_records(self) -> None:
        i = DESIGN.index("- **주행 패턴**:")
        bullet = DESIGN[i:DESIGN.index("\n- ", i + 5)] if "\n- " in DESIGN[i + 5:] else DESIGN[i:]
        self.assertIn("모든 주행 기록", bullet)
        self.assertNotIn("위 기간 버튼의 기간을 따르고", bullet)


class ServerAllTripsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "signals.db"
        c = sqlite3.connect(db)
        ensure_process_schema(c)
        c.close()
        self.conn = ledger_connect(db)
        self.addCleanup(self.conn.close)
        for start, km in (("2026-10-20T02:00:00Z", 5.0), ("2026-11-06T23:30:00Z", 12.0),
                          ("2026-11-30T15:10:00Z", 20.0), ("2026-12-05T09:00:00Z", 3.0)):
            self.conn.execute("INSERT INTO trips (vehicle_id, start_ts, end_ts, km, kwh) VALUES (?,?,?,?,?)",
                              (VID, start, start, km, km / 6))
        self.conn.commit()

    def test_no_period_returns_every_trip(self) -> None:
        now = datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc)
        every = menu.trips_trend(self.conn, VID, None, None, None, now=now)
        self.assertEqual(every["trip_count"], 4)
        self.assertEqual([(m["month"], m["trips"]) for m in every["monthly"]],
                         [("2026-10", 1), ("2026-11", 1), ("2026-12", 2)])
        dec = menu.trips_trend(self.conn, VID, "2026-12-01", "2026-12-09", None, now=now)
        self.assertEqual(dec["trip_count"], 2)   # 11-30 15:10Z = 12-01 KST; the period still narrows the API for other callers


_STUB = r"""
const els = {};
function el(id) {
  if (!els[id]) els[id] = { id, innerHTML: "", textContent: "", hidden: false, _cls: new Set(),
    classList: { toggle(c, on) { if (on) els[id]._cls.add(c); else els[id]._cls.delete(c); }, add(c) { els[id]._cls.add(c); } },
    querySelectorAll() { return []; }, addEventListener() {}, setAttribute() {} };
  return els[id];
}
const document = { getElementById: el, querySelectorAll: () => [] };
const localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
let LANG = "ko";
function uiLang() { return LANG; }
function seoulToday() { return "2026-12-09"; }
function tone(n) { return "#" + n; }
function escHtml(v) { return String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;"); }
function fmt(n, d) { return Number(n).toFixed(d || 0).replace(/\.0+$/, ""); }
let dataRev = null;
const CALLS = [];
let FAIL = false;
const fetchJson = async (u) => { CALLS.push(u); if (FAIL) throw new Error("x"); return DATA; };
function apiPath(p) { return p; }
"""


def _grid():
    return {"km": [[0.0] * 24 for _ in range(7)], "trips": [[0] * 24 for _ in range(7)]}


def _data() -> dict:
    nov = _grid()
    nov["km"][5][18] = 3.0
    nov["trips"][5][18] = 2
    return {"trip_count": 2, "monthly": [{"month": "2026-11", "km": 3.0, "trips": 2}],
            "pattern": {**nov, "months": {"2026-11": nov}}}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PatternFetchTests(unittest.TestCase):
    def _run(self, tail: str) -> dict:
        i = HTML.index("    // ---------------------------------------------------------------- 주행 패턴")
        j = HTML.index("    async function refreshBattery() {")
        src = _STUB + HTML[i:j] + "\nconst DATA = " + json.dumps(_data()) + ";\n(async () => {\n" + tail + "\n})();"
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_fetch_once_cache_and_new_data(self) -> None:
        out = self._run(r"""
await refreshPattern();                       // first show of the 주행 tab
await refreshPattern();                       // period change -> same data_rev -> no request
patPick("wd", 5, {n: 2}); patPick("hr", 18, {n: 2});
await refreshPattern();                       // period change again
const kept = Object.assign({}, patSel);
dataRev = "r2";                               // a new trip arrived
await refreshPattern();
process.stdout.write(JSON.stringify({calls: CALLS, kept, after: patSel, body: els["pat-body"].hidden}));
""")
        self.assertEqual(out["calls"], ["/api/trips/trend", "/api/trips/trend"])
        self.assertEqual(out["kept"], {"m": None, "wd": 5, "hr": 18})
        self.assertEqual(out["after"], {"m": None, "wd": 5, "hr": 18})
        self.assertFalse(out["body"])

    def test_failure_keeps_last_answer_and_retries(self) -> None:
        out = self._run(r"""
await refreshPattern();
patPick("m", "2026-11", {n: 2});
dataRev = "r2"; FAIL = true;
await refreshPattern();
const kept = { body: els["pat-body"].hidden, sel: Object.assign({}, patSel) };
FAIL = false;
await refreshPattern();
process.stdout.write(JSON.stringify({calls: CALLS.length, kept}));
""")
        self.assertEqual(out["calls"], 3)
        self.assertEqual(out["kept"], {"body": False, "sel": {"m": "2026-11", "wd": None, "hr": None}})


if __name__ == "__main__":
    unittest.main()
