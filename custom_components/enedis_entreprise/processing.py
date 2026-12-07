"""Pure data processing for Enedis 'mesure_synchrone v3' responses.

This module has no Home Assistant dependency so it can be unit tested alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
import re
from typing import Any

_STEP_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?$")


def parse_step_minutes(step: str | None, default: int = 30) -> int:
    """Convert an ISO 8601 step like 'PT30M' or 'PT1H' into minutes."""
    if not step:
        return default
    match = _STEP_RE.match(step.strip().upper())
    if not match:
        return default
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    total = hours * 60 + minutes
    return total or default


def _select_grandeur(payload: dict[str, Any], metier: str = "CONS") -> dict[str, Any] | None:
    grandeurs = payload.get("grandeur") or []
    if isinstance(grandeurs, dict):
        grandeurs = [grandeurs]
    for grandeur in grandeurs:
        if str(grandeur.get("grandeurMetier", "")).upper() == metier:
            return grandeur
    return grandeurs[0] if grandeurs else None


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def parse_daily_values(payload: dict[str, Any]) -> dict[date, float]:
    """Return {day: value} from a daily response (energy in Wh or power in W)."""
    grandeur = _select_grandeur(payload)
    result: dict[date, float] = {}
    if not grandeur:
        return result
    for point in grandeur.get("points") or []:
        raw_date = str(point.get("d", ""))[:10]
        value = _to_float(point.get("v"))
        if value is None:
            continue
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            continue
        result[day] = value
    return result


@dataclass(slots=True)
class MaxPower:
    """Maximum power reached on a day."""

    day: date
    watts: float
    at: datetime | None


def parse_max_power(payload: dict[str, Any], tz: tzinfo) -> dict[date, MaxPower]:
    """Return {day: MaxPower} from a puissance_conso_max_quotidienne response."""
    grandeur = _select_grandeur(payload)
    result: dict[date, MaxPower] = {}
    if not grandeur:
        return result
    for point in grandeur.get("points") or []:
        raw = str(point.get("d", ""))
        value = _to_float(point.get("v"))
        if value is None or len(raw) < 10:
            continue
        try:
            day = date.fromisoformat(raw[:10])
        except ValueError:
            continue
        moment: datetime | None = None
        if len(raw) > 10:
            try:
                moment = datetime.fromisoformat(raw)
            except ValueError:
                moment = None
            if moment is not None and moment.tzinfo is None:
                moment = moment.replace(tzinfo=tz)
        result[day] = MaxPower(day=day, watts=value, at=moment)
    return result


@dataclass(slots=True)
class CdcPoint:
    """One load-curve interval, already converted to an UTC start."""

    start: datetime  # aware, UTC
    minutes: int
    watts: float

    @property
    def wh(self) -> float:
        """Energy of the interval in Wh."""
        return self.watts * self.minutes / 60


def _localize(naive: datetime, tz: tzinfo, previous_utc: datetime | None) -> datetime:
    """Localize a naive local time, resolving the DST fold by chronology."""
    first = naive.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
    if previous_utc is not None and first <= previous_utc:
        second = naive.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
        if second > previous_utc:
            return second
    return first


def parse_load_curve(
    payload: dict[str, Any], tz: tzinfo, range_start: date | None = None
) -> list[CdcPoint]:
    """Parse a courbe_de_charge_consommation response into UTC intervals.

    Enedis timestamps a load-curve point at the end of its interval
    (00:30 covers 00:00-00:30). If the response contains a point stamped
    exactly at local midnight of the first requested day, the stamps are
    taken as interval starts instead.
    """
    grandeur = _select_grandeur(payload)
    if not grandeur:
        return []
    raw_points = grandeur.get("points") or []
    parsed: list[tuple[datetime, int, float]] = []
    previous_utc: datetime | None = None
    for point in raw_points:
        raw = str(point.get("d", "")).strip()
        value = _to_float(point.get("v"))
        if value is None or not raw:
            continue
        try:
            stamp = datetime.fromisoformat(raw)
        except ValueError:
            continue
        if stamp.tzinfo is None:
            stamp_utc = _localize(stamp, tz, previous_utc)
        else:
            stamp_utc = stamp.astimezone(timezone.utc)
        previous_utc = stamp_utc
        minutes = parse_step_minutes(point.get("p"))
        parsed.append((stamp_utc, minutes, value))

    if not parsed:
        return []

    stamps_are_starts = False
    if range_start is not None:
        midnight = datetime.combine(range_start, datetime.min.time(), tz).astimezone(
            timezone.utc
        )
        stamps_are_starts = any(stamp == midnight for stamp, _, _ in parsed)

    points: list[CdcPoint] = []
    for stamp_utc, minutes, value in parsed:
        start = stamp_utc if stamps_are_starts else stamp_utc - timedelta(minutes=minutes)
        points.append(CdcPoint(start=start, minutes=minutes, watts=value))
    points.sort(key=lambda p: p.start)
    return points


def local_day_bounds(day: date, tz: tzinfo) -> tuple[datetime, datetime]:
    """UTC bounds of a local day (handles 23h/25h DST days)."""
    start = datetime.combine(day, datetime.min.time(), tz).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tz).astimezone(
        timezone.utc
    )
    return start, end


def hourly_from_cdc(points: list[CdcPoint], day: date, tz: tzinfo) -> dict[datetime, float] | None:
    """Return {utc_hour_start: Wh} for a day, or None if the curve is incomplete."""
    start, end = local_day_bounds(day, tz)
    expected = int((end - start).total_seconds() // 60)
    covered = 0
    hours: dict[datetime, float] = {}
    seen: set[datetime] = set()
    for point in points:
        if point.start < start or point.start >= end or point.start in seen:
            continue
        seen.add(point.start)
        covered += point.minutes
        hour = point.start.replace(minute=0, second=0, microsecond=0)
        hours[hour] = hours.get(hour, 0.0) + point.wh
    if covered < expected:
        return None
    # Make sure every hour of the day exists, even at 0 Wh.
    cursor = start
    while cursor < end:
        hours.setdefault(cursor, 0.0)
        cursor += timedelta(hours=1)
    return dict(sorted(hours.items()))


@dataclass(slots=True)
class DayPlan:
    """Hourly energy (kWh) to import for one local day."""

    day: date
    source: str  # "cdc" or "daily"
    hours: dict[datetime, float]


def plan_days(
    first_day: date,
    last_day: date,
    daily_wh: dict[date, float],
    cdc_points: list[CdcPoint],
    tz: tzinfo,
    today: date,
    max_wait_days: int,
) -> list[DayPlan]:
    """Build the hourly import plan from first_day to last_day (inclusive).

    - A day with a complete load curve is imported hour by hour. When the
      daily total (from meter indexes) is also known, the hours are scaled
      so the day matches it.
    - Otherwise the daily total is imported on the day's first hour.
    - A recent day with no data stops the plan (it may still be published);
      an older one is skipped.
    """
    plans: list[DayPlan] = []
    day = first_day
    while day <= last_day:
        hourly_wh = hourly_from_cdc(cdc_points, day, tz) if cdc_points else None
        total_wh = daily_wh.get(day)
        if hourly_wh is not None:
            curve_total = sum(hourly_wh.values())
            if total_wh is not None and curve_total > 0:
                factor = total_wh / curve_total
                hourly_wh = {hour: wh * factor for hour, wh in hourly_wh.items()}
            plans.append(
                DayPlan(day, "cdc", {h: wh / 1000 for h, wh in hourly_wh.items()})
            )
        elif total_wh is not None:
            start, _ = local_day_bounds(day, tz)
            plans.append(DayPlan(day, "daily", {start: total_wh / 1000}))
        elif (today - day).days <= max_wait_days:
            break
        day += timedelta(days=1)
    return plans


def date_chunks(first: date, end_exclusive: date, size: int) -> list[tuple[date, date]]:
    """Split [first, end_exclusive) into chunks of at most `size` days."""
    chunks: list[tuple[date, date]] = []
    cursor = first
    while cursor < end_exclusive:
        stop = min(cursor + timedelta(days=size), end_exclusive)
        chunks.append((cursor, stop))
        cursor = stop
    return chunks
