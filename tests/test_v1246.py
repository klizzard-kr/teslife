"""v1.24.6: the home 차량 상태 card shows only "충전 중" while charging (no detail line under it)."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs/DESIGN.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


class HomeChargingLineTests(unittest.TestCase):
    def test_detail_line_is_not_filled_while_charging(self) -> None:
        self.assertNotIn('const chargeDetail = live.charge_in_progress ? fmtChargeDetail(live) : "";', HTML)
        self.assertIn('chargeSub.textContent = "";\n      chargeSub.classList.add("hidden");', HTML)

    def test_charge_state_text_unchanged(self) -> None:
        self.assertIn('const chargeState = live.charge_in_progress ? "Charging" : live.charge_status;', HTML)
        self.assertIn('document.getElementById("v-charge").textContent = chargeText;', HTML)
        self.assertIn('Charging: "충전 중"', HTML)

    def test_sub_element_stays_hidden_in_markup(self) -> None:
        self.assertIn('<div class="sub hidden" id="v-charge-sub"></div>', HTML)


class VersionTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.7"', HTML)
        self.assertNotIn('const APP_VERSION = "v1.24.5"', HTML)
        self.assertIn('{ version: "1.24.6", features: [], fixes: [', HTML)
        self.assertIn('{ version: "1.24.5", features: [], fixes: [', HTML)
        self.assertIn("현재 버전은 v1.24.7입니다.", README)
        self.assertIn("화면의 제품 버전은 \x60v1.24.7\x60", DESIGN)
        self.assertTrue(CHANGELOG.split("\n## ")[2].startswith("v1.24.6"))
        self.assertIn("\n## v1.24.5\n", CHANGELOG)


if __name__ == "__main__":
    unittest.main()
