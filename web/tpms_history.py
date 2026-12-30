"""Last 7 days of raw TPMS readings for the Home tire-pressure graph.

Values stay in stored bar. Consecutive identical samples on one wheel are
dropped, except the first reading at or after each trip start or park, so a
wake echo still appears. Outside temperature in the same window is included
for the tooltip. Places and coordinates are not.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from process import format_ts, parse_ts, _as_float

DEFAULT_HOURS = 168
MAX_HOURS = 168
WINDOW = timedelta(hours=DEFAULT_HOURS)
WHEEL_SIGNALS = {
    "fl": "TpmsPressureFl",
    "fr": "TpmsPressureFr",
    "rl": "TpmsPressureRl",
    "rr": "TpmsPressureRr",
}
PRESSURE_EPS = 1e-6
RECOMMENDED_PSI = 42
LOW_PSI = 39.0
PSI_PER_BAR = 14.5038
MAX_POINTS = 480


def _now(now: datetime | None) -> datetime:
    stamp = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _decode_number(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    text = str(raw)
    try:
        import json

        return _as_float(json.loads(text))
    except (TypeError, ValueError):
        return _as_float(text)


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= PRESSURE_EPS


def _signal_rows(
    conn: sqlite3.Connection,
    vehicle_id: str,
    name: str,
    start: str,
    end: str,
) -> list[tuple[str, float]]:
    try:
        rows = conn.execute(
            "SELECT ts, value FROM signals WHERE vehicle_id = ? AND name = ? "
            "AND ts >= ? AND ts <= ? ORDER BY ts",
            (vehicle_id, name, start, end),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[tuple[str, float]] = []
    for ts, raw in rows:
        value = _decode_number(raw)
        if value is None:
            continue
        out.append((str(ts), value))
    return out


def _prior_row(
    conn: sqlite3.Connection, vehicle_id: str, name: str, start: str
) -> dict[str, Any] | None:
    try:
        row = conn.execute(
            "SELECT ts, value FROM signals WHERE vehicle_id = ? AND name = ? "
            "AND ts < ? ORDER BY ts DESC LIMIT 1",
            (vehicle_id, name, start),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    value = _decode_number(row[1] if not isinstance(row, sqlite3.Row) else row["value"])
    ts = row[0] if not isinstance(row, sqlite3.Row) else row["ts"]
    if value is None:
        return None
    return {"ts": str(ts), "value": value}


def compact_series(
    points: list[tuple[str, float]],
    keep_after: list[str],
) -> list[dict[str, Any]]:
    """Drop consecutive identical values, but keep the first sample at/after each mark."""
    marks = sorted(keep_after)
    mark_i = 0
    pending_keep = False
    kept: list[tuple[str, float]] = []
    last: float | None = None
    for ts, value in points:
        while mark_i < len(marks) and marks[mark_i] <= ts:
            pending_keep = True
            mark_i += 1
        if last is None or not _same(value, last) or pending_keep:
            kept.append((ts, value))
            last = value
            pending_keep = False
    if len(kept) > MAX_POINTS:
        kept = _cap_points(kept, marks)
    return [{"ts": ts, "bar": round(value, 4)} for ts, value in kept]


def compact_temp(points: list[tuple[str, float]]) -> list[dict[str, Any]]:
    kept: list[tuple[str, float]] = []
    last: float | None = None
    for ts, value in points:
        if last is None or abs(value - last) > 0.05:
            kept.append((ts, value))
            last = value
    if len(kept) > MAX_POINTS:
        step = max(1, len(kept) // MAX_POINTS)
        trimmed = kept[::step]
        if trimmed[-1] != kept[-1]:
            trimmed.append(kept[-1])
        kept = trimmed
    return [{"ts": ts, "c": round(value, 2)} for ts, value in kept]


def _cap_points(
    points: list[tuple[str, float]], marks: list[str]
) -> list[tuple[str, float]]:
    if len(points) <= MAX_POINTS:
        return points
    keep_idx = {0, len(points) - 1}
    mark_i = 0
    for i, (ts, _value) in enumerate(points):
        while mark_i < len(marks) and marks[mark_i] <= ts:
            keep_idx.add(i)
            mark_i += 1
            break
    step = max(1, len(points) // MAX_POINTS)
    for i in range(0, len(points), step):
        keep_idx.add(i)
    return [points[i] for i in sorted(keep_idx)]


def _trip_rows(
    conn: sqlite3.Connection,
    vehicle_id: str,
    start: datetime,
    end: datetime,
    window: timedelta = WINDOW,
) -> list[dict[str, str]]:
    start_s, end_s = format_ts(start), format_ts(end)
    try:
        rows = conn.execute(
            "SELECT start_ts, end_ts FROM trips WHERE vehicle_id = ? "
            "AND end_ts >= ? AND start_ts <= ? ORDER BY start_ts",
            (vehicle_id, start_s, end_s),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    trips: list[dict[str, str]] = []
    for row in rows:
        trip_start = str(row[0] if not isinstance(row, sqlite3.Row) else row["start_ts"])
        trip_end = str(row[1] if not isinstance(row, sqlite3.Row) else row["end_ts"])
        trips.append({"start_ts": trip_start, "end_ts": trip_end})
    open_start = _open_trip_start(conn, vehicle_id, end, window)
    if open_start is not None:
        open_s = format_ts(open_start)
        if not any(t["start_ts"] == open_s for t in trips):
            trips.append({"start_ts": open_s, "end_ts": end_s})
    return trips


def _open_trip_start(
    conn: sqlite3.Connection, vehicle_id: str, now: datetime, window: timedelta = WINDOW
) -> datetime | None:
    """Current drive: last Gear is not P. Start is the first non-P after the last P."""
    end_s = format_ts(now)
    start_s = format_ts(now - window)
    try:
        seed = conn.execute(
            "SELECT ts, value FROM signals WHERE vehicle_id = ? AND name = 'Gear' "
            "AND ts < ? ORDER BY ts DESC LIMIT 1",
            (vehicle_id, start_s),
        ).fetchall()
        recent = conn.execute(
            "SELECT ts, value FROM signals WHERE vehicle_id = ? AND name = 'Gear' "
            "AND ts >= ? AND ts <= ? ORDER BY ts",
            (vehicle_id, start_s, end_s),
        ).fetchall()
        rows = list(seed) + list(recent)
    except sqlite3.OperationalError:
        return None
    if not rows:
        return None
    decoded: list[tuple[datetime, str]] = []
    for row in rows:
        raw = row[1] if not isinstance(row, sqlite3.Row) else row["value"]
        ts = row[0] if not isinstance(row, sqlite3.Row) else row["ts"]
        try:
            import json

            gear = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            gear = raw
        if gear is None:
            continue
        decoded.append((parse_ts(str(ts)), str(gear)))
    if not decoded or decoded[-1][1] == "P":
        return None
    start = decoded[-1][0]
    for ts, gear in reversed(decoded):
        if gear == "P":
            break
        start = ts
    return start


def parse_hours(raw: str | None) -> int:
    if raw is None or raw == "":
        return DEFAULT_HOURS
    try:
        hours = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("hours must be an integer") from exc
    if hours < 1 or hours > MAX_HOURS:
        raise ValueError("hours must be between 1 and 168")
    return hours


def tpms_history(
    conn: sqlite3.Connection,
    vehicle_id: str,
    now: datetime | None = None,
    hours: int = DEFAULT_HOURS,
) -> dict[str, Any]:
    hours = parse_hours(str(hours))
    window = timedelta(hours=hours)
    end = _now(now)
    start = end - window
    start_s, end_s = format_ts(start), format_ts(end)
    trips = _trip_rows(conn, vehicle_id, start, end, window)
    marks = []
    for trip in trips:
        marks.append(trip["start_ts"])
        marks.append(trip["end_ts"])

    wheels: dict[str, list[dict[str, Any]]] = {}
    prior: dict[str, dict[str, Any]] = {}
    any_reading = False
    for key, name in WHEEL_SIGNALS.items():
        series = compact_series(_signal_rows(conn, vehicle_id, name, start_s, end_s), marks)
        wheels[key] = series
        if series:
            any_reading = True
        seed = _prior_row(conn, vehicle_id, name, start_s)
        if seed:
            prior[key] = {"ts": seed["ts"], "bar": round(seed["value"], 4)}

    temp_prior = _prior_row(conn, vehicle_id, "OutsideTemp", start_s)
    outside = compact_temp(_signal_rows(conn, vehicle_id, "OutsideTemp", start_s, end_s))
    payload: dict[str, Any] = {
        "vehicle_id": vehicle_id,
        "from": start_s,
        "to": end_s,
        "hours": hours,
        "unit": "bar",
        "recommended_psi": RECOMMENDED_PSI,
        "recommended_bar": round(RECOMMENDED_PSI / PSI_PER_BAR, 4),
        "low_psi": LOW_PSI,
        "low_bar": round(LOW_PSI / PSI_PER_BAR, 4),
        "wheels": wheels,
        "prior": prior,
        "outside_temp": outside,
        "empty": not any_reading,
    }
    if temp_prior:
        payload["outside_temp_prior"] = {"ts": temp_prior["ts"], "c": round(temp_prior["value"], 2)}
    return payload
