"""v1.22.0: locate button, hidden desiccant, item names, tire set list."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from ledger import connect as ledger_connect
from ledger.consumables import (
    HIDDEN_ITEM_IDS,
    due_items,
    list_items,
    save_replacement,
    seed_consumables,
    update_item,
)
from ledger import tiresets as T
from process import connect as process_connect

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs/DESIGN.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VID = "V1220"
TODAY = date(2026, 12, 2)


def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    j = src.index(end, i)
    return src[i:j]


class VersionTests(unittest.TestCase):
    def test_version_strings(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)
        self.assertIn("현재 버전은 v1.24.10입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.10`", DESIGN)
        self.assertIn("## v1.22.0", CHANGELOG)
        self.assertIn('{ version: "1.22.0"', HTML)


class LocateButtonTests(unittest.TestCase):
    def test_saved_home_only_recenters(self) -> None:
        fn = _between(HTML, "function movePinToCar(", "async function showCarLocMap(")
        self.assertIn('aria-label", "차 위치로 이동해요"', HTML)
        self.assertIn('btn.title = "차 위치로 이동해요"', HTML)
        self.assertIn("if (homeSaved())", fn)
        self.assertLess(fn.index("if (homeSaved())"), fn.index("pinMoved = true"))
        self.assertIn("centerOnCar(ll)", fn)
        self.assertIn("carLocMap.setView(", HTML)
        self.assertIn("return;", fn[fn.index("if (homeSaved())"):fn.index("pinMoved = true")])
        # no home yet: the pin still moves and the save control can appear
        self.assertIn("setPinAction(\"save\")", fn)


class ConsumableCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = process_connect(Path(self.tmp.name) / "signals.db")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "INSERT INTO signals (vehicle_id, ts, name, value) VALUES (?, ?, 'Odometer', ?)",
            (VID, "2026-12-02T00:00:00Z", json.dumps(12000.0)),
        )
        self.conn.commit()

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_old_desiccant_row_stays_but_is_hidden(self) -> None:
        seed_consumables(self.conn)
        with self.conn:
            self.conn.execute(
                "INSERT INTO consumable_items (vehicle_id, id, name, interval_km, interval_months, "
                "rule, warn_before_km, warn_before_days, active) "
                "VALUES (?, 'cons-ac-desiccant', '에어컨 제습제', NULL, NULL, 'as_needed', 500, 14, 1)",
                (VID,),
            )
            self.conn.execute(
                "INSERT INTO replacements (vehicle_id, id, item_id, date, odometer_km, price_krw, action) "
                "VALUES (?, 'rep-des', 'cons-ac-desiccant', '2026-09-01', 1000, 0, 'replace')",
                (VID,),
            )
            self.conn.execute(
                "INSERT INTO ledger (vehicle_id, id, date, category, amount_krw, memo, source) "
                "VALUES (?, 'led-des', '2026-09-01', 'maintenance', 12000, '에어컨 제습제', 'manual')",
                (VID,),
            )
            self.conn.execute(
                "UPDATE consumable_items SET name = '우리 워셔' WHERE id = 'cons-washer'"
            )
        before_reps = self.conn.execute("SELECT COUNT(*) FROM replacements").fetchone()[0]
        before_led = self.conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        seed_consumables(self.conn)
        row = self.conn.execute(
            "SELECT name, active FROM consumable_items WHERE id = 'cons-ac-desiccant'"
        ).fetchone()
        self.assertEqual(tuple(row), ("에어컨 제습제", 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM replacements").fetchone()[0], before_reps)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0], before_led)
        shown = {i["id"] for i in list_items(self.conn, VID, as_of=TODAY)}
        self.assertNotIn("cons-ac-desiccant", shown)
        self.assertIn("cons-washer", shown)
        self.assertNotIn("cons-ac-desiccant", {i["id"] for i in due_items(self.conn, VID, as_of=TODAY)})
        self.assertEqual(
            self.conn.execute("SELECT name FROM consumable_items WHERE id = 'cons-washer'").fetchone()[0],
            "우리 워셔",
        )
        self.assertIn("cons-ac-desiccant", HIDDEN_ITEM_IDS)
        self.assertIn('it.id !== "cons-ac-desiccant"', HTML)

    def test_default_names_rename_and_alignment_phrase(self) -> None:
        seed_consumables(self.conn)
        with self.conn:
            self.conn.execute("UPDATE consumable_items SET name = '워셔액 점검' WHERE id = 'cons-washer'")
            self.conn.execute(
                "UPDATE consumable_items SET name = '브레이크 패드 점검' WHERE id = 'cons-brake-pads'"
            )
        update_item(self.conn, VID, {"id": "cons-coolant", "name": "냉각수 직접"})
        seed_consumables(self.conn)
        names = {
            r["id"]: r["name"]
            for r in self.conn.execute("SELECT id, name FROM consumable_items WHERE vehicle_id = ?", (VID,))
        }
        self.assertEqual(names["cons-washer"], "워셔액")
        self.assertEqual(names["cons-brake-pads"], "브레이크 패드")
        self.assertEqual(names["cons-coolant"], "냉각수 직접")
        items = {i["id"]: i for i in list_items(self.conn, VID, as_of=TODAY)}
        self.assertEqual(items["cons-alignment"]["interval_label"], "필요 시 점검")
        self.assertEqual(items["cons-alignment"]["default_action"], "service")
        self.assertNotIn("cons-ac-desiccant", names)


class TireSetListTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = process_connect(Path(self.tmp.name) / "signals.db")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "INSERT INTO signals (vehicle_id, ts, name, value) VALUES (?, ?, 'Odometer', ?)",
            (VID, "2026-12-02T00:00:00Z", json.dumps(10000.0)),
        )
        self.conn.commit()
        seed_consumables(self.conn)
        save_replacement(self.conn, VID, {
            "item_id": "cons-tire-rotation", "date": "2026-09-01", "odometer_km": 2000,
            "price_krw": 0, "action": "service",
        })

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_swap_keeps_history_and_reports_use(self) -> None:
        reps = self.conn.execute("SELECT COUNT(*) FROM replacements").fetchone()[0]
        led = self.conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        summer = T.create_set(self.conn, VID, {
            "kind": "summer", "brand": "한국타이어", "model": "아이온",
            "purchase_date": "2026-08-01",
            "mount": {"date": "2026-08-19", "odometer_km": 0},
        })
        winter = T.create_set(self.conn, VID, {
            "kind": "winter", "brand": "미쉐린", "model": "파일럿",
            "purchase_date": "2026-11-01",
        })
        bare = T.create_set(self.conn, VID, {"kind": "all_season", "brand": "금호"})
        T.mount_set(self.conn, VID, {"set_id": winter["id"], "date": "2026-11-20", "odometer_km": 8000})
        sets = {s["id"]: s for s in T.list_sets(self.conn, VID, current_odo=10000, today=TODAY)}
        self.assertEqual(sets[summer["id"]]["km_total"], 8000)
        self.assertFalse(sets[summer["id"]]["mounted"])
        self.assertTrue(sets[winter["id"]]["mounted"])
        self.assertEqual(sets[winter["id"]]["km_total"], 2000)
        self.assertEqual(sets[summer["id"]]["use_basis"], "purchase")
        self.assertEqual(sets[summer["id"]]["use_since"], "2026-08-01")
        self.assertEqual(sets[summer["id"]]["use_days"], (TODAY - date(2026, 8, 1)).days)
        self.assertEqual(sets[summer["id"]]["days_total"], (date(2026, 11, 20) - date(2026, 8, 19)).days)
        self.assertEqual(sets[bare["id"]]["use_basis"], "mount")
        self.assertEqual(sets[bare["id"]]["use_days"], 0)
        self.assertEqual(sets[bare["id"]]["km_total"], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM replacements").fetchone()[0], reps)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0], led)
        again = T.list_sets(self.conn, VID, current_odo=10000, today=TODAY)
        self.assertEqual(len(again), 3)

    def test_ui_lists_sets(self) -> None:
        block = _between(HTML, "function tireSetCard(", "function openTireMore(")
        self.assertIn("장착 주행", block)
        self.assertIn("사용 기간", block)
        self.assertIn("구매일 기준", block)
        self.assertIn("장착 기간 기준", block)
        self.assertIn("이 세트 장착", block)
        self.assertIn("장착 중", block)
        self.assertIn("id='tire-set-list'", HTML)
        self.assertIn("세트 추가", HTML)
        self.assertNotIn("—", block)


class UsageSpanTests(unittest.TestCase):
    def test_purchase_wins_over_mount_days(self) -> None:
        mounts = [{"mounted_date": "2026-08-19", "removed_date": "2026-11-20"}]
        span = T.usage_span("2026-08-01", mounts, 93, TODAY)
        self.assertEqual(span["use_basis"], "purchase")
        self.assertEqual(span["use_days"], (TODAY - date(2026, 8, 1)).days)

    def test_mount_when_no_purchase(self) -> None:
        mounts = [{"mounted_date": "2026-08-19", "removed_date": None}]
        span = T.usage_span(None, mounts, 40, TODAY)
        self.assertEqual(span, {"use_days": 40, "use_basis": "mount", "use_since": "2026-08-19"})


if __name__ == "__main__":
    unittest.main()
