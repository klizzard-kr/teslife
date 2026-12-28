"""Recommended cold tire pressure: fixed 42 psi.

Official source: Tesla says to keep the cold pressures on the Tire and Loading Information label
(driver door pillar), checked after the car has been stationary for over three hours. For this car
(Model Y Premium RWD 2025+, option $WY19P 19" Crossflow, 255/45R19) the label value is 42 psi /
290 kPa (2.9 bar) front and rear. Tesla gives no separate seasonal or tire-type value and the
evidence for seasonal +/- rules is weak, so it is a code constant used only for chat
alerts (tire_low, slow leak, TPMS warning, trip texts). The web no longer edits or shows it.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

PSI_PER_BAR = 14.5038
LABEL_BAR = 2.9            # 290 kPa / 42 psi on the door label (19" 255/45R19)
LOW_PSI = 39.0             # warn only when the printed psi is strictly under this
LOW_MARGIN_BAR = 0.2       # kept for older callers; the warning line is LOW_PSI
WHEEL = {"code": "WY19P", "name": "19인치 Crossflow", "size": "255/45R19"}
ATM_BAR = 1.01325          # standard atmosphere, used as absolute pressure in the gas law
TEMP_DELTA_C = 3.0         # apply the estimate only when |current - measured| is at least this
TEMP_MIN_C = -200.0        # readings at or below this are treated as missing
WHEEL_KEYS = ("fl", "fr", "rl", "rr")
DRIVE_GEARS = ("D", "R", "N")
# Same wake-echo window process uses for trip tire_before / tire_after.
TIRE_WAKE_WINDOW = timedelta(seconds=60)
# After the first fresh in-trip wheel, wait this long for the rest before judging stale cache.
TIRE_PARTIAL_WAIT = timedelta(seconds=180)
# If no wheel reports a fresh in-trip value, judge the cache after this long from trip start.
TIRE_TOTAL_WAIT = timedelta(seconds=1800)
WHEEL_SIGNALS = {
    "fl": "TpmsPressureFl",
    "fr": "TpmsPressureFr",
    "rl": "TpmsPressureRl",
    "rr": "TpmsPressureRr",
}
PRESSURE_EPS = 1e-6


def get_tire_settings(conn: sqlite3.Connection | None = None, vid: str | None = None) -> dict[str, Any]:
    """Constant settings (conn/vid kept for callers; nothing is read)."""
    rec = {"front": LABEL_BAR, "rear": LABEL_BAR}
    return {
        "wheel": dict(WHEEL),
        "recommended": rec,
        "recommended_psi": {ax: round(v * PSI_PER_BAR) for ax, v in rec.items()},
        "low_margin_bar": LOW_MARGIN_BAR,
        "low_psi": LOW_PSI,
        "label_bar": LABEL_BAR,
    }


def recommended_for(settings: dict[str, Any], wheel: str) -> float:
    return settings["recommended"]["front" if wheel in ("fl", "fr") else "rear"]


def displayed_psi(bar: float) -> float:
    """Same 1-decimal psi the home tile prints (``toFixed(1)``)."""
    return float(f"{float(bar) * PSI_PER_BAR:.1f}")


def displayed_low_wheels(pressures: dict[str, Any], settings: dict[str, Any] | None = None) -> list[str]:
    """Wheels whose printed psi is strictly under 39.0.

    The comparison is that one-decimal psi, not the bar figure and not the
    42 psi label. A tile that reads 39.0 or 41.7 is not low. 38.9 is.
    """
    del settings
    low = []
    for wheel in ("fl", "fr", "rl", "rr"):
        raw = (pressures or {}).get(wheel)
        if not isinstance(raw, (int, float)):
            continue
        if displayed_psi(raw) < LOW_PSI:
            low.append(wheel)
    return low


def low_wheels(reading: dict[str, Any] | None, settings: dict[str, Any]) -> list[tuple[str, float, float]]:
    """[(wheel, value_bar, below_recommended_bar)] when the printed psi is under 39.0."""
    out = []
    if not reading:
        return out
    for w in ("fl", "fr", "rl", "rr"):
        v = reading.get(w)
        if not isinstance(v, (int, float)):
            continue
        if displayed_psi(v) < LOW_PSI:
            below = recommended_for(settings, w) - float(v)
            out.append((w, float(v), below))
    return out


def psi_text(bar: float, digits: int = 1) -> str:
    return f"{bar * PSI_PER_BAR:.{digits}f}"


def rec_text(settings: dict[str, Any]) -> str:
    """'42 psi' when front and rear match, else '앞 42 · 뒤 44 psi'."""
    f, r = settings["recommended_psi"]["front"], settings["recommended_psi"]["rear"]
    return f"{f} psi" if f == r else f"앞 {f} · 뒤 {r} psi"


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def valid_temp_c(value: Any) -> float | None:
    """Outside temperature in °C, or None when missing / physically unusable."""
    temp = _as_float(value)
    if temp is None or temp <= TEMP_MIN_C:
        return None
    return temp


def estimate_bar(measured_bar: Any, measured_temp_c: Any, current_temp_c: Any) -> float | None:
    """Gauge pressure at current_temp_c from a measurement at measured_temp_c.

    Ideal gas, constant volume: P_abs / T is constant. Absolute pressure is
    gauge + 1.01325 bar. Returns None when any input is missing or unusable.
    """
    bar = _as_float(measured_bar)
    t0 = valid_temp_c(measured_temp_c)
    t1 = valid_temp_c(current_temp_c)
    if bar is None or t0 is None or t1 is None:
        return None
    kelvin0 = t0 + 273.15
    kelvin1 = t1 + 273.15
    if kelvin0 <= 0 or kelvin1 <= 0:
        return None
    return ((bar + ATM_BAR) * kelvin1 / kelvin0) - ATM_BAR


def estimate_psi(measured_bar: Any, measured_temp_c: Any, current_temp_c: Any) -> float | None:
    bar = estimate_bar(measured_bar, measured_temp_c, current_temp_c)
    return None if bar is None else bar * PSI_PER_BAR


def adjustment_active(
    trip_in_progress: bool,
    measured_temp_c: Any,
    current_temp_c: Any,
) -> bool:
    """True only while parked and the two usable temperatures differ by >= 3 °C."""
    if trip_in_progress:
        return False
    t0 = valid_temp_c(measured_temp_c)
    t1 = valid_temp_c(current_temp_c)
    if t0 is None or t1 is None:
        return False
    return abs(t1 - t0) >= TEMP_DELTA_C


def _decode(raw: Any) -> Any:
    if raw is None:
        return None
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def _latest_signal(conn: sqlite3.Connection, vehicle_id: str, name: str) -> tuple[str, Any, str] | None:
    """(ts, decoded value, raw stored value) using the (vehicle_id, name, ts) index."""
    try:
        row = conn.execute(
            "SELECT ts, value FROM signals WHERE vehicle_id = ? AND name = ? ORDER BY ts DESC LIMIT 1",
            (vehicle_id, name),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    return row[0], _decode(row[1]), row[1]


def latest_pressures(conn: sqlite3.Connection, vehicle_id: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for wheel, name in WHEEL_SIGNALS.items():
        hit = _latest_signal(conn, vehicle_id, name)
        if not hit:
            continue
        bar = _as_float(hit[1])
        if bar is not None:
            out[wheel] = bar
    return out


def _first_ts_of_raw(conn: sqlite3.Connection, vehicle_id: str, name: str, raw: str) -> str | None:
    """Start of the current unchanged run of this exact stored value."""
    try:
        changed = conn.execute(
            "SELECT MAX(ts) FROM signals WHERE vehicle_id = ? AND name = ? AND value != ?",
            (vehicle_id, name, raw),
        ).fetchone()
        if changed and changed[0]:
            row = conn.execute(
                "SELECT MIN(ts) FROM signals WHERE vehicle_id = ? AND name = ? AND ts > ? AND value = ?",
                (vehicle_id, name, changed[0], raw),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT MIN(ts) FROM signals WHERE vehicle_id = ? AND name = ? AND value = ?",
                (vehicle_id, name, raw),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row and row[0] else None


def _pressures_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    for wheel in WHEEL_KEYS:
        a, b = _as_float(left.get(wheel)), _as_float(right.get(wheel))
        if a is None or b is None or abs(a - b) > PRESSURE_EPS:
            return False
    return True


def _reading_match_ts(conn: sqlite3.Connection, vehicle_id: str, pressures: dict[str, float]) -> str | None:
    """Latest tire_readings / trip-end snapshot whose four wheels match the live tuple."""
    try:
        rows = conn.execute(
            "SELECT ts, fl, fr, rl, rr FROM tire_readings WHERE vehicle_id = ? ORDER BY ts DESC",
            (vehicle_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        got = {"fl": row[1], "fr": row[2], "rl": row[3], "rr": row[4]}
        if _pressures_match(got, pressures):
            return row[0]
    try:
        trips = conn.execute(
            "SELECT end_ts, tire_after FROM trips WHERE vehicle_id = ? ORDER BY end_ts DESC",
            (vehicle_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        trips = []
    for end_ts, raw in trips:
        if not raw:
            continue
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and _pressures_match(payload, pressures):
            return payload.get("ts") or end_ts
    return None


def measured_tpms_ts(conn: sqlite3.Connection, vehicle_id: str) -> str | None:
    """When the current four-wheel pressures were actually measured.

    Parked wake-ups re-broadcast cached TpmsPressure* values with a new timestamp,
    so the latest signal ts is not the measurement time. Walk each wheel back to
    the start of its current value, then take the latest of those four starts
    (the moment the current 4-tuple first appeared). Fall back to a matching
    tire_readings / trip-end snapshot when signals cannot name that start.
    """
    starts: list[str] = []
    pressures: dict[str, float] = {}
    missing = False
    for wheel, name in WHEEL_SIGNALS.items():
        hit = _latest_signal(conn, vehicle_id, name)
        if not hit:
            missing = True
            break
        bar = _as_float(hit[1])
        if bar is None:
            return None
        pressures[wheel] = bar
        first = _first_ts_of_raw(conn, vehicle_id, name, hit[2])
        if first:
            starts.append(first)
    if not missing and len(starts) == 4:
        return max(starts)
    if len(pressures) == 4:
        return _reading_match_ts(conn, vehicle_id, pressures)
    try:
        row = conn.execute(
            "SELECT ts, fl, fr, rl, rr FROM tire_readings WHERE vehicle_id = ? ORDER BY ts DESC LIMIT 1",
            (vehicle_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row:
        stored = {"fl": row[1], "fr": row[2], "rl": row[3], "rr": row[4]}
        return _reading_match_ts(conn, vehicle_id, stored) or row[0]
    return None


def outside_temp_at_or_before(conn: sqlite3.Connection, vehicle_id: str, ts: str) -> float | None:
    try:
        row = conn.execute(
            """
            SELECT value FROM signals
            WHERE vehicle_id = ? AND name = 'OutsideTemp' AND ts <= ?
            ORDER BY ts DESC LIMIT 1
            """,
            (vehicle_id, ts),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row:
        temp = valid_temp_c(_decode(row[0]))
        if temp is not None:
            return temp
    try:
        reading = conn.execute(
            """
            SELECT outside_temp FROM tire_readings
            WHERE vehicle_id = ? AND ts <= ? AND outside_temp IS NOT NULL
            ORDER BY ts DESC LIMIT 1
            """,
            (vehicle_id, ts),
        ).fetchone()
    except sqlite3.OperationalError:
        reading = None
    return valid_temp_c(reading[0]) if reading else None


def latest_outside_temp(conn: sqlite3.Connection, vehicle_id: str) -> float | None:
    hit = _latest_signal(conn, vehicle_id, "OutsideTemp")
    return valid_temp_c(hit[1]) if hit else None


def car_parked(conn: sqlite3.Connection, vehicle_id: str) -> bool:
    """Same rule as the Home trip flag: Gear missing or P means not driving."""
    hit = _latest_signal(conn, vehicle_id, "Gear")
    if not hit or hit[1] is None:
        return True
    return hit[1] == "P"


def _empty_temp_payload() -> dict[str, Any]:
    return {
        "active": False,
        "measured_ts": None,
        "measured_temp_c": None,
        "current_temp_c": None,
        "estimated_bar": None,
        "estimated_psi": None,
    }


def tire_temp_snapshot(
    conn: sqlite3.Connection,
    vehicle_id: str,
    *,
    trip_in_progress: bool | None = None,
    pressures: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Measurement time, both temperatures, and the current-temperature estimate."""
    payload = _empty_temp_payload()
    parked = (not trip_in_progress) if trip_in_progress is not None else car_parked(conn, vehicle_id)
    live = pressures if pressures is not None else latest_pressures(conn, vehicle_id)
    measured_ts = measured_tpms_ts(conn, vehicle_id)
    measured_temp = outside_temp_at_or_before(conn, vehicle_id, measured_ts) if measured_ts else None
    current_temp = latest_outside_temp(conn, vehicle_id)
    payload["measured_ts"] = measured_ts
    payload["measured_temp_c"] = measured_temp
    payload["current_temp_c"] = current_temp
    if not adjustment_active(not parked, measured_temp, current_temp):
        return payload
    estimated_bar: dict[str, float] = {}
    estimated_psi: dict[str, float] = {}
    for wheel in WHEEL_KEYS:
        bar = estimate_bar((live or {}).get(wheel), measured_temp, current_temp)
        if bar is None:
            return payload
        estimated_bar[wheel] = bar
        estimated_psi[wheel] = bar * PSI_PER_BAR
    payload["active"] = True
    payload["estimated_bar"] = estimated_bar
    payload["estimated_psi"] = estimated_psi
    return payload


