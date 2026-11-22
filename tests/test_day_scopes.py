"""Tests for day scopes that depend on whether the following day is a workday."""

import datetime
from types import SimpleNamespace

from custom_components.scheduler import const
from custom_components.scheduler.timer import TimerHandler
import pytest
import voluptuous as vol

import homeassistant.util.dt as dt_util

MONDAY = datetime.date(2026, 8, 24)
HOLIDAY = datetime.date(2026, 8, 27)  # Thursday
WEEK = [MONDAY + datetime.timedelta(days=i) for i in range(7)]


def is_workday(date: datetime.date) -> bool:
    """Monday to Friday, except the holiday."""
    return date.weekday() < 5 and date != HOLIDAY


def workday_cache(start: datetime.date, days: int) -> dict:
    dates = [start + datetime.timedelta(days=i) for i in range(days)]
    return {date: is_workday(date) for date in dates}


def make_timer(hass, weekdays, workday_cache):
    """Create a timer handler without loading a schedule from the store."""
    hass.data[const.DOMAIN] = {
        "coordinator": SimpleNamespace(workday_cache=workday_cache)
    }
    timer = TimerHandler.__new__(TimerHandler)
    timer.hass = hass
    timer.id = "schedule-id"
    timer._weekdays = weekdays
    timer._start_date = None
    timer._end_date = None
    return timer


def local_time(date: datetime.date, hour: int) -> datetime.datetime:
    return datetime.datetime.combine(
        date, datetime.time(hour), tzinfo=dt_util.get_default_time_zone()
    )


@pytest.mark.asyncio
async def test_day_scope_with_holiday(hass):
    """A holiday on Thursday makes Wednesday and Friday the last workdays."""
    timer = make_timer(hass, [], workday_cache(MONDAY, 8))

    assert [timer.day_scope(local_time(date, 12)) for date in WEEK] == [
        const.DAY_TYPE_REGULAR_WORKDAY,
        const.DAY_TYPE_REGULAR_WORKDAY,
        const.DAY_TYPE_LAST_WORKDAY,
        const.DAY_TYPE_LAST_DAY_OFF,
        const.DAY_TYPE_LAST_WORKDAY,
        const.DAY_TYPE_REGULAR_DAY_OFF,
        const.DAY_TYPE_LAST_DAY_OFF,
    ]


@pytest.mark.asyncio
async def test_day_scope_without_workday_integration(hass):
    """Without workday statuses, Monday to Friday are workdays."""
    timer = make_timer(hass, [], {})

    assert [timer.day_scope(local_time(date, 12)) for date in WEEK] == [
        const.DAY_TYPE_REGULAR_WORKDAY,
        const.DAY_TYPE_REGULAR_WORKDAY,
        const.DAY_TYPE_REGULAR_WORKDAY,
        const.DAY_TYPE_REGULAR_WORKDAY,
        const.DAY_TYPE_LAST_WORKDAY,
        const.DAY_TYPE_REGULAR_DAY_OFF,
        const.DAY_TYPE_LAST_DAY_OFF,
    ]


@pytest.mark.asyncio
async def test_day_scopes_are_combined_with_or(hass):
    """Selected day scopes and weekdays match if any of them matches."""
    cache = workday_cache(MONDAY, 8)

    timer = make_timer(
        hass,
        [const.DAY_TYPE_REGULAR_WORKDAY, const.DAY_TYPE_LAST_DAY_OFF],
        cache,
    )
    assert [timer.day_in_weekdays(local_time(date, 12)) for date in WEEK] == [
        True,
        True,
        False,
        True,
        False,
        False,
        True,
    ]

    timer = make_timer(hass, ["mon", const.DAY_TYPE_LAST_WORKDAY], cache)
    assert [timer.day_in_weekdays(local_time(date, 12)) for date in WEEK] == [
        True,
        False,
        True,
        False,
        True,
        False,
        False,
    ]


@pytest.mark.asyncio
async def test_last_workday_next_trigger_before_holiday(hass):
    """On Monday, the next last-workday trigger is Wednesday, before the holiday."""
    now = local_time(MONDAY, 10)

    timer = make_timer(hass, [const.DAY_TYPE_LAST_WORKDAY], workday_cache(MONDAY, 10))
    assert timer.calculate_timestamp("20:00:00", now) == local_time(
        datetime.date(2026, 8, 26), 20
    )

    timer = make_timer(hass, [const.DAY_TYPE_LAST_WORKDAY], {})
    assert timer.calculate_timestamp("20:00:00", now) == local_time(
        datetime.date(2026, 8, 28), 20
    )


def test_schema_accepts_day_scopes():
    """The services accept the new values and still reject unknown ones."""
    action = {"service": "light.turn_on", "entity_id": "light.test"}
    timeslots = [{const.ATTR_START: "08:00", const.ATTR_ACTIONS: [action]}]
    data = {
        const.ATTR_WEEKDAYS: const.DAY_TYPES_FOLLOWING_DAY,
        const.ATTR_TIMESLOTS: timeslots,
        const.ATTR_REPEAT_TYPE: "repeat",
    }
    assert (
        const.ADD_SCHEDULE_SCHEMA(data)[const.ATTR_WEEKDAYS]
        == const.DAY_TYPES_FOLLOWING_DAY
    )

    with pytest.raises(vol.Invalid):
        const.ADD_SCHEDULE_SCHEMA({**data, const.ATTR_WEEKDAYS: ["tomorrow"]})
