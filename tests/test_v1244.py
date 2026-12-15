"""v1.24.4: the 알림 popup pins its header and tabs; only the list scrolls. Empty tabs centre their text.
The first notification has no top line, so one line sits under the tabs."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs/DESIGN.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

INBOX = HTML[HTML.index('<div id="inbox-overlay"'):HTML.index('<div id="notice-overlay"')]


def _css(selector: str) -> str:
    css = HTML[HTML.index(selector):]
    return css[:css.index("}")]


class InboxPinnedTabsTests(unittest.TestCase):
    def test_tabs_sit_between_header_and_scrolling_body(self) -> None:
        head = INBOX.index('class="sheet-head"')
        tabs = INBOX.index('id="inbox-tabs"')
        body = INBOX.index('class="sheet-body"')
        lst = INBOX.index('id="inbox-list"')
        actions = INBOX.index('class="inbox-actions"')
        self.assertLess(head, tabs)
        self.assertLess(tabs, body)
        self.assertLess(body, lst)
        self.assertLess(lst, actions)
        self.assertEqual(INBOX.count('id="inbox-tabs"'), 1)

    def test_tabs_do_not_shrink_and_keep_their_line(self) -> None:
        css = _css("#inbox-overlay .inbox-tabs {")
        self.assertIn("flex: 0 0 auto", css)
        self.assertIn("background: var(--surface)", css)
        self.assertIn("border-bottom: 1px solid var(--line)", _css(".inbox-tabs {"))
        self.assertIn('class="sheet-handle"', INBOX)
        self.assertIn('id="inbox-x"', INBOX)

    def test_only_the_body_scrolls(self) -> None:
        self.assertIn("#inbox-overlay .sheet-body { flex: 1 1 auto; min-height: 0; overflow: auto; }", HTML)
        self.assertIn("#inbox-overlay .sheet { height: 72vh; max-height: 72vh; display: flex; flex-direction: column; }", HTML)
        self.assertIn("padding-top: 0", _css("#inbox-overlay .sheet-body { display: flex;"))

    def test_footer_stays_pinned(self) -> None:
        css = _css("#inbox-overlay .inbox-actions {")
        self.assertIn("flex: 0 0 auto", css)
        self.assertIn("env(safe-area-inset-bottom, 0px)", css)
        self.assertIn('viewport-fit=cover', HTML)
        body_end = INBOX.index("</div>\n      <div class=\"inbox-actions\">")
        self.assertLess(INBOX.index('id="inbox-list"'), body_end)

    def test_switching_tabs_scrolls_to_top(self) -> None:
        handler = HTML[HTML.index('tabs.querySelectorAll("[data-inbox-tab]")'):]
        handler = handler[:handler.index("});")]
        self.assertIn("inboxTab = btn.getAttribute(\"data-inbox-tab\");", handler)
        self.assertIn('document.querySelector("#inbox-overlay .sheet-body")', handler)
        self.assertIn("body.scrollTop = 0;", handler)
        self.assertLess(handler.index("renderInbox(data);"), handler.index("body.scrollTop = 0;"))


class InboxEmptyStateTests(unittest.TestCase):
    def test_empty_list_gets_the_centering_class(self) -> None:
        block = HTML[HTML.index("if (!shown.length) {", HTML.index("const tab = INBOX_TABS.find(t => t.id === inboxTab)")):]
        block = block[:block.index("return;")]
        self.assertIn('list.classList.add("inbox-empty");', block)
        self.assertIn("알림이 없어요", block)
        self.assertIn('list.classList.remove("inbox-empty");', HTML)

    def test_empty_text_is_centred_both_ways(self) -> None:
        self.assertIn("#inbox-overlay #inbox-list { flex: 1 0 auto; }", HTML)
        css = _css("#inbox-overlay #inbox-list.inbox-empty {")
        self.assertIn("display: flex", css)
        self.assertIn("align-items: center", css)
        self.assertIn("justify-content: center", css)
        self.assertIn("text-align: center", _css("#inbox-overlay #inbox-list.inbox-empty > p {"))

    def test_english_empty_text(self) -> None:
        i18n = (ROOT / "web/static/i18n.js").read_text(encoding="utf-8")
        self.assertIn('"알림이 없어요": "No notifications"', i18n)


class InboxFirstDividerTests(unittest.TestCase):
    def test_first_notification_has_no_top_line(self) -> None:
        css = _css("#inbox-overlay #inbox-list > .notice:first-child {")
        self.assertIn("border-top: 0", css)

    def test_other_notifications_keep_their_lines(self) -> None:
        css = _css("\n    .notice {")
        self.assertIn("border-top: 1px solid var(--line)", css)
        self.assertEqual(HTML.count("#inbox-overlay #inbox-list > .notice:first-child {"), 1)


class VersionTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.4"', HTML)
        self.assertIn('{ version: "1.24.4", features: [], fixes: [', HTML)
        self.assertIn('{ version: "1.24.3", features: [], fixes: [', HTML)
        self.assertIn("현재 버전은 v1.24.4입니다.", README)
        self.assertIn("화면의 제품 버전은 \x60v1.24.4\x60", DESIGN)
        self.assertTrue(CHANGELOG.split("\n## ")[1].startswith("v1.24.4"))
        self.assertIn("\n## v1.24.3\n", CHANGELOG)


if __name__ == "__main__":
    unittest.main()
