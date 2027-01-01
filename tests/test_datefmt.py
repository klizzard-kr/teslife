"""User-facing month/day dates drop zero padding; clock times stay HH:MM."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from process import KST, connect as process_connect, parse_ts
from process import maintenance as m
from process.alerts import _kst
from web.notice_view import _event_ts

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    i = HTML.index("function " + name + "(")
    return HTML[i:HTML.index("\n    }\n", i) + 6]


def _const(name: str) -> str:
    i = HTML.index("const " + name + " =")
    return HTML[i:HTML.index(";\n", i) + 2]


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PageDateTests(unittest.TestCase):
    def _run(self, src: str) -> str:
        return subprocess.run(["node", "-e", src], capture_output=True, text=True, check=True).stdout

    def test_fmt_seoul_drops_month_and_day_padding(self) -> None:
        src = (
            "function uiLang(){ return 'ko'; }\n"
            + _fn("fmtSeoul")
            + "const out=["
            + "fmtSeoul('2026-12-31T15:05:00Z'),"
            + "fmtSeoul('2027-01-14T15:05:00Z'),"
            + "fmtSeoul('2026-12-30T00:05:00Z'),"
            + "fmtSeoul('2026-01-01T00:05:00Z')"
            + "];\nprocess.stdout.write(JSON.stringify(out));"
        )
        got = json.loads(self._run(src))
        self.assertEqual(got, ["1/1 00:05", "1/15 00:05", "12/30 09:05", "1/1 09:05"])
        seoul = _fn("fmtSeoul")
        self.assertIn('day: "numeric"', seoul)
        self.assertNotIn('day: "2-digit"', seoul)
        self.assertIn('hour: "2-digit"', seoul)
        self.assertIn('minute: "2-digit"', seoul)

    def test_charge_and_trip_rows_use_fmt_seoul(self) -> None:
        charges = HTML[HTML.index("function renderChargeRows("):HTML.index("function openChargeDetail(")]
        trips = HTML[HTML.index("function renderTripRows("):HTML.index("function fmtDetailWhen(")]
        self.assertIn("fmtSeoul(c.start_ts)", charges)
        self.assertIn("fmtHm(c.end_ts)", charges)
        self.assertIn("fmtSeoul(t.start_ts)", trips)
        self.assertIn("fmtHm(t.end_ts)", trips)
        self.assertIn("fmtDetailWhen(c.start_ts, c.end_ts)", HTML)
        live = _fn("liveChargeCard")
        self.assertIn('add("시작", fmtSeoul(c.start_ts))', live)
        pairs = _fn("chargeDetailPairs")
        self.assertIn('add("시작", fmtSeoul(c.start_ts))', pairs)
        self.assertIn("fmtHm(c.end_ts)", pairs)

    def test_detail_period_ledger_and_notice_dates(self) -> None:
        src = (
            "function uiLang(){ return 'ko'; }\n"
            + _const("seoulToday")
            + _fn("fmtHm")
            + _fn("fmtSeoul")
            + HTML[HTML.index("const seoulDay ="):HTML.index("function tlFill(")]
            + _fn("fmtDetailWhen")
            + _fn("mdText")
            + _fn("fmtLedgerDate")
            + _fn("noticeWhen")
            + _fn("noticeFullWhen")
            + "const year=seoulToday().slice(0,4);\n"
            + "const out={"
            + "same:fmtDetailWhen('2026-12-31T15:05:00Z','2026-12-31T16:20:00Z'),"
            + "over:fmtDetailWhen('2026-12-31T14:50:00Z','2026-12-31T16:10:00Z'),"
            + "md:mdText('2027-01-01')+' / '+mdText('2027-01-15')+' / '+mdText('2026-12-30'),"
            + "ledgerNow:fmtLedgerDate(year+'-01-01'),"
            + "ledgerOld:fmtLedgerDate('2020-01-01'),"
            + "notice:noticeWhen('2020-01-01T00:05:00Z'),"
            + "full:noticeFullWhen('2027-01-01T00:05:00Z')"
            + "};\nprocess.stdout.write(JSON.stringify(out));"
        )
        got = json.loads(self._run(src))
        self.assertEqual(got["same"], "2027. 1. 1. (금) · 00:05–01:20")
        self.assertEqual(got["over"], "12/31 23:50–1/1 01:10")
        self.assertEqual(got["md"], "1/1 / 1/15 / 12/30")
        self.assertEqual(got["ledgerNow"], "1/1")
        self.assertEqual(got["ledgerOld"], "2020. 1. 1.")
        self.assertEqual(got["notice"], "1/1 09:05")
        self.assertEqual(got["full"], "2027. 1. 1. 09:05")

    def test_maintenance_and_settings_dates_use_ledger_format(self) -> None:
        self.assertIn('fmtLedgerDate(st.mounted_since.date)', HTML)
        self.assertIn('fmtLedgerDate(tireSeasonDue)', HTML)
        self.assertIn('fmtLedgerDate(st.purchase_date)', HTML)
        self.assertIn('fmtLedgerDate(it.next_due_date)', HTML)
        self.assertIn('fmtLedgerDate(it.last_record.date)', HTML)
        self.assertIn('fmtLedgerDate(r.date)', HTML)
        self.assertIn('fmtLedgerDate(r.effective_from)', HTML)
        self.assertIn('form.date.value = seoulToday()', HTML)
        self.assertIn('type="date"', HTML)


class ServerDateTests(unittest.TestCase):
    def test_alert_stamp_has_no_month_or_day_padding(self) -> None:
        self.assertEqual(_kst("2026-12-31T15:05:00Z"), "1/1 00:05")
        self.assertEqual(_kst("2027-01-14T15:05:00Z"), "1/15 00:05")
        self.assertEqual(_kst("2026-12-30T00:05:00Z"), "12/30 09:05")
        self.assertEqual(_kst(datetime(2026, 11, 6, 0, 0, tzinfo=KST)), "11/6 00:00")

    def test_notice_stamp_parser_accepts_unpadded_dates(self) -> None:
        self.assertEqual(
            _event_ts("sentry_alarm:x", "감시 경보 1/1 09:05 · 차 주변을 확인해 보세요", "2027-01-01T01:00:00Z"),
            "2027-01-01T00:05:00Z",
        )
        self.assertEqual(
            _event_ts("sentry_alarm:x", "감시 경보 01/01 09:05 · 차 주변을 확인해 보세요", "2027-01-01T01:00:00Z"),
            "2027-01-01T00:05:00Z",
        )

    def test_consumable_due_text_and_other_day_update(self) -> None:
        self.assertEqual(m._md("2027-01-01"), "1/1")
        self.assertEqual(m._md("2027-01-15"), "1/15")
        self.assertEqual(m._md("2026-12-30"), "12/30")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        conn = process_connect(Path(folder.name) / "signals.db")
        self.addCleanup(conn.close)
        sent: list[dict] = []

        def sender(payload: dict) -> tuple[bool, str]:
            sent.append(payload)
            return True, "http 200"

        class Ev:
            def latest(self, name: str):
                return {
                    "SoftwareUpdateScheduledStartTime": "2027-01-01T18:05:00Z",
                    "SoftwareUpdateExpectedDurationMinutes": 25,
                    "SoftwareUpdateVersion": "2026.38.1",
                    "SoftwareUpdateAvailable": True,
                }.get(name)

        # scheduled_local reads the reported instant as Pacific wall clock, then stores that clock as KST.
        now = parse_ts("2026-12-31T00:00:00Z")
        m.check_update_scheduled(conn, "car", Ev(), now, sender)
        self.assertEqual(sent[-1]["message"], "소프트웨어 업데이트 2026.38.1 · 1/1 10:05에 설치 예약, 약 25분")


if __name__ == "__main__":
    unittest.main()
