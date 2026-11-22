"""Tests for exit actions of timeslots."""

import datetime
from unittest.mock import AsyncMock, MagicMock, call, patch

import homeassistant.util.dt as dt_util
import pytest
import voluptuous as vol
from homeassistant.const import ATTR_ENTITY_ID, CONF_CONDITIONS, STATE_OFF, STATE_ON

from custom_components.scheduler import const
from custom_components.scheduler.actions import ActionHandler
from custom_components.scheduler.store import (
    ScheduleStorage,
    parse_schedule_data,
    replace_entity_id,
)
from custom_components.scheduler.switch import ScheduleEntity

SCHEDULE_ID = "abc123"
ENTITY_ID = "switch.schedule_abc123"

TURN_ON = {
    "service": "light.turn_on",
    ATTR_ENTITY_ID: "light.garden",
    "service_data": {},
}
TURN_OFF = {
    "service": "light.turn_off",
    ATTR_ENTITY_ID: "light.garden",
    "service_data": {},
}


def make_timeslot(start, stop, exit_actions=None):
    """Return a timeslot as stored by the component."""
    return {
        const.ATTR_START: start,
        const.ATTR_STOP: stop,
        CONF_CONDITIONS: [],
        const.ATTR_CONDITION_TYPE: None,
        const.ATTR_TRACK_CONDITIONS: False,
        const.ATTR_ACTIONS: [TURN_ON],
        const.ATTR_EXIT_ACTIONS: exit_actions or [],
    }


def make_schedule(timeslots, enabled=True):
    """Return a schedule as stored by the component."""
    return {
        const.ATTR_SCHEDULE_ID: SCHEDULE_ID,
        const.ATTR_WEEKDAYS: [const.DAY_TYPE_DAILY],
        const.ATTR_START_DATE: None,
        const.ATTR_END_DATE: None,
        const.ATTR_TIMESLOTS: timeslots,
        const.ATTR_REPEAT_TYPE: const.REPEAT_TYPE_REPEAT,
        "name": "Garden light",
        const.ATTR_ENABLED: enabled,
    }


# schema


def test_schema_accepts_exit_actions_with_stop_time():
    """Exit actions are valid in a timeslot with a stop time."""
    data = const.TIMESLOT_SCHEMA(
        {
            const.ATTR_START: "17:00:00",
            const.ATTR_STOP: "22:00:00",
            const.ATTR_ACTIONS: [{"service": "light.turn_on"}],
            const.ATTR_EXIT_ACTIONS: [{"service": "light.turn_off"}],
        }
    )
    assert data[const.ATTR_EXIT_ACTIONS] == [{"service": "light.turn_off"}]


def test_schema_rejects_exit_actions_without_stop_time():
    """A timeslot without a stop time cannot have exit actions."""
    with pytest.raises(vol.Invalid):
        const.TIMESLOT_SCHEMA(
            {
                const.ATTR_START: "17:00:00",
                const.ATTR_ACTIONS: [{"service": "light.turn_on"}],
                const.ATTR_EXIT_ACTIONS: [{"service": "light.turn_off"}],
            }
        )


def test_schema_accepts_empty_exit_actions_without_stop_time():
    """An empty list is the same as no exit actions."""
    const.TIMESLOT_SCHEMA(
        {
            const.ATTR_START: "17:00:00",
            const.ATTR_ACTIONS: [{"service": "light.turn_on"}],
            const.ATTR_EXIT_ACTIONS: [],
        }
    )


# storage


def test_storage_saves_exit_actions_only_when_used(hass):
    """Timeslots without exit actions are saved in the existing format."""
    storage = ScheduleStorage(hass)
    entry = storage.async_create_schedule(
        {
            const.ATTR_WEEKDAYS: [const.DAY_TYPE_DAILY],
            const.ATTR_START_DATE: None,
            const.ATTR_END_DATE: None,
            const.ATTR_REPEAT_TYPE: const.REPEAT_TYPE_REPEAT,
            const.ATTR_TIMESLOTS: [
                {
                    const.ATTR_START: "08:00:00",
                    const.ATTR_STOP: "09:00:00",
                    const.ATTR_ACTIONS: [TURN_ON],
                },
                {
                    const.ATTR_START: "17:00:00",
                    const.ATTR_STOP: "22:00:00",
                    const.ATTR_ACTIONS: [TURN_ON],
                    const.ATTR_EXIT_ACTIONS: [TURN_OFF],
                },
            ],
        }
    )

    saved = storage._data_to_save()["schedules"][0][const.ATTR_TIMESLOTS]
    assert const.ATTR_EXIT_ACTIONS not in saved[0]
    assert saved[1][const.ATTR_EXIT_ACTIONS] == [TURN_OFF]

    loaded = storage.async_get_schedule(entry.schedule_id)[const.ATTR_TIMESLOTS]
    assert loaded[0][const.ATTR_EXIT_ACTIONS] == []
    assert loaded[1][const.ATTR_EXIT_ACTIONS] == [TURN_OFF]


