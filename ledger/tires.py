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
WHEEL_SIGNALS = {
    "fl": "TpmsPressureFl",
    "fr": "TpmsPressureFr",
    "rl": "TpmsPressureRl",
    "rr": "TpmsPressureRr",
}
PRESSURE_EPS = 1e-6
DRIVE_GEARS = ("D", "R", "N")
PARK_MERGE = timedelta(minutes=3)  # same brief-stop window as process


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


def _parse_ts(ts: str) -> datetime:
    from process import parse_ts

    return parse_ts(ts)


def _signal_series(
    conn: sqlite3.Connection, vehicle_id: str, name: str
) -> list[tuple[datetime, Any]]:
    try:
        rows = conn.execute(
            "SELECT ts, value FROM signals WHERE vehicle_id = ? AND name = ? ORDER BY ts",
            (vehicle_id, name),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[tuple[datetime, Any]] = []
    for ts, raw in rows:
        try:
            out.append((_parse_ts(ts), _decode(raw)))
        except (TypeError, ValueError):
            continue
    return out


def open_drive_start(
    conn: sqlite3.Connection,
    vehicle_id: str,
    now: datetime | None = None,
) -> datetime | None:
    """Start of the current drive, or None while parked.

    Matches Home / `/api/live`: Gear missing or `P` is parked. A return to
    D/R/N within PARK_MERGE keeps the same trip start, same as process.
    """
    if car_parked(conn, vehicle_id):
        return None
    gears = [
        (ts, value)
        for ts, value in _signal_series(conn, vehicle_id, "Gear")
        if value in ("P",) + DRIVE_GEARS
    ]
    if not gears:
        return None
    trip_start: datetime | None = None
    park_at: datetime | None = None
    prev: Any | None = None
    for ts, gear in gears:
        if gear == "P":
            if prev != "P" and trip_start is not None:
                park_at = ts
            prev = gear
            continue
        if trip_start is None:
            trip_start = ts
        elif park_at is not None:
            if ts - park_at > PARK_MERGE:
                trip_start = ts
            park_at = None
        prev = gear
    if trip_start is None:
        return None
    if park_at is None:
        return trip_start
    now = now or datetime.now(timezone.utc)
    if now - park_at <= PARK_MERGE:
        return trip_start
    return None


def _wheel_samples(
    conn: sqlite3.Connection, vehicle_id: str, name: str
) -> list[tuple[datetime, float]]:
    samples: list[tuple[datetime, float]] = []
    for ts, raw in _signal_series(conn, vehicle_id, name):
        bar = _as_float(raw)
        if bar is not None:
            samples.append((ts, bar))
    return samples


def _cached_at_start(
    samples: list[tuple[datetime, float]], start: datetime
) -> float | None:
    cached = None
    for ts, val in samples:
        if ts <= start:
            cached = val
        else:
            break
    return cached


def four_wheels_fresh_since(
    conn: sqlite3.Connection,
    vehicle_id: str,
    start: datetime,
    now: datetime | None = None,
) -> bool:
    """True when every wheel has a fresh post-start TPMS sample (PR #40).

    Parked-cache echoes in the first wake window do not count. A staggered
    burst is incomplete until Fl, Fr, Rl, and Rr have each reported.
    """
    from process import _fresh_wheel_samples

    end = now or datetime.now(timezone.utc)
    latest_seen = start
    wheels: dict[str, list[tuple[datetime, float]]] = {}
    cached: dict[str, float | None] = {}
    for wheel, name in WHEEL_SIGNALS.items():
        samples = _wheel_samples(conn, vehicle_id, name)
        wheels[wheel] = samples
        cached[wheel] = _cached_at_start(samples, start)
        if samples:
            latest_seen = max(latest_seen, samples[-1][0])
    if latest_seen > end:
        end = latest_seen
    for wheel in WHEEL_KEYS:
        fresh = _fresh_wheel_samples(wheels[wheel], cached[wheel], start, end)
        if not fresh:
            return False
    return True


def driving_tpms_waiting(
    conn: sqlite3.Connection,
    vehicle_id: str,
    now: datetime | None = None,
    trip_in_progress: bool | None = None,
) -> bool:
    """True while driving until all four wheels have fresh post-start TPMS."""
    driving = (not car_parked(conn, vehicle_id)) if trip_in_progress is None else trip_in_progress
    if not driving:
        return False
    start = open_drive_start(conn, vehicle_id, now)
    if start is None:
        # Gear says driving but the walk found no start: keep waiting rather
        # than judging the parked cache.
        return True
    return not four_wheels_fresh_since(conn, vehicle_id, start, now)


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
