"""v1.24.2: the 알림 list popup pins '모두 삭제' / '모두 읽음' to the bottom as a fixed footer."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs/DESIGN.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

INBOX = HTML[HTML.index('<div id="inbox-overlay"'):HTML.index('<div id="notice-overlay"')]


class InboxFooterTests(unittest.TestCase):
    def test_buttons_moved_out_of_the_scrolling_body(self) -> None:
        body_end = INBOX.index("</div>\n      <div class=\"inbox-actions\">")
        self.assertLess(INBOX.index('id="inbox-list"'), body_end)
        self.assertLess(body_end, INBOX.index('id="inbox-delete-tab"'))
        self.assertLess(INBOX.index('id="inbox-delete-tab"'), INBOX.index('id="inbox-read-tab"'))
        # the footer is a sibling after the body, still inside the sheet
        self.assertEqual(INBOX.count('class="inbox-actions"'), 1)

    def test_footer_css(self) -> None:
        css = HTML[HTML.index("#inbox-overlay .inbox-actions {"):]
        css = css[:css.index("}")]
        self.assertIn("flex: 0 0 auto", css)
        self.assertIn("env(safe-area-inset-bottom, 0px)", css)
        self.assertIn("border-top: 1px solid var(--line)", css)
        self.assertIn("#inbox-overlay .sheet-body { flex: 1 1 auto; min-height: 0; overflow: auto; }", HTML)
        self.assertIn("#inbox-overlay .sheet { height: 72vh; max-height: 72vh; display: flex; flex-direction: column; }", HTML)
        self.assertIn('viewport-fit=cover', HTML)

    def test_button_behavior_kept(self) -> None:
        # v1.24.3: the same button still opens the confirm, after writing the all-tab count
        self.assertIn('document.getElementById("inbox-delete-tab").addEventListener("click", () => {', HTML)
        self.assertIn('document.getElementById("notice-confirm").classList.add("show");', HTML)
        self.assertIn("모든 탭의 알림 ", HTML)
        # v1.24.3: both buttons act on every tab (see tests/test_v1243.py)
        self.assertIn('writeJson("POST", "/api/notifications/read", { all: true })', HTML)
        self.assertIn('writeJson("POST", "/api/notifications/delete", { all: true })', HTML)

    def test_empty_state_kept(self) -> None:
        self.assertIn("list.innerHTML = \"<p class='muted'>알림이 없어요</p>\";", HTML)
        # buttons are not hidden or disabled anywhere
        self.assertNotRegex(HTML, r'inbox-(delete|read)-tab"\)\.disabled')
        self.assertNotIn('id="inbox-delete-tab" class="inbox-delete-all" hidden', HTML)


class VersionTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)
        self.assertIn('{ version: "1.24.2", features: [], fixes: [', HTML)
        self.assertIn('{ version: "1.24.1"', HTML)
        self.assertIn("현재 버전은 v1.24.10입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.10`", DESIGN)
        self.assertTrue("\n## v1.24.2\n" in CHANGELOG)
        self.assertIn("팝업 맨 아래에 고정했어요", CHANGELOG.split("\n## v1.24.2\n", 1)[1].split("\n## ")[0])
        self.assertIn("**알림 목록 팝업**(`#inbox-overlay`)", DESIGN)


if __name__ == "__main__":
    unittest.main()