def test_parse_schedule_data_without_exit_actions():
    """Stored data from older versions has no exit actions."""
    data = parse_schedule_data(
        {
            const.ATTR_TIMESLOTS: [
                {
                    const.ATTR_START: "08:00:00",
                    const.ATTR_STOP: "09:00:00",
                    const.ATTR_ACTIONS: [TURN_ON],
                }
            ]
        }
    )
    assert data[const.ATTR_TIMESLOTS][0].exit_actions == []


def test_replace_entity_id_includes_exit_actions():
    """Renaming an entity also updates the exit actions."""
    timeslots = [make_timeslot("17:00:00", "22:00:00", [dict(TURN_OFF)])]
    timeslots[0][const.ATTR_ACTIONS] = [
        {"service": "switch.turn_on", ATTR_ENTITY_ID: "switch.pump"}
    ]

    assert replace_entity_id(timeslots, "light.garden", "light.backyard")
    assert timeslots[0][const.ATTR_EXIT_ACTIONS][0][ATTR_ENTITY_ID] == "light.backyard"


# action queue


def queue_data(conditions=None):
    """Return timeslot data for the action handler."""
    return {
        const.ATTR_START: "17:00:00",
        CONF_CONDITIONS: conditions or [],
        const.ATTR_CONDITION_TYPE: const.CONDITION_TYPE_AND,
        const.ATTR_TRACK_CONDITIONS: False,
        const.ATTR_ACTIONS: [TURN_ON],
    }


SOMEONE_HOME = {
    ATTR_ENTITY_ID: "binary_sensor.someone_home",
    const.ATTR_VALUE: "on",
    const.ATTR_MATCH_TYPE: const.MATCH_TYPE_EQUAL,
}


@pytest.fixture
def light_calls(hass):
    """Record calls of light.turn_on."""
    calls = []

    async def record_service(service_call):
        calls.append(service_call)

    hass.services.async_register("light", "turn_on", record_service)
    hass.states.async_set("light.garden", "off")
    return calls


@pytest.mark.asyncio
async def test_release_is_reported_when_conditions_pass(hass, light_calls):
    """The callback is called when the actions are released."""
    hass.states.async_set("binary_sensor.someone_home", "on")
    released = MagicMock()

    handler = ActionHandler(hass, SCHEDULE_ID)
    await handler.async_queue_actions(
        queue_data([SOMEONE_HOME]), "Garden light", ENTITY_ID, on_released=released
    )
    await hass.async_block_till_done()

    assert len(light_calls) == 1
    released.assert_called()


@pytest.mark.asyncio
async def test_release_is_not_reported_when_conditions_fail(hass, light_calls):
    """The callback is not called when the conditions fail."""
    hass.states.async_set("binary_sensor.someone_home", "off")
    released = MagicMock()

    handler = ActionHandler(hass, SCHEDULE_ID)
    await handler.async_queue_actions(
        queue_data([SOMEONE_HOME]), "Garden light", ENTITY_ID, on_released=released
    )
    await hass.async_block_till_done()

    assert light_calls == []
    released.assert_not_called()


@pytest.mark.asyncio
async def test_release_after_restart_uses_conditions_at_startup(hass, light_calls):
    """When the timeslot already ran before a restart, the current conditions count."""
    hass.states.async_set("binary_sensor.someone_home", "on")
    released = MagicMock()

    handler = ActionHandler(hass, SCHEDULE_ID)
    await handler.async_queue_actions(
        queue_data([SOMEONE_HOME]),
        "Garden light",
        ENTITY_ID,
        skip_initial_execution=True,
        on_released=released,
    )
    await hass.async_block_till_done()

    assert light_calls == []
    released.assert_called()


# schedule entity


