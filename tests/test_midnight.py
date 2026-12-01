"""Tests for timeslots that end at 00:00 (the end of the day)."""

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.scheduler import const
from custom_components.scheduler.switch import ScheduleEntity
from custom_components.scheduler.timer import TimerHandler
import pytest
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed_exact,
)

from homeassistant.const import ATTR_NAME, CONF_CONDITIONS, STATE_ON
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
import homeassistant.util.dt as dt_util


def slot(start, stop):
    """Return a timeslot with one action."""
    return {
        const.ATTR_START: start,
        const.ATTR_STOP: stop,
        CONF_CONDITIONS: [],
        const.ATTR_CONDITION_TYPE: const.CONDITION_TYPE_AND,
        const.ATTR_TRACK_CONDITIONS: False,
        const.ATTR_ACTIONS: [{"service": "test.turn_on"}],
    }


def local(day, hour, minute, second=0, microsecond=0):
    """Return a local time in the week of Monday 2026-11-30."""
    date = datetime.date(2026, 11, 30) + datetime.timedelta(days=day)
    return datetime.datetime.combine(
        date,
        datetime.time(hour, minute, second, microsecond),
        tzinfo=dt_util.get_default_time_zone(),
    )


MON, TUE = 0, 1


class Setup:
    """Schedules with a real TimerHandler and ScheduleEntity, and the time under test control."""

    def __init__(self, hass, freezer):
        self.hass = hass
        self.freezer = freezer
        self.schedules = {}
        self.entities = {}
        self.log = []

    async def add(
        self, schedule_id, slots, weekdays=None, repeat_type=const.REPEAT_TYPE_REPEAT
    ):
        """Add a schedule and start its timer at the current time."""
        self.schedules[schedule_id] = {
            ATTR_NAME: schedule_id,
            const.ATTR_WEEKDAYS: weekdays or [const.DAY_TYPE_DAILY],
            const.ATTR_START_DATE: None,
            const.ATTR_END_DATE: None,
            const.ATTR_ENABLED: True,
            const.ATTR_TIMESLOTS: slots,
            const.ATTR_REPEAT_TYPE: repeat_type,
        }
        coordinator = SimpleNamespace(
            state="ready",
            time_shutdown=None,
            async_edit_schedule=Mock(side_effect=self.edit),
            async_delete_schedule=Mock(side_effect=lambda _id: self.remove(_id)),
            async_get_tags_for_schedule=Mock(return_value=[]),
        )
        entity = ScheduleEntity(
            coordinator, self.hass, schedule_id, f"switch.{schedule_id}"
        )
        entity.schedule = self.schedules[schedule_id]
        entity._state = STATE_ON
        entity._action_handler = SimpleNamespace(
            async_queue_actions=AsyncMock(), async_empty_queue=AsyncMock()
        )

        def write_state():
            self.log.append((dt_util.utcnow(), schedule_id, entity._current_slot))

        entity.async_write_ha_state = write_state
        async_dispatcher_connect(
            self.hass, const.EVENT_TIMER_UPDATED, entity.async_timer_updated
        )
        async_dispatcher_connect(
            self.hass, const.EVENT_TIMER_FINISHED, entity.async_timer_finished
        )
        async_dispatcher_connect(
            self.hass, const.EVENT_ITEM_UPDATED, entity.async_item_updated
        )
        entity._timer_handler = TimerHandler(self.hass, schedule_id)
        await self.hass.async_block_till_done()
        self.entities[schedule_id] = entity
        return entity

    def edit(self, schedule_id, data):
        """Store a change of a schedule, as the coordinator does."""
        self.schedules[schedule_id] = {**self.schedules[schedule_id], **data}
        async_dispatcher_send(self.hass, const.EVENT_ITEM_UPDATED, schedule_id)

    def remove(self, schedule_id):
        """Remove a schedule entity, as the entity registry does."""
        self.hass.async_create_task(
            self.entities.pop(schedule_id).async_will_remove_from_hass()
        )

    async def move_to(self, time, step=datetime.timedelta(milliseconds=250)):
        """Let the time pass in small steps and run the timers that are due."""
        now = dt_util.as_local(dt_util.utcnow())
        while now < time:
            now = min(now + step, time)
            await self.jump_to(now)

    async def jump_to(self, time):
        """Run all timers that are due at once, as after a blocked event loop."""
        self.freezer.move_to(time)
        async_fire_time_changed_exact(self.hass, time)
        await self.hass.async_block_till_done()

    def slots(self, schedule_id, since):
        """The current_slot at a point in time, followed by each change written after it."""
        result = [(since, None)]
        for time, item, current_slot in self.log:
            if item != schedule_id:
                continue
            if time <= since:
                result[0] = (since, current_slot)
            elif result[-1][1] != current_slot:
                result.append((dt_util.as_local(time), current_slot))
        return result

    def queued(self, schedule_id):
        """The start times of the timeslots whose actions were queued."""
        calls = self.entities[
            schedule_id
        ]._action_handler.async_queue_actions.call_args_list
        return [call.args[0][const.ATTR_START] for call in calls]

    async def unload(self):
        for entity in self.entities.values():
            await entity.async_cancel_timer()
            await entity._timer_handler.async_unload()


@pytest.fixture
async def setup(hass, freezer):
    freezer.move_to(local(MON, 23, 0))
    result = Setup(hass, freezer)
    store = SimpleNamespace(async_get_schedule=lambda _id: result.schedules[_id])
    registry = AsyncMock(return_value=store)
    with patch("custom_components.scheduler.timer.async_get_registry", registry), patch(
        "custom_components.scheduler.switch.async_get_registry", registry
    ):
        yield result
        await result.unload()


