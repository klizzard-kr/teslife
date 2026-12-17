"""v1.24.10: 충전 완료 시 끄기 turns Sentry off at Complete whoever turned it on."""

from __future__ import annotations

import unittest
from pathlib import Path

from web.notify import PREF_EXAMPLE, set_pref
from tests.test_v1247 import AWAY, HOME, VID, Base
from process import sentry_auto as sa

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
I18N = (ROOT / "web/static/i18n.js").read_text(encoding="utf-8")


class CompleteOffAnyoneTests(Base):
    def prefs(self, off_complete=True, home_only=None, main=None):
        set_pref(self.conn, VID, "sentry_charge_off_at_complete", off_complete)
        if home_only is not None:
            set_pref(self.conn, VID, "sentry_charge_home_only", home_only)
        if main is not None:
            set_pref(self.conn, VID, "sentry_home_charge", main)

    def already_on(self, where=HOME):
        self.plug_and_charge(where=where, sentry="Armed")
        self.run_at(2.5)

    def test_already_on_sentry_turned_off_at_complete(self):
        self.prefs()
        self.already_on()
        self.assertEqual(self.cmd.calls, [])
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [False])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF_COMPLETE)

    def test_setting_turned_on_mid_charge(self):
        self.already_on()
        self.add(30, "DetailedChargeState", "Charging")
        self.run_at(30.5)
        self.assertEqual(self.cmd.calls, [])
        self.prefs()  # owner turns 충전 완료 시 끄기 on during the charge
        self.run_at(31)
        self.assertEqual(self.cmd.calls, [])
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [False])

    def test_setting_turned_on_after_complete(self):
        self.already_on()
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [])
        self.prefs()
        self.run_at(61)
        self.assertEqual(self.cmd.calls, [False])

    def test_same_session_not_turned_off_twice(self):
        self.prefs()
        self.already_on()
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.add(61, "SentryMode", "Off")
        self.run_at(61.5)
        self.add(65, "SentryMode", "Armed")  # owner turns it back on
        self.run_at(65.5)
        self.run_at(70)
        self.assertEqual(self.cmd.calls, [False])
        self.add(90, "DetailedChargeState", "Disconnected")
        self.run_at(90.5)
        self.assertEqual(self.cmd.calls, [False])

    def test_next_session_can_turn_off_again(self):
        self.prefs()
        self.already_on()
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.add(61, "SentryMode", "Off")
        self.add(90, "DetailedChargeState", "Disconnected")
        self.run_at(90.5)
        self.add(100, "SentryMode", "Armed")
        self.add(100, "DetailedChargeState", "Charging")
        self.run_at(101)
        self.add(150, "DetailedChargeState", "Complete")
        self.run_at(150.5)
        self.assertEqual(self.cmd.calls, [False, False])

    def test_stopped_does_nothing(self):
        self.prefs()
        self.already_on()
        self.add(20, "DetailedChargeState", "Stopped")
        self.run_at(20.5)
        self.run_at(25)
        self.assertEqual(self.cmd.calls, [])

    def test_home_only_on_away_does_nothing(self):
        self.prefs(home_only=True)
        self.already_on(where=AWAY)
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [])

    def test_home_only_off_away_turns_off(self):
        self.prefs(home_only=False)
        self.already_on(where=AWAY)
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [False])

    def test_located_at_home_false_wins_over_saved_home(self):
        self.prefs(home_only=True)
        self.already_on(where=HOME)
        self.add(59, "LocatedAtHome", "false")
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [])

    def test_main_off_does_nothing(self):
        self.prefs(main=False)
        self.already_on()
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [])

    def test_option_off_keeps_user_sentry_at_complete_and_unplug(self):
        self.prefs(off_complete=False)
        self.already_on()
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.add(90, "DetailedChargeState", "Disconnected")
        self.run_at(90.5)
        self.assertEqual(self.cmd.calls, [])

    def test_option_off_teslife_sentry_off_at_unplug_only(self):
        self.prefs(off_complete=False)
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [True])
        self.add(90, "DetailedChargeState", "Disconnected")
        self.run_at(90.5)
        self.assertEqual(self.cmd.calls, [True, False])

    def test_failure_retries_once(self):
        self.prefs()
        self.already_on()
        self.cmd.replies = [(False, "http 408"), (True, "http 200")]
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.2)
        self.run_at(60.4)
        self.assertEqual(self.cmd.calls, [False])
        self.run_at(60.8)
        self.assertEqual(self.cmd.calls, [False, False])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF_COMPLETE)


class ScreenTests(unittest.TestCase):
    def auto_section(self):
        i = HTML.index('id="settings-auto"')
        return HTML[i:HTML.index("</section>", i)]

    def test_one_line_sentences(self):
        sec = self.auto_section()
        for text in ("충전을 시작하면 감시 모드를 켜요", "집에서 충전할 때만 켜요", "충전이 끝나면 꺼요"):
            self.assertIn('<span class="pref-text">' + text + "</span>", sec)
        self.assertNotIn("pref-example", sec)
        self.assertNotIn("pref-label", sec)
        for old in ("케이블을 빼면", "케이블을 빼기 전에도", ">충전 중 감시 모드<", ">집에서만 켜기<", ">충전 완료 시 끄기<"):
            self.assertNotIn(old, sec)

    def test_child_hierarchy_kept(self):
        sec = self.auto_section()
        self.assertIn('class="auto-row auto-child" id="auto-home-only-row"', sec)
        self.assertIn('class="auto-row auto-child" id="auto-off-complete-row"', sec)
        self.assertIn("#settings-auto .auto-child.is-off { opacity: 0.45; }", HTML)

    def test_english(self):
        for pair in ('"충전을 시작하면 감시 모드를 켜요": "Turn Sentry Mode on when charging starts"',
                     '"집에서 충전할 때만 켜요": "Only when charging at home"',
                     '"충전이 끝나면 꺼요": "Turn off when charging finishes"'):
            self.assertIn(pair, I18N)

    def test_trip_pref_examples(self):
        self.assertEqual(PREF_EXAMPLE["trip_start"], ("주행을 시작하면 알려요", "Trip starting"))
        self.assertEqual(PREF_EXAMPLE["trip_end"], ("주행을 마치면 알려요", "Trip finishing"))

    def test_height_still_fixed(self):
        self.assertIn("#settings-overlay .sheet { height: 72vh; max-height: 72vh;", HTML)

    def test_version(self):
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)
        self.assertIn('{ version: "1.24.10"', HTML)


if __name__ == "__main__":
    unittest.main()
