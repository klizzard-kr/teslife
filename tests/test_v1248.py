"""v1.24.8: settings tabs and the automation switches (충전 중 감시 모드 / 집에서만 켜기)."""

from __future__ import annotations

import unittest
from pathlib import Path

from web.notify import automation_prefs, list_prefs, set_pref
from tests.test_v1247 import AWAY, HOME, VID, Base, FakeCommander
from process import sentry_auto as sa

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
I18N = (ROOT / "web/static/i18n.js").read_text(encoding="utf-8")


class LogicTests(Base):
    def charge(self, where, sentry="Off"):
        self.plug_and_charge(where=where, sentry=sentry)
        self.run_at(2.5)

    def test_defaults_both_on(self):
        self.assertEqual(automation_prefs(self.conn, VID),
                         {"sentry_home_charge": True, "sentry_charge_home_only": True, "sentry_charge_off_at_complete": False})

    def test_default_home_turns_on(self):
        self.charge(HOME)
        self.assertEqual(self.cmd.calls, [True])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_ON)

    def test_default_away_does_nothing(self):
        self.charge(AWAY)
        self.assertEqual(self.cmd.calls, [])

    def test_home_only_off_turns_on_away_with_away_message(self):
        set_pref(self.conn, VID, "sentry_charge_home_only", False)
        self.charge(AWAY)
        self.assertEqual(self.cmd.calls, [True])
        self.assertTrue(self.state()["flag"])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_ON_AWAY)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(30.5)
        self.assertEqual(self.cmd.calls, [True, False])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF)

    def test_home_only_off_at_home_keeps_home_message(self):
        set_pref(self.conn, VID, "sentry_charge_home_only", False)
        self.charge(HOME)
        self.assertEqual(self.cmd.calls, [True])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_ON)

    def test_home_only_off_away_already_on_untouched(self):
        set_pref(self.conn, VID, "sentry_charge_home_only", False)
        self.charge(AWAY, sentry="Armed")
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(30.5)
        self.assertEqual(self.cmd.calls, [])

    def test_main_off_does_nothing_anywhere(self):
        set_pref(self.conn, VID, "sentry_home_charge", False)
        set_pref(self.conn, VID, "sentry_charge_home_only", False)
        self.charge(HOME)
        self.assertEqual(self.cmd.calls, [])

    def test_main_off_away_does_nothing(self):
        set_pref(self.conn, VID, "sentry_home_charge", False)
        self.charge(AWAY)
        self.assertEqual(self.cmd.calls, [])

    def test_main_off_still_undoes_what_teslife_turned_on(self):
        self.charge(HOME)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        set_pref(self.conn, VID, "sentry_home_charge", False)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(30.5)
        self.assertEqual(self.cmd.calls, [True, False])

    def test_located_at_home_false_away_when_home_only_off(self):
        set_pref(self.conn, VID, "sentry_charge_home_only", False)
        self.plug_and_charge(where=HOME)
        self.add(2, "LocatedAtHome", False)
        self.run_at(2.5)
        self.assertEqual(self.cmd.calls, [True])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_ON_AWAY)


class ApiTests(Base):
    def test_put_reads_back(self):
        out = set_pref(self.conn, VID, "sentry_charge_home_only", False)
        self.assertEqual(out["automation"], {"sentry_home_charge": True, "sentry_charge_home_only": False, "sentry_charge_off_at_complete": False})
        out = set_pref(self.conn, VID, "sentry_home_charge", False)
        self.assertEqual(out["automation"], {"sentry_home_charge": False, "sentry_charge_home_only": False, "sentry_charge_off_at_complete": False})
        self.assertEqual(list_prefs(self.conn, VID)["automation"]["sentry_home_charge"], False)

    def test_automation_not_in_notification_list(self):
        ids = [k["id"] for k in list_prefs(self.conn, VID)["kinds"]]
        self.assertNotIn("sentry_home_charge", ids)
        self.assertNotIn("sentry_charge_home_only", ids)

    def test_automation_notice_still_stored(self):
        from datetime import datetime, timezone
        from web.notify import remember_alert
        ok = remember_alert(self.conn, VID, "sentry_auto", "on:test", sa.MSG_ON, datetime(2026, 12, 18, tzinfo=timezone.utc))
        self.assertTrue(ok)


