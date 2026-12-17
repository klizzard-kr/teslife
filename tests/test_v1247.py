"""v1.24.7: 집 충전 중 감시 모드 (turn Sentry on while charging at home, off at unplug)."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import process
from process import Events
from process import sentry_auto as sa
from process.tesla_cmd import Commander, TokenStore

VID = "TESTVIN0000000001"
HOME = (37.5, 127.0)
AWAY = (37.6, 127.1)
T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


class FakeCommander:
    def __init__(self, replies=None):
        self.calls: list[bool] = []
        self.replies = list(replies or [])

    def set_sentry(self, vin, on):
        self.calls.append(on)
        return self.replies.pop(0) if self.replies else (True, "http 200")


def loc(p):
    return {"latitude": p[0], "longitude": p[1]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = process.connect(str(Path(self.tmp.name) / "t.db"))
        self.conn.execute(
            "INSERT INTO places (vehicle_id, name, lat, lon, radius_m, created_at) VALUES (?, '집', ?, ?, 150, '')",
            (VID, HOME[0], HOME[1]),
        )
        self.conn.commit()
        self.rows: list = []
        self.sent: list = []
        self.cmd = FakeCommander()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add(self, minutes, name, value):
        self.rows.append((T0 + timedelta(minutes=minutes), name, value))
        self.rows.sort(key=lambda r: r[0])

    def run_at(self, minutes):
        ev = Events(list(self.rows))
        sa.check_sentry_home_charge(
            self.conn, VID, ev, T0 + timedelta(minutes=minutes),
            lambda p: (self.sent.append(p) or True, "http 200"), commander=self.cmd,
        )

    def state(self):
        return sa._load(self.conn, VID)

    def plug_and_charge(self, where=HOME, sentry="Off"):
        self.add(0, "Location", loc(where))
        self.add(0, "SentryMode", sentry)
        self.add(0, "DetailedChargeState", "Disconnected")
        self.add(1, "DetailedChargeState", "Starting")
        self.add(2, "DetailedChargeState", "Charging")


class OnOffTests(Base):
    def test_home_charge_turns_on_then_off_at_unplug(self):
        self.plug_and_charge()
        self.run_at(2.5)
        self.assertEqual(self.cmd.calls, [True])
        self.assertTrue(self.state()["flag"])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_ON)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        self.add(60, "DetailedChargeState", "Complete")
        self.run_at(61)
        self.assertEqual(self.cmd.calls, [True])  # finished but still plugged: leave it on
        self.add(90, "DetailedChargeState", "Disconnected")
        self.run_at(90.5)
        self.assertEqual(self.cmd.calls, [True, False])
        self.assertFalse(self.state()["flag"])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF)

    def test_away_from_home_does_nothing(self):
        self.plug_and_charge(where=AWAY)
        self.run_at(2.5)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(31)
        self.assertEqual(self.cmd.calls, [])
        self.assertEqual(self.sent, [])
        self.assertFalse(self.state().get("flag"))

    def test_sentry_already_on_is_never_touched(self):
        self.plug_and_charge(sentry="Armed")
        self.run_at(2.5)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(31)
        self.assertEqual(self.cmd.calls, [])

    def test_manual_off_is_respected(self):
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        self.add(10, "SentryMode", "Off")  # owner turned it off
        self.run_at(10.5)
        self.assertFalse(self.state()["flag"])
        self.run_at(11)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(31)
        self.assertEqual(self.cmd.calls, [True])  # not turned on again, not turned off

    def test_manual_on_after_override_is_not_turned_off(self):
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        self.add(10, "SentryMode", "Off")
        self.run_at(10.5)
        self.add(20, "SentryMode", "Armed")  # owner turned it back on
        self.run_at(20.5)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(31)
        self.assertEqual(self.cmd.calls, [True])

    def test_flapping_charge_state_sends_one_on_and_one_off(self):
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        for m in (5, 7, 9):
            self.add(m, "DetailedChargeState", "Stopped")
            self.run_at(m + 0.5)
            self.add(m + 1, "DetailedChargeState", "Charging")
            self.run_at(m + 1.5)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(30.5)
        self.run_at(31)
        self.assertEqual(self.cmd.calls, [True, False])
        self.assertEqual([p["message"] for p in self.sent], [sa.MSG_ON, sa.MSG_OFF])

    def test_new_plug_session_can_turn_on_again(self):
        self.test_home_charge_turns_on_then_off_at_unplug()
        self.add(91, "SentryMode", "Off")
        self.add(120, "DetailedChargeState", "Starting")
        self.add(121, "DetailedChargeState", "Charging")
        self.run_at(121.5)
        self.assertEqual(self.cmd.calls, [True, False, True])

    def test_retry_once_then_failure_notice(self):
        self.cmd = FakeCommander([(False, "http 408"), (False, "http 408")])
        self.plug_and_charge()
        self.run_at(2.5)
        self.run_at(2.6)  # too soon for the retry
        self.assertEqual(self.cmd.calls, [True])
        self.run_at(3.1)
        self.assertEqual(self.cmd.calls, [True, True])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_ON_FAIL)
        self.run_at(4)
        self.run_at(10)
        self.assertEqual(self.cmd.calls, [True, True])
        self.assertFalse(self.state().get("flag"))

    def test_retry_succeeds(self):
        self.cmd = FakeCommander([(False, "error URLError"), (True, "http 200")])
        self.plug_and_charge()
        self.run_at(2.5)
        self.run_at(3.1)
        self.assertEqual(self.cmd.calls, [True, True])
        self.assertTrue(self.state()["flag"])
        self.assertEqual([p["message"] for p in self.sent], [sa.MSG_ON])

    def test_off_failure_gives_up_after_one_retry(self):
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        self.cmd.replies = [(False, "http 408"), (False, "http 408")]
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(30.2)
        self.run_at(30.8)
        self.run_at(32)
        self.assertEqual(self.cmd.calls, [True, False, False])
        self.assertEqual(self.sent[-1]["message"], sa.MSG_OFF_FAIL)
        self.assertFalse(self.state()["flag"])

    def test_flag_survives_restart(self):
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        self.run_at(3.5)
        path = self.conn.execute("PRAGMA database_list").fetchone()[2]
        self.conn.close()
        self.conn = process.connect(path)
        self.add(30, "DetailedChargeState", "Disconnected")
        self.run_at(30.5)
        self.assertEqual(self.cmd.calls, [True, False])

    def test_switch_off_disables_on_but_still_undoes(self):
        from web.notify import set_pref

        set_pref(self.conn, VID, "sentry_home_charge", False)
        self.plug_and_charge()
        self.run_at(2.5)
        self.assertEqual(self.cmd.calls, [])

    def test_stale_charge_is_ignored(self):
        self.plug_and_charge()
        self.run_at(60)  # charging began 58 min ago (e.g. server was down)
        self.assertEqual(self.cmd.calls, [])

    def test_located_at_home_flag_wins_when_fresh(self):
        self.plug_and_charge(where=AWAY)
        self.add(2, "LocatedAtHome", True)
        self.run_at(2.5)
        self.assertEqual(self.cmd.calls, [True])

    def test_located_at_home_false_wins_over_saved_home(self):
        self.plug_and_charge(where=HOME)
        self.add(2, "LocatedAtHome", "false")
        self.run_at(2.5)
        self.assertEqual(self.cmd.calls, [])

    def test_stale_located_at_home_falls_back_to_saved_home(self):
        self.add(-120, "LocatedAtHome", False)  # old sample, over 30 min ago
        self.plug_and_charge(where=HOME)
        self.run_at(2.5)
        self.assertEqual(self.cmd.calls, [True])

    def test_stale_located_at_home_falls_back_away(self):
        self.add(-120, "LocatedAtHome", True)
        self.plug_and_charge(where=AWAY)
        self.run_at(2.5)
        self.assertEqual(self.cmd.calls, [])

    def test_no_commander_is_idle(self):
        self.plug_and_charge()
        ev = Events(list(self.rows))
        os.environ["TESLIFE_CMD_TOKEN"] = str(Path(self.tmp.name) / "missing.json")
        try:
            sa.check_sentry_home_charge(self.conn, VID, ev, T0 + timedelta(minutes=3), lambda p: (True, "ok"))
        finally:
            del os.environ["TESLIFE_CMD_TOKEN"]
        self.assertEqual(self.state(), {})

    def test_plain_sentry_notice_is_quiet_after_command(self):
        from process.alerts import _set_state, check_sentry

        _set_state(self.conn, VID, "sentry", "off", T0)
        self.plug_and_charge()
        self.run_at(2.5)
        self.add(3, "SentryMode", "Armed")
        sent: list = []
        check_sentry(self.conn, VID, Events(list(self.rows)), T0 + timedelta(minutes=3.5),
                     lambda p: (sent.append(p) or True, "ok"))
        self.assertEqual(sent, [])


class PrefTests(Base):
    def test_switch_listed_under_security_default_on(self):
        from web.notify import list_prefs, pref_for_alert

        prefs = list_prefs(self.conn, VID)
        kinds = {k["id"]: k for k in prefs["kinds"]}
        self.assertNotIn("sentry_home_charge", kinds)  # v1.24.8: moved to the automation tab
        self.assertTrue(prefs["automation"]["sentry_home_charge"])
        self.assertEqual(pref_for_alert("sentry_auto"), "sentry_home_charge")


class CommanderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "token.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_refresh_writes_new_refresh_token_600(self):
        self.path.write_text(json.dumps({"access_token": "old", "refresh_token": "r1", "expires_at": 0, "client_id": "c"}))

        class Res:
            def __init__(self, body):
                self.body = body
                self.status = 200

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        seen = []

        def opener(req, timeout=None, **kw):
            seen.append(req.full_url)
            if "oauth2" in req.full_url:
                return Res(json.dumps({"access_token": "a2", "refresh_token": "r2", "expires_in": 28800}).encode())
            self.assertEqual(req.get_header("Authorization"), "Bearer a2")
            self.assertEqual(json.loads(req.data), {"on": True})
            return Res(json.dumps({"response": {"result": True, "reason": ""}}).encode())

        cmd = Commander("https://127.0.0.1:4443", TokenStore(str(self.path), opener=opener), opener=opener)
        self.assertEqual(cmd.set_sentry(VID, True), (True, "http 200"))
        saved = json.loads(self.path.read_text())
        self.assertEqual((saved["access_token"], saved["refresh_token"]), ("a2", "r2"))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertTrue(seen[1].endswith("/command/set_sentry_mode"))
        self.assertNotIn("wake", " ".join(seen))


if __name__ == "__main__":
    unittest.main()