@pytest.fixture
def entity(hass):
    """Return a schedule entity with mocked timer and action handlers."""
    coordinator = MagicMock()
    coordinator.async_get_tags_for_schedule.return_value = []
    entity = ScheduleEntity(coordinator, hass, SCHEDULE_ID, ENTITY_ID)
    entity.schedule = make_schedule(
        [
            make_timeslot("17:00:00", "22:00:00", [TURN_OFF]),
            make_timeslot("22:00:00", "23:00:00"),
        ]
    )
    entity._state = STATE_ON
    entity._action_handler = AsyncMock()
    entity._timer_handler = MagicMock()
    entity._timer_handler.slot_queue = [0]
    entity._timer_handler.timestamps = [dt_util.now() + datetime.timedelta(hours=1)]
    entity._timer_handler._next_trigger = dt_util.now() + datetime.timedelta(hours=1)
    entity._init = False
    entity.async_write_ha_state = MagicMock()
    yield entity
    if entity._timer:
        entity._timer()


EXIT_CALL = call(
    {
        CONF_CONDITIONS: [],
        const.ATTR_CONDITION_TYPE: None,
        const.ATTR_TRACK_CONDITIONS: False,
        const.ATTR_ACTIONS: [TURN_OFF],
    },
    "Garden light",
    ENTITY_ID,
    source="end of timeslot at 22:00:00",
)


async def end_timeslot(entity, slot=0):
    """Let the timer leave a timeslot."""
    entity._current_slot = slot
    entity._timer_handler.current_slot = None
    await entity.async_timer_updated(SCHEDULE_ID)


@pytest.mark.asyncio
async def test_exit_actions_run_at_end_of_released_timeslot(entity):
    """Exit actions run when a timeslot whose actions were released ends."""
    entity.async_track_release(0)()

    await end_timeslot(entity)

    assert entity._action_handler.async_queue_actions.await_args_list == [EXIT_CALL]


@pytest.mark.asyncio
async def test_exit_actions_skipped_when_actions_were_not_released(entity):
    """Exit actions do not run when the conditions did not let the actions run."""
    entity.async_track_release(0)

    await end_timeslot(entity)

    entity._action_handler.async_queue_actions.assert_not_awaited()


@pytest.mark.asyncio
async def test_exit_actions_skipped_when_schedule_is_disabled(entity):
    """A disabled schedule runs no exit actions."""
    entity.async_track_release(0)()
    entity._state = STATE_OFF

    await end_timeslot(entity)

    entity._action_handler.async_queue_actions.assert_not_awaited()


@pytest.mark.asyncio
async def test_exit_actions_skipped_after_edit(entity):
    """Editing a schedule during a timeslot does not run its exit actions."""
    entity.async_track_release(0)()
    store = MagicMock()
    store.async_get_schedule.return_value = entity.schedule

    with patch(
        "custom_components.scheduler.switch.async_get_registry",
        AsyncMock(return_value=store),
    ):
        await entity.async_item_updated(SCHEDULE_ID)
    entity._init = False
    await end_timeslot(entity)

    entity._action_handler.async_queue_actions.assert_not_awaited()


@pytest.mark.asyncio
async def test_exit_actions_run_before_adjacent_timeslot(entity):
    """When the next timeslot starts at the stop time, exit actions run first."""
    entity.async_track_release(0)()
    entity._current_slot = 0
    entity._timer_handler.current_slot = 1

    await entity.async_timer_finished(SCHEDULE_ID)

    calls = entity._action_handler.async_queue_actions.await_args_list
    assert calls[0] == EXIT_CALL
    assert calls[1].args[0] == entity.schedule[const.ATTR_TIMESLOTS][1]
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_timeslot_without_exit_actions_runs_nothing_at_end(entity):
    """Timeslots without exit actions behave as before."""
    entity.async_track_release(1)()

    await end_timeslot(entity, slot=1)

    entity._action_handler.async_queue_actions.assert_not_awaited()


def test_attributes_show_exit_actions_when_used(entity):
    """The attributes list the first exit action of each timeslot."""
    assert entity.state_attributes["exit_actions"] == [
        {"service": "light.turn_off"},
        None,
    ]


def test_attributes_unchanged_without_exit_actions(entity):
    """Schedules without exit actions keep their attributes."""
    entity.schedule = make_schedule([make_timeslot("17:00:00", "22:00:00")])

    assert "exit_actions" not in entity.state_attributes