class OffAtCompleteTests(Base):
    def turn_on_at_home(self):
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        self.assertEqual(self.cmd.calls, [True])

    def test_default_off_complete_keeps_sentry_until_unplug(self):
        self.turn_on_at_home()
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [True])
        self.add(90, "DetailedChargeState", "Disconnected")
        self.run_at(90.5)
        self.assertEqual(self.cmd.calls, [True, False])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF)

    def test_on_complete_turns_off_once(self):
        set_pref(self.conn, VID, "sentry_charge_off_at_complete", True)
        self.turn_on_at_home()
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [True, False])
        self.assertFalse(self.state()["flag"])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF_COMPLETE)
        self.add(61, "SentryMode", "Off")
        self.run_at(61.5)
        self.add(90, "DetailedChargeState", "Disconnected")
        self.run_at(90.5)
        self.run_at(91)
        self.assertEqual(self.cmd.calls, [True, False])

    def test_stopped_does_not_turn_off(self):
        set_pref(self.conn, VID, "sentry_charge_off_at_complete", True)
        self.turn_on_at_home()
        self.add(20, "DetailedChargeState", "Stopped")
        self.run_at(20.5)
        self.run_at(25)
        self.assertEqual(self.cmd.calls, [True])
        self.assertTrue(self.state()["flag"])

    def test_unplug_before_complete_turns_off_as_before(self):
        set_pref(self.conn, VID, "sentry_charge_off_at_complete", True)
        self.turn_on_at_home()
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(30.5)
        self.assertEqual(self.cmd.calls, [True, False])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF)

    def test_user_sentry_turned_off_at_complete_since_v12410(self):
        set_pref(self.conn, VID, "sentry_charge_off_at_complete", True)
        self.plug_and_charge(sentry="Armed")
        self.run_at(2.5)
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [False])  # v1.24.10: whoever turned it on

    def test_manual_override_turned_off_at_complete_since_v12410(self):
        set_pref(self.conn, VID, "sentry_charge_off_at_complete", True)
        self.turn_on_at_home()
        self.add(10, "SentryMode", "Off")
        self.run_at(10.5)
        self.add(20, "SentryMode", "Armed")
        self.run_at(20.5)
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.5)
        self.assertEqual(self.cmd.calls, [True, False])  # v1.24.10

    def test_complete_off_failure_retries_once(self):
        set_pref(self.conn, VID, "sentry_charge_off_at_complete", True)
        self.turn_on_at_home()
        self.cmd.replies = [(False, "http 408"), (True, "http 200")]
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(60.2)
        self.run_at(60.8)
        self.assertEqual(self.cmd.calls, [True, False, False])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF_COMPLETE)

    def test_api_default_off_and_write(self):
        self.assertFalse(automation_prefs(self.conn, VID)["sentry_charge_off_at_complete"])
        out = set_pref(self.conn, VID, "sentry_charge_off_at_complete", True)
        self.assertTrue(out["automation"]["sentry_charge_off_at_complete"])
        ids = [k["id"] for k in list_prefs(self.conn, VID)["kinds"]]
        self.assertNotIn("sentry_charge_off_at_complete", ids)


class ScreenChildTests(unittest.TestCase):
    def test_second_child_present(self):
        self.assertIn('data-auto="sentry_charge_off_at_complete"', HTML)
        self.assertLess(HTML.index('id="auto-home-only"'), HTML.index('id="auto-off-complete"'))
        self.assertIn("충전이 끝나면 꺼요", HTML)


class ScreenTests(unittest.TestCase):
    def test_three_tabs_in_order(self):
        i = HTML.index('id="settings-tabs"')
        chunk = HTML[i:i + 900]
        self.assertLess(chunk.index(">자동화<"), chunk.index(">알림<"))
        self.assertLess(chunk.index(">알림<"), chunk.index(">환경<"))

    def test_automation_switches(self):
        self.assertIn('data-auto="sentry_home_charge"', HTML)
        self.assertIn('data-auto="sentry_charge_home_only"', HTML)
        self.assertIn('id="settings-screen" data-pane="env"', HTML)
        self.assertIn('id="settings-notify" data-pane="notify"', HTML)

    def test_english(self):
        for ko in ('"자동화": "Automation"', '"환경": "Preferences"', '"충전 중 감시 모드"', '"집에서만 켜기"'):
            self.assertIn(ko, I18N)

    def test_version(self):
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)


if __name__ == "__main__":
    unittest.main()
