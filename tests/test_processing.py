"""Tests for the pure processing helpers (no Home Assistant needed)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

_PATH = Path(__file__).parents[1] / "custom_components/enedis_entreprise/processing.py"
_spec = importlib.util.spec_from_file_location("processing", _PATH)
processing = importlib.util.module_from_spec(_spec)
sys.modules["processing"] = processing
_spec.loader.exec_module(processing)

TZ = ZoneInfo("Europe/Paris")


def _curve_payload(day: date, days: int = 1, value: float = 1000, end_stamps: bool = True,
                   fmt: str = "%Y-%m-%d %H:%M:%S", step: str = "PT30M") -> dict:
    points = []
    start = datetime.combine(day, datetime.min.time(), TZ)
    end = datetime.combine(day + timedelta(days=days), datetime.min.time(), TZ)
    cursor = start.astimezone(timezone.utc)
    while cursor < end.astimezone(timezone.utc):
        stamp = cursor + timedelta(minutes=30) if end_stamps else cursor
        local = stamp.astimezone(TZ)
        points.append({"v": str(value), "d": local.strftime(fmt), "p": step, "n": "R"})
        cursor += timedelta(minutes=30)
    return {"idPrm": "50048131947723", "grandeur": [
        {"grandeurMetier": "CONS", "grandeurPhysique": "PA", "unite": "W", "points": points}
    ]}


def test_step_minutes():
    assert processing.parse_step_minutes("PT30M") == 30
    assert processing.parse_step_minutes("PT10M") == 10
    assert processing.parse_step_minutes("PT1H") == 60
    assert processing.parse_step_minutes(None) == 30


def test_daily_values():
    payload = {"grandeur": [{"grandeurMetier": "CONS", "unite": "Wh", "points": [
        {"d": "2026-12-01", "v": "45120"}, {"d": "2026-12-02", "v": "38000"}]}]}
    assert processing.parse_daily_values(payload) == {
        date(2026, 12, 1): 45120.0, date(2026, 12, 2): 38000.0}


def test_load_curve_end_stamps_complete_day():
    day = date(2026, 12, 1)
    points = processing.parse_load_curve(_curve_payload(day), TZ, day)
    assert len(points) == 48
    first = points[0].start.astimezone(TZ)
    assert (first.hour, first.minute) == (0, 0)
    hours = processing.hourly_from_cdc(points, day, TZ)
    assert hours is not None and len(hours) == 24
    # 1000 W during one hour = 1000 Wh
    assert all(abs(v - 1000) < 1e-9 for v in hours.values())


def test_load_curve_start_stamps():
    day = date(2026, 12, 1)
    points = processing.parse_load_curve(_curve_payload(day, end_stamps=False), TZ, day)
    assert points[0].start.astimezone(TZ).hour == 0
    assert processing.hourly_from_cdc(points, day, TZ) is not None


def test_load_curve_iso_with_offset():
    day = date(2026, 12, 1)
    payload = _curve_payload(day, fmt="%Y-%m-%dT%H:%M:%S%z")
    points = processing.parse_load_curve(payload, TZ, day)
    assert len(points) == 48
    assert processing.hourly_from_cdc(points, day, TZ) is not None


def test_dst_days():
    # Spring forward: 23 h, fall back: 25 h.
    for day, expected in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
        points = processing.parse_load_curve(_curve_payload(day), TZ, day)
        hours = processing.hourly_from_cdc(points, day, TZ)
        assert hours is not None, day
        assert len(hours) == expected, (day, len(hours))


def test_incomplete_curve_falls_back_to_daily():
    day = date(2026, 12, 1)
    payload = _curve_payload(day)
    payload["grandeur"][0]["points"] = payload["grandeur"][0]["points"][:40]
    points = processing.parse_load_curve(payload, TZ, day)
    assert processing.hourly_from_cdc(points, day, TZ) is None
    plans = processing.plan_days(day, day, {day: 24000.0}, points, TZ, day + timedelta(days=1), 5)
    assert len(plans) == 1 and plans[0].source == "daily"
    assert list(plans[0].hours.values()) == [24.0]
    start = next(iter(plans[0].hours)).astimezone(TZ)
    assert (start.hour, start.minute) == (0, 0)


def test_plan_scales_curve_to_daily_total():
    day = date(2026, 12, 1)
    points = processing.parse_load_curve(_curve_payload(day), TZ, day)  # 24 kWh
    plans = processing.plan_days(day, day, {day: 30000.0}, points, TZ, day + timedelta(days=1), 5)
    assert plans[0].source == "cdc"
    assert abs(sum(plans[0].hours.values()) - 30.0) < 1e-9


def test_plan_waits_for_recent_missing_day_and_skips_old_gap():
    today = date(2026, 12, 7)
    daily = {date(2026, 11, 20): 1000.0}
    daily.update({date(2026, 11, 22) + timedelta(days=i): 2000.0 for i in range(13)})
    assert max(daily) == date(2026, 12, 4)
    plans = processing.plan_days(date(2026, 11, 20), date(2026, 12, 6), daily, [], TZ, today, 5)
    days = [p.day for p in plans]
    # 11/21 is old -> skipped; 12/05 is recent and missing -> stop there.
    assert date(2026, 11, 21) not in days
    assert days[-1] == date(2026, 12, 4)


def test_max_power():
    payload = {"grandeur": [{"grandeurMetier": "CONS", "unite": "W", "points": [
        {"d": "2026-12-05 18:42:11", "v": "8740"}]}]}
    result = processing.parse_max_power(payload, TZ)
    item = result[date(2026, 12, 5)]
    assert item.watts == 8740 and item.at.hour == 18


def test_chunks():
    chunks = processing.date_chunks(date(2026, 1, 1), date(2026, 1, 16), 7)
    assert chunks == [(date(2026, 1, 1), date(2026, 1, 8)),
                      (date(2026, 1, 8), date(2026, 1, 15)),
                      (date(2026, 1, 15), date(2026, 1, 16))]