def alert_pressures(
    displayed: dict[str, Any],
    temp: dict[str, Any] | None,
) -> tuple[dict[str, Any], str]:
    """Pressures the 39 psi line should use, and the basis name."""
    if temp and temp.get("active") and isinstance(temp.get("estimated_bar"), dict):
        return temp["estimated_bar"], "estimated"
    return displayed, "displayed"


def _parse_iso(ts: Any) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    text = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _aware(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


def _signal_rows(
    conn: sqlite3.Connection, vehicle_id: str, name: str
) -> list[tuple[str, Any, str]]:
    try:
        rows = conn.execute(
            "SELECT ts, value FROM signals WHERE vehicle_id = ? AND name = ? ORDER BY ts",
            (vehicle_id, name),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[tuple[str, Any, str]] = []
    for ts, raw in rows:
        stored = raw if isinstance(raw, str) else json.dumps(raw, separators=(",", ":"))
        out.append((ts, _decode(raw), stored))
    return out


def current_drive_start(conn: sqlite3.Connection, vehicle_id: str) -> datetime | None:
    """Start of the current drive: first D/R/N after the latest P. None while parked."""
    latest = _latest_signal(conn, vehicle_id, "Gear")
    if not latest or latest[1] not in DRIVE_GEARS:
        return None
    last_park: str | None = None
    start: datetime | None = None
    for ts, value, _raw in _signal_rows(conn, vehicle_id, "Gear"):
        if value == "P":
            last_park = ts
            start = None
            continue
        if value in DRIVE_GEARS and start is None and (last_park is None or ts > last_park):
            start = _parse_iso(ts)
    return start


def fresh_wheel_samples(
    samples: list[tuple[datetime, float]],
    cached: float | None,
    start: datetime,
    now: datetime,
) -> list[tuple[datetime, float]]:
    """Post-start samples for one wheel, without a leading wake-up echo.

    Same rule as trip tire_before / tire_after: a rebroadcast of the parked
    cache in the first 60 s is not a fresh measurement.
    """
    during = [(ts, val) for ts, val in samples if start < ts <= now]
    if cached is None or not during:
        return during
    differs = any(val != cached for _ts, val in during)
    if differs:
        i = 0
        while i < len(during) and during[i][1] == cached and during[i][0] <= start + TIRE_WAKE_WINDOW:
            i += 1
        return during[i:]
    if all(ts <= start + TIRE_WAKE_WINDOW for ts, _val in during):
        return []
    return during


def _wheel_samples(
    conn: sqlite3.Connection, vehicle_id: str, wheel: str
) -> list[tuple[datetime, float, str]]:
    name = WHEEL_SIGNALS[wheel]
    out: list[tuple[datetime, float, str]] = []
    for ts, value, raw in _signal_rows(conn, vehicle_id, name):
        parsed = _parse_iso(ts)
        bar = _as_float(value)
        if parsed is None or bar is None:
            continue
        out.append((parsed, bar, raw))
    return out


def _cached_at_start(
    samples: list[tuple[datetime, float, str]], start: datetime
) -> tuple[float | None, str | None]:
    cached = None
    raw = None
    for ts, bar, stored in samples:
        if ts <= start:
            cached = bar
            raw = stored
        else:
            break
    return cached, raw


def _stale_estimate_bar(
    conn: sqlite3.Connection,
    vehicle_id: str,
    wheel: str,
    measured_bar: float,
    stored_raw: str | None,
    current_temp_c: float | None,
) -> float | None:
    """Current-temperature estimate of one stale wheel, or None if no relief applies."""
    name = WHEEL_SIGNALS[wheel]
    measured_ts = None
    if stored_raw:
        measured_ts = _first_ts_of_raw(conn, vehicle_id, name, stored_raw)
    if measured_ts is None:
        hit = _latest_signal(conn, vehicle_id, name)
        if hit:
            measured_ts = _first_ts_of_raw(conn, vehicle_id, name, hit[2]) or hit[0]
    measured_temp = outside_temp_at_or_before(conn, vehicle_id, measured_ts) if measured_ts else None
    t0 = valid_temp_c(measured_temp)
    t1 = valid_temp_c(current_temp_c)
    if t0 is None or t1 is None or abs(t1 - t0) < TEMP_DELTA_C:
        return None
    return estimate_bar(measured_bar, t0, t1)


def driving_low_pressure_eval(
    conn: sqlite3.Connection,
    vehicle_id: str,
    *,
    now: datetime | None = None,
    pressures: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """39 psi line while driving, using fresh in-trip TPMS when it has arrived.

    Fresh wheels are judged immediately on the displayed psi. While some but
    not all wheels have a fresh reading, stale cache is held for up to 180 s
    even if that cache looks low. With no fresh wheel yet, a stale reading
    alerts only when it is still low at the current temperature, or after
    1800 s with no fresh wheel at all.
    """
    clock = _aware(now)
    displayed = pressures if pressures is not None else latest_pressures(conn, vehicle_id)
    start = current_drive_start(conn, vehicle_id)
    current_temp = latest_outside_temp(conn, vehicle_id)
    empty = {
        "low": displayed_low_wheels(displayed) if displayed else [],
        "basis": "displayed",
        "pressures": dict(displayed or {}),
        "displayed": dict(displayed or {}),
        "estimated_wheels": [],
        "fresh_wheels": [],
        "trip_start": None,
        "measured_temp_c": None,
        "current_temp_c": current_temp,
        "measured_ts": None,
    }
    if start is None:
        return empty

    wheel_state: dict[str, dict[str, Any]] = {}
    first_fresh: datetime | None = None
    fresh_wheels: list[str] = []
    for wheel in WHEEL_KEYS:
        samples = _wheel_samples(conn, vehicle_id, wheel)
        cached, cached_raw = _cached_at_start(samples, start)
        series = [(ts, bar) for ts, bar, _raw in samples]
        fresh = fresh_wheel_samples(series, cached, start, clock)
        latest_raw = samples[-1][2] if samples else cached_raw
        live = displayed.get(wheel)
        if not isinstance(live, (int, float)) and samples:
            live = samples[-1][1]
        wheel_state[wheel] = {
            "fresh": fresh,
            "cached": cached,
            "cached_raw": cached_raw,
            "latest_raw": latest_raw,
            "live": live,
        }
        if fresh:
            fresh_wheels.append(wheel)
            stamp = fresh[0][0]
            if first_fresh is None or stamp < first_fresh:
                first_fresh = stamp

    all_fresh = len(fresh_wheels) == len(WHEEL_KEYS)
    partial_timeout = (
        first_fresh is not None and clock - first_fresh >= TIRE_PARTIAL_WAIT
    )
    total_timeout = (not fresh_wheels) and (clock - start >= TIRE_TOTAL_WAIT)

    judged: dict[str, float] = {}
    estimated_wheels: list[str] = []
    low: list[str] = []
    measured_temp_c = None
    measured_ts = None
    for wheel in WHEEL_KEYS:
        state = wheel_state[wheel]
        live = state["live"]
        if not isinstance(live, (int, float)):
            continue
        live_bar = float(live)
        if state["fresh"] or all_fresh:
            judged[wheel] = live_bar
            if displayed_psi(live_bar) < LOW_PSI:
                low.append(wheel)
            continue
        stale_bar = state["cached"] if isinstance(state["cached"], (int, float)) else live_bar
        if partial_timeout or total_timeout:
            judged[wheel] = float(stale_bar)
            if displayed_psi(stale_bar) < LOW_PSI:
                low.append(wheel)
            continue
        # Staggered burst: some wheels just updated, the rest usually follow
        # within seconds. Hold those stale wheels until TIRE_PARTIAL_WAIT.
        if first_fresh is not None and not all_fresh:
            judged[wheel] = float(stale_bar)
            continue
        estimate = _stale_estimate_bar(
            conn,
            vehicle_id,
            wheel,
            float(stale_bar),
            state["cached_raw"] or state["latest_raw"],
            current_temp,
        )
        if estimate is not None:
            judged[wheel] = estimate
            estimated_wheels.append(wheel)
            if measured_ts is None:
                raw = state["cached_raw"] or state["latest_raw"]
                if raw:
                    measured_ts = _first_ts_of_raw(conn, vehicle_id, WHEEL_SIGNALS[wheel], raw)
                    measured_temp_c = (
                        outside_temp_at_or_before(conn, vehicle_id, measured_ts) if measured_ts else None
                    )
            if displayed_psi(estimate) < LOW_PSI:
                low.append(wheel)
        else:
            judged[wheel] = float(stale_bar)
            if displayed_psi(stale_bar) < LOW_PSI:
                low.append(wheel)

    return {
        "low": low,
        "basis": "estimated" if estimated_wheels else "displayed",
        "pressures": judged,
        "displayed": dict(displayed or {}),
        "estimated_wheels": estimated_wheels,
        "fresh_wheels": fresh_wheels,
        "trip_start": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "measured_temp_c": measured_temp_c,
        "current_temp_c": current_temp,
        "measured_ts": measured_ts,
    }
