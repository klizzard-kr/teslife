"""집 충전 중 감시 모드: turn Sentry on while the car charges at home, off at unplug.

Away from home the car's own setting already arms Sentry, so nothing happens there.
v1.24.10: with 충전 완료 시 끄기 on, Complete turns Sentry off whoever turned it on
(once per plug session, recorded as complete_off_session), if 충전 중 감시 모드 is on
and the home condition holds when 집에서만 켜기 is on.
Rules:
- ON: DetailedChargeState is Charging, the car is at home, SentryMode is Off, and this
  plug session has not had its one try yet -> set_sentry_mode on. A flag remembers that
  Teslife turned it on (alert_state, survives restarts).
- OFF: the cable is out (Disconnected), the flag is set, and Sentry is still on -> off.
  Sentry that Teslife did not turn on is never turned off.
- The owner wins: when Sentry goes Off by itself after Teslife turned it on (button,
  app, driving away), the flag is cleared and nothing is sent.
- A failed command is retried once about 30 s later (next process round), then a
  failure notice goes out. At most one ON and one OFF per plug session.
- Never wakes the car. Without a configured commander (no token file) it stays idle.

Home: the car's LocatedAtHome signal when it is streamed and fresh, else the saved
place named 집 with its radius (150 m by default).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Callable

from process import Events, _latlon, format_ts, parse_ts

STATE_KIND = "sentry_home_charge"
PREF_KIND = "sentry_home_charge"
ALERT_KIND = "sentry_auto"
RETRY_AFTER = timedelta(seconds=30)
ON_FRESH = timedelta(minutes=30)       # only arm within 30 min of the charge (re)starting
SETTLE = timedelta(minutes=3)          # telemetry may lag the command this long
LOCATED_FRESH = timedelta(minutes=30)
DEFAULT_RADIUS_M = 150.0

MSG_ON = "집에서 충전을 시작해 감시 모드를 켰어요"
MSG_ON_AWAY = "충전을 시작해 감시 모드를 켰어요"
HOME_ONLY_KIND = "sentry_charge_home_only"
OFF_AT_COMPLETE_KIND = "sentry_charge_off_at_complete"
MSG_OFF_COMPLETE = "충전이 끝나 감시 모드를 껐어요"
MSG_OFF = "케이블을 빼서 감시 모드를 다시 껐어요"
MSG_ON_FAIL = "집 충전 중 감시 모드를 켜지 못했어요"
MSG_OFF_FAIL = "감시 모드를 다시 끄지 못했어요. 차 앱에서 꺼 주세요"


def _sentry_on(raw: Any) -> bool | None:
    if raw is None:
        return None
    text = str(raw)
    if text in ("", "Unknown"):
        return None
    return text != "Off"


def _load(conn: sqlite3.Connection, vid: str) -> dict[str, Any]:
    from process.alerts import _get_state

    raw = _get_state(conn, vid, STATE_KIND)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _save(conn: sqlite3.Connection, vid: str, st: dict[str, Any], now: datetime) -> None:
    from process.alerts import _set_state

    _set_state(conn, vid, STATE_KIND, json.dumps(st, sort_keys=True), now)


def feature_on(conn: sqlite3.Connection, vid: str) -> bool:
    """The settings switch. No saved row means on. The push master switch is not used."""
    try:
        from web.notify import _kind_on

        return _kind_on(conn, vid, PREF_KIND)
    except Exception:
        return True


def home_only(conn: sqlite3.Connection, vid: str) -> bool:
    """The child switch 집에서만 켜기. No saved row means on."""
    try:
        from web.notify import _kind_on

        return _kind_on(conn, vid, HOME_ONLY_KIND)
    except Exception:
        return True


def off_at_complete(conn: sqlite3.Connection, vid: str) -> bool:
    """The child switch 충전 완료 시 끄기. No saved row means off."""
    try:
        from web.notify import _pref_row

        return _pref_row(conn, vid, OFF_AT_COMPLETE_KIND) == 1
    except Exception:
        return False


def plug_session(ev: Events) -> tuple[str, datetime] | None:
    """(id, start) of the current plug-in: the first non-Disconnected state after Disconnected."""
    start: datetime | None = None
    for ts, value in ev.series("DetailedChargeState"):
        if value in (None, "", "Unknown"):
            continue
        if value == "Disconnected":
            start = None
        elif start is None:
            start = ts
    if start is None:
        return None
    return format_ts(start), start


def _charging_since(ev: Events) -> datetime | None:
    since = None
    for ts, value in ev.series("DetailedChargeState"):
        if value == "Charging":
            if since is None:
                since = ts
        elif value not in (None, "", "Unknown"):
            since = None
    return since


def _home_place(conn: sqlite3.Connection, vid: str) -> tuple[float, float, float] | None:
    try:
        row = conn.execute(
            "SELECT lat, lon, radius_m FROM places WHERE vehicle_id = ? AND TRIM(name) = ? ORDER BY id LIMIT 1",
            (vid, "집"),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or row[0] is None or row[1] is None:
        return None
    radius = float(row[2]) if row[2] else DEFAULT_RADIUS_M
    return float(row[0]), float(row[1]), radius


def at_home(conn: sqlite3.Connection, vid: str, ev: Events, now: datetime) -> tuple[bool | None, str]:
    """(at home?, method). None when it cannot be told."""
    from process.alerts import _home_flag, parked_location
    from process.geo import distance_m

    seen = ev.series("LocatedAtHome")
    if seen and now - seen[-1][0] <= LOCATED_FRESH:
        flag = _home_flag(seen[-1][1])
        if flag is not None:
            return flag, "LocatedAtHome"
    home = _home_place(conn, vid)
    if home is None:
        return None, "no_home"
    where = _latlon(ev.latest("Location")) or parked_location(conn, vid, ev)
    if not where:
        return None, "no_location"
    return distance_m(where, (home[0], home[1])) <= home[2], "saved_home"


def recently_commanded(conn: sqlite3.Connection, vid: str, on: bool, now: datetime) -> bool:
    """True right after Teslife switched Sentry to this state (quiet the plain on/off notice)."""
    st = _load(conn, vid)
    at = st.get("cmd_at")
    if not at or st.get("cmd_target") != ("on" if on else "off"):
        return False
    try:
        return now - parse_ts(at) <= SETTLE
    except (TypeError, ValueError):
        return False


def _notify(conn, vid, state: str, message: str, data: dict[str, Any], now, sender) -> None:
    from process.alerts import _emit

    _emit(conn, vid, ALERT_KIND, state, message, data, now, sender)


def check_sentry_home_charge(
    conn: sqlite3.Connection, vid: str, ev: Events, now: datetime, sender: Callable,
    commander: Any = None,
) -> None:
    if commander is None:
        from process.tesla_cmd import from_env

        commander = from_env()
    if commander is None:
        return  # not set up on this server: stay idle
    st = _load(conn, vid)
    before = json.dumps(st, sort_keys=True)
    detailed = ev.latest("DetailedChargeState")
    sentry = _sentry_on(ev.latest("SentryMode"))
    plug = plug_session(ev)

    # 1. The owner wins: Sentry went Off by itself after Teslife turned it on.
    if st.get("flag"):
        if sentry:
            st["seen_on"] = True
        elif sentry is False and detailed != "Disconnected":
            cmd_at = st.get("cmd_at")
            settled = not cmd_at or now - parse_ts(cmd_at) > SETTLE
            if st.get("seen_on") or settled:
                st.update(flag=False, seen_on=False, pending=None)

    # 2. A retry that is due.
    pending = st.get("pending") or None
    if pending and now - parse_ts(pending["at"]) < RETRY_AFTER:
        if json.dumps(st, sort_keys=True) != before:
            _save(conn, vid, st, now)
        return

    on_message = MSG_ON
    off_message = MSG_OFF

    def send(target: bool, session: str) -> None:
        attempt = int(pending["attempt"]) + 1 if pending and pending.get("action") == ("on" if target else "off") else 1
        ok, status = commander.set_sentry(vid, target)
        print(f"sentry_auto {'on' if target else 'off'} attempt {attempt}: {status}", flush=True)
        st["cmd_at"], st["cmd_target"] = format_ts(now), ("on" if target else "off")
        if ok:
            st["pending"] = None
            if target:
                st.update(flag=True, seen_on=False, on_session=session)
                _notify(conn, vid, f"on:{session}", on_message, {"sentry": "on", "session": session}, now, sender)
            else:
                st.update(flag=False, seen_on=False, off_session=session)
                _notify(conn, vid, f"off:{session}", off_message, {"sentry": "off", "session": session}, now, sender)
        elif attempt < 2:
            st["pending"] = {"action": "on" if target else "off", "session": session,
                             "attempt": attempt, "at": format_ts(now)}
        else:
            st["pending"] = None
            if target:
                st["on_session"] = session
                _notify(conn, vid, f"on_fail:{session}", MSG_ON_FAIL, {"status": status}, now, sender)
            else:
                st.update(flag=False, seen_on=False, off_session=session)
                _notify(conn, vid, f"off_fail:{session}", MSG_OFF_FAIL, {"status": status}, now, sender)

    # 3. OFF at unplug, only when Teslife turned it on. With 충전 완료 시 끄기, also at Complete.
    complete_off = detailed == "Complete" and off_at_complete(conn, vid)
    # v1.24.10: with 충전 완료 시 끄기 on, Complete turns off Sentry whoever turned it on,
    # once per plug session. Needs 충전 중 감시 모드 on and, when 집에서만 켜기 is on, home.
    any_complete = (complete_off and feature_on(conn, vid) and plug is not None
                    and st.get("complete_off_session") != plug[0])
    if complete_off:
        off_message = MSG_OFF_COMPLETE
    if any_complete and sentry is True:
        session = plug[0]
        home_ok = True
        if home_only(conn, vid):
            home_ok = at_home(conn, vid, ev, now)[0] is True
        retry_due = bool(pending and pending.get("action") == "off" and pending.get("session") == session)
        if home_ok and (not pending or retry_due):
            send(False, session)
            if not st.get("pending"):  # done, or gave up after the retry: once per plug session
                st["complete_off_session"] = session
    elif st.get("flag") and (detailed == "Disconnected" or complete_off):
        session = st.get("on_session") or "?"
        if sentry:
            send(False, session)
        elif sentry is False:
            st.update(flag=False, seen_on=False, pending=None)
    elif pending and pending.get("action") == "off" and not (st.get("flag") and complete_off) \
            and not (complete_off and st.get("complete_off_session")):
        st["pending"] = None  # plugged back in before the retry: nothing to undo now

    # 4. ON while charging at home.
    if (not st.get("flag") and plug and detailed == "Charging" and st.get("on_session") != plug[0]
            and feature_on(conn, vid)):
        since = _charging_since(ev)
        if sentry is True and pending and pending.get("action") == "on" and pending.get("session") == plug[0]:
            # the first try timed out but reached the car: count it as Teslife's
            st.update(flag=True, seen_on=True, on_session=plug[0], pending=None)
        elif sentry is True:
            st["on_session"] = plug[0]  # already on (owner or car): leave it alone
            st["pending"] = None
        elif sentry is False and since is not None and now - since <= ON_FRESH:
            home, _method = at_home(conn, vid, ev, now)
            if home is True:
                send(True, plug[0])
            elif not home_only(conn, vid) and (home is False or _method != "no_home"):
                on_message = MSG_ON_AWAY
                send(True, plug[0])
            elif home is False:
                st["on_session"] = plug[0]  # away: the car's own setting handles it
                st["pending"] = None
    elif pending and pending.get("action") == "on" and detailed != "Charging":
        st["pending"] = None

    if json.dumps(st, sort_keys=True) != before:
        _save(conn, vid, st, now)
