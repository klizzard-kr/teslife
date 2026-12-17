"""v1.24.10: the settings sheet keeps a fixed 72vh height like the inbox sheet."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")


def rule(selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", HTML)
    return m.group(1) if m else ""


class SettingsHeightTests(unittest.TestCase):
    def test_sheet_fixed_height(self):
        body = rule("#settings-overlay .sheet")
        for decl in ("height: 72vh", "max-height: 72vh", "display: flex", "flex-direction: column"):
            self.assertIn(decl, body)

    def test_body_scrolls_and_starts_at_top(self):
        body = rule("#settings-overlay .sheet-body")
        for decl in ("flex: 1 1 auto", "min-height: 0", "overflow: auto", "align-content: start"):
            self.assertIn(decl, body)

    def test_same_as_inbox(self):
        inbox = rule("#inbox-overlay .sheet")
        self.assertIn("height: 72vh", inbox)
        self.assertIn("max-height: 72vh", inbox)

    def test_tabs_kept(self):
        for tab in ('data-settings-tab="auto"', 'data-settings-tab="notify"', 'data-settings-tab="env"'):
            self.assertIn(tab, HTML)

    def test_version(self):
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)
        self.assertIn('{ version: "1.24.9"', HTML)


if __name__ == "__main__":
    unittest.main()