async def test_midnight_handover_in_one_schedule(setup):
    """The timeslot ending at 00:00 hands over to the 00:00 timeslot without a gap."""
    entity = await setup.add(
        "one", [slot("00:00:00", "06:00:00"), slot("22:00:00", "00:00:00")]
    )
    assert entity._current_slot == 1
    assert entity._timer_handler._next_trigger == local(TUE, 0, 0)

    since = local(MON, 23, 59, 50)
    await setup.move_to(since)
    await setup.move_to(local(TUE, 0, 2))
    assert setup.slots("one", since) == [(since, 1), (local(TUE, 0, 0), 0)]
    assert setup.queued("one") == ["22:00:00", "00:00:00"]

    # the timer is restarted after the triggered state and keeps the 00:00 timeslot
    await setup.move_to(local(TUE, 0, 1, 1))
    assert entity._current_slot == 0
    assert entity._timer_handler._next_trigger == local(TUE, 6, 0)


async def test_midnight_handover_between_two_schedules(setup):
    """The timeslot of one schedule ends exactly when the 00:00 timeslot of another one starts."""
    await setup.add("mon", [slot("22:00:00", "00:00:00")], weekdays=["mon"])
    await setup.add("tue", [slot("00:00:00", "06:00:00")], weekdays=["tue"])

    since = local(MON, 23, 59, 50)
    await setup.move_to(since)
    await setup.move_to(local(TUE, 0, 2))
    assert setup.slots("mon", since) == [(since, 0), (local(TUE, 0, 0), None)]
    assert setup.slots("tue", since) == [(since, None), (local(TUE, 0, 0), 0)]


async def test_timeslot_ending_at_midnight_stays_on_its_day(setup):
    """A timeslot ending at 00:00 on Monday ends on Tuesday 00:00, not a week later."""
    entity = await setup.add("mon", [slot("22:00:00", "00:00:00")], weekdays=["mon"])
    handler = entity._timer_handler
    assert handler.current_timeslot() == (0, local(TUE, 0, 0))

    await setup.move_to(local(TUE, 0, 0, 1))
    assert entity._current_slot is None
    assert handler.current_timeslot() == (None, None)
    assert handler._next_trigger == local(MON + 7, 22, 0)


async def test_recalculation_in_the_last_second_of_the_day(setup):
    """A recalculation in the last second of the day still finds the running timeslot."""
    entity = await setup.add("one", [slot("22:00:00", "00:00:00")])
    handler = entity._timer_handler
    for time in [local(MON, 23, 59, 59), local(MON, 23, 59, 59, 500000)]:
        setup.freezer.move_to(time)
        assert handler.current_timeslot() == (0, local(TUE, 0, 0))

    setup.freezer.move_to(local(TUE, 0, 0))
    assert handler.current_timeslot() == (None, None)


async def test_whole_day_timeslot(setup):
    """A timeslot from 00:00 to 00:00 runs the whole day and restarts at midnight."""
    entity = await setup.add("day", [slot("00:00:00", "00:00:00")])
    assert entity._current_slot == 0
    assert entity._timer_handler.current_timeslot() == (0, local(TUE, 0, 0))

    since = local(MON, 23, 59, 50)
    await setup.move_to(since)
    await setup.move_to(local(TUE, 0, 2))
    assert setup.slots("day", since) == [(since, 0)]
    assert setup.queued("day") == ["00:00:00", "00:00:00"]


async def test_late_timer_at_midnight(setup):
    """The 00:00 timeslot runs its actions when the timer runs a few seconds late."""
    entity = await setup.add(
        "late",
        [
            slot("00:00:00", "02:00:00"),
            slot("02:00:00", "22:30:00"),
            slot("22:30:00", "00:00:00"),
        ],
    )
    await setup.move_to(local(MON, 23, 59, 58))
    await setup.jump_to(local(TUE, 0, 0, 4, 356000))
    assert entity._current_slot == 0
    assert setup.queued("late") == ["22:30:00", "00:00:00"]


@pytest.mark.parametrize(
    "repeat_type", [const.REPEAT_TYPE_PAUSE, const.REPEAT_TYPE_SINGLE]
)
@pytest.mark.parametrize(
    "slots",
    [
        [slot("00:00:00", "06:00:00"), slot("22:00:00", "00:00:00")],
        [slot("00:00:00", "00:00:00")],
    ],
    ids=["two-timeslots", "whole-day"],
)
async def test_schedule_without_repeat_ends_at_midnight(setup, repeat_type, slots):
    """A schedule that does not repeat ends with its last timeslot and does not start the first one."""
    entity = await setup.add("once", slots, repeat_type=repeat_type)
    started = [slots[-1][const.ATTR_START]]
    await setup.move_to(local(TUE, 0, 2))
    queued = entity._action_handler.async_queue_actions.call_args_list
    assert [call.args[0][const.ATTR_START] for call in queued] == started
    coordinator = entity.coordinator
    if repeat_type == const.REPEAT_TYPE_PAUSE:
        coordinator.async_edit_schedule.assert_called_once_with(
            "once", {const.ATTR_ENABLED: False}
        )
        assert entity.schedule[const.ATTR_ENABLED] is False
        coordinator.async_delete_schedule.assert_not_called()
    else:
        coordinator.async_delete_schedule.assert_called_once_with("once")
