"""v1.24.3: '모두 읽음' and '모두 삭제' in the 알림 popup act on every tab (주행·충전·보안·차량)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import web
from process import connect
from web.notify import delete_notices, ensure_schema, list_notifications, mark_read

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "static" / "i18n.js").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs" / "DESIGN.md").read_text(encoding="utf-8")
VID = "car-1243"

# one notice per tab, plus a merged child and two dismiss-remembered ids
ROWS = [
    (VID, "d1", "2026-12-01T01:00:00Z", "trip_end", "주행 하나", None, None),
    (VID, "c1", "2026-12-01T02:00:00Z", "charge_done", "충전 하나", None, None),
    (VID, "c2", "2026-12-01T02:05:00Z", "parking", "충전 묶인 것", "merged", "c1"),
    (VID, "charge_full:x1", "2026-12-01T03:00:00Z", "charge_full", "충전 가득", None, None),
    (VID, "s1", "2026-12-01T04:00:00Z", "sentry", "보안 하나", None, None),
    (VID, "maint:m1", "2026-12-01T05:00:00Z", "maintenance", "차량 하나", None, None),
    ("other-car", "o1", "2026-12-01T06:00:00Z", "sentry", "다른 차", None, None),
]


def _db_at(path: Path) -> sqlite3.Connection:
    conn = connect(str(path))
    ensure_schema(conn)
    conn.executemany(
        "INSERT INTO notifications (vehicle_id, id, ts, kind, title, body, delivery, merged_into) "
        "VALUES (?, ?, ?, ?, ?, '본문', ?, ?)",
        ROWS,
    )
    conn.commit()
    return conn


def _db(folder: str) -> sqlite3.Connection:
    return _db_at(Path(folder) / "t.db")


def _ids(conn: sqlite3.Connection, vid: str = VID) -> set[str]:
    return {r[0] for r in conn.execute("SELECT id FROM notifications WHERE vehicle_id = ?", (vid,))}


class ClientTests(unittest.TestCase):
    def test_read_all_sends_all(self) -> None:
        read = HTML[HTML.index('getElementById("inbox-read-tab")'):HTML.index('getElementById("inbox-delete-tab")')]
        self.assertIn('writeJson("POST", "/api/notifications/read", { all: true })', read)
        self.assertNotIn("tab: inboxTab", read)

    def test_delete_all_sends_all(self) -> None:
        yes = HTML[HTML.index('getElementById("notice-confirm-yes")'):]
        yes = yes[:yes.index("});") + 3]
        self.assertIn('writeJson("POST", "/api/notifications/delete", { all: true })', yes)
        self.assertNotIn("tab: inboxTab", HTML)

    def test_confirm_shows_scope_and_count(self) -> None:
        self.assertIn('id="notice-confirm-copy">모든 탭의 알림 0개를 지울까요?</p>', HTML)
        self.assertIn('"모든 탭의 알림 " + inboxAllCount() + "개를 지울까요?"', HTML)
        self.assertIn('if (inboxView && typeof inboxView.total === "number") return inboxView.total;', HTML)
        self.assertNotIn("이 탭의 알림을 모두 지울까요?", HTML)
        confirm = HTML[HTML.index('id="notice-confirm"'):HTML.index('id="notice-confirm"') + 900]
        self.assertIn('id="notice-confirm-no"', confirm)
        self.assertIn(">취소<", confirm)
        self.assertIn('id="notice-confirm-yes"', confirm)
        self.assertIn(">삭제<", confirm)

    def test_english_pattern(self) -> None:
        self.assertIn("out = out.replace(/^모든 탭의 알림 (\\d+)개를 지울까요\\?$/, \"Delete $1 notices from all tabs?\");", I18N)
        self.assertIn('/static/i18n.js?v=14', HTML)

    def test_footer_still_fixed(self) -> None:
        body_end = HTML.index("</div>", HTML.index('id="inbox-list"'))
        actions = HTML.index('class="inbox-actions"')
        self.assertGreater(actions, body_end)
        self.assertIn("#inbox-overlay .inbox-actions {", HTML)
        self.assertIn('id="inbox-delete-tab"', HTML[actions:actions + 600])
        self.assertIn('id="inbox-read-tab"', HTML[actions:actions + 600])


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.conn = _db(self.folder.name)
        self.addCleanup(self.conn.close)

    def test_read_all_marks_every_tab(self) -> None:
        self.assertEqual(list_notifications(self.conn, VID)["unread"], 5)
        out = mark_read(self.conn, VID, None, True)
        self.assertEqual(out["unread"], 0)
        left = self.conn.execute(
            "SELECT COUNT(*) FROM notifications WHERE vehicle_id = ? AND read_ts IS NULL", (VID,)
        ).fetchone()[0]
        self.assertEqual(left, 0)
        other = self.conn.execute(
            "SELECT read_ts FROM notifications WHERE vehicle_id = 'other-car'"
        ).fetchone()[0]
        self.assertIsNone(other)

    def test_total_counts_every_tab_beyond_the_list_limit(self) -> None:
        self.conn.executemany(
            "INSERT INTO notifications (vehicle_id, id, ts, kind, title, body) VALUES (?, ?, ?, 'trip_end', '주행', '본문')",
            [(VID, f"m{i:03d}", f"2026-12-02T{i // 60:02d}:{i % 60:02d}:00Z") for i in range(60)],
        )
        self.conn.commit()
        out = list_notifications(self.conn, VID)
        self.assertEqual(len(out["notifications"]), 50)
        self.assertEqual(out["total"], 65)  # 60 + 5 visible rows (c2 is merged)
        self.assertEqual(list_notifications(self.conn, VID, limit=100)["total"], 65)

    def test_delete_all_removes_every_tab_and_merged_children(self) -> None:
        out = delete_notices(self.conn, VID, None, None, all_rows=True)
        self.assertEqual(out["notifications"], [])
        self.assertEqual(out["unread"], 0)
        self.assertEqual(_ids(self.conn), set())
        self.assertEqual(_ids(self.conn, "other-car"), {"o1"})
        dismissed = {r[0] for r in self.conn.execute(
            "SELECT id FROM notice_dismissed WHERE vehicle_id = ?", (VID,))}
        self.assertEqual(dismissed, {"charge_full:x1", "maint:m1"})

    def test_delete_without_id_tab_or_all_still_rejected(self) -> None:
        with self.assertRaises(ValueError):
            delete_notices(self.conn, VID, None, None)
        self.assertEqual(len(_ids(self.conn)), 6)

    def test_tab_delete_still_only_that_tab(self) -> None:
        delete_notices(self.conn, VID, None, "security")
        self.assertNotIn("s1", _ids(self.conn))
        self.assertIn("d1", _ids(self.conn))
        self.assertIn("c1", _ids(self.conn))


class HttpTests(unittest.TestCase):
    def test_delete_endpoint_accepts_all(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = Path(folder.name) / "signals.db"
        conn = _db_at(db)
        conn.execute("INSERT INTO signals (vehicle_id, ts, name, value) VALUES (?, '2026-12-01T00:00:00Z', 'Gear', 'P')", (VID,))
        conn.commit()
        conn.close()
        server = web.make_server(str(db), host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"

        def post(path: str, body: dict) -> dict:
            req = urllib.request.Request(
                base + path, data=json.dumps(body).encode(), method="POST",
                headers={"Content-Type": "application/json", "Origin": base},
            )
            with urllib.request.urlopen(req, timeout=10) as res:
                return json.loads(res.read().decode())

        out = post("/api/notifications/read", {"all": True})
        self.assertEqual(out["unread"], 0)
        self.assertTrue(out["notifications"])
        self.assertTrue(all(n["read"] for n in out["notifications"]))
        out = post("/api/notifications/delete", {"all": True})
        self.assertEqual(out["notifications"], [])
        req = urllib.request.Request(
            base + "/api/notifications/delete", data=b"{}", method="POST",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)


class VersionTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.3"', HTML)
        self.assertIn("현재 버전은 v1.24.3입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.3`", DESIGN)
        self.assertTrue(CHANGELOG.split("\n## ")[1].startswith("v1.24.3"))
        self.assertIn("\n## v1.24.2\n", CHANGELOG)
        self.assertIn('version: "1.24.3"', HTML)


if __name__ == "__main__":
    unittest.main()
