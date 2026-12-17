"""v1.24.5: a few notifications keep their own height and stack from the top of the 알림 list."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs/DESIGN.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


class InboxRowHeightTests(unittest.TestCase):
    def test_rows_start_at_the_top(self) -> None:
        self.assertIn("#inbox-overlay #inbox-list:not(.inbox-empty) { align-content: start; }", HTML)

    def test_list_still_fills_the_body_for_the_empty_state(self) -> None:
        self.assertIn("#inbox-overlay #inbox-list { flex: 1 0 auto; }", HTML)
        self.assertIn("#inbox-overlay #inbox-list.inbox-empty { display: flex; align-items: center; justify-content: center; }", HTML)

    def test_footer_and_tabs_unchanged(self) -> None:
        self.assertIn("#inbox-overlay .inbox-tabs {\n      flex: 0 0 auto;", HTML)
        self.assertIn("#inbox-overlay .inbox-actions {\n      flex: 0 0 auto;", HTML)


class VersionTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.6"', HTML)
        self.assertNotIn('const APP_VERSION = "v1.24.5"', HTML)
        self.assertIn('{ version: "1.24.5", features: [], fixes: [', HTML)
        self.assertIn('{ version: "1.24.4", features: [], fixes: [', HTML)
        self.assertIn("현재 버전은 v1.24.6입니다.", README)
        self.assertIn("화면의 제품 버전은 \x60v1.24.6\x60", DESIGN)
        self.assertTrue(CHANGELOG.split("\n## ")[1].startswith("v1.24.6"))
        self.assertIn("\n## v1.24.4\n", CHANGELOG)


if __name__ == "__main__":
    unittest.main()
