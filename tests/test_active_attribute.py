"""Tests for the active attribute of schedule entities."""

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from custom_components.scheduler import const
from custom_components.scheduler.actions import ActionHandler, conditions_passed
from custom_components.scheduler.switch import ScheduleEntity
import pytest

from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_NAME,
    ATTR_SERVICE_DATA,
    CONF_SERVICE,
    CONF_CONDITIONS,
    STATE_OFF,
    STATE_ON,
)
import homeassistant.util.dt as dt_util

HOLIDAY = "input_boolean.holiday"
GUESTS = "input_boolean.guests"


def condition(entity_id, value=STATE_ON):
    """Return a condition that requires the entity to have the given state."""
    return {
        ATTR_ENTITY_ID: entity_id,
        const.ATTR_VALUE: value,
        const.ATTR_MATCH_TYPE: const.MATCH_TYPE_EQUAL,
    }


def timeslot(conditions=None, condition_type=const.CONDITION_TYPE_AND, track_conditions=False):
    """Return a timeslot with one action."""
    return {
        const.ATTR_START: "08:00:00",
        const.ATTR_STOP: "16:00:00",
        CONF_CONDITIONS: conditions or [],
        const.ATTR_CONDITION_TYPE: condition_type,
        const.ATTR_TRACK_CONDITIONS: track_conditions,
        const.ATTR_ACTIONS: [
            {
                CONF_SERVICE: "test.turn_on",
                ATTR_ENTITY_ID: "light.test_light",
                ATTR_SERVICE_DATA: {},
            }
        ],
    }


@pytest.fixture
def entities(hass):
    """Set up the entities used by the conditions and actions."""
    hass.states.async_set(HOLIDAY, STATE_ON)
    hass.states.async_set(GUESTS, STATE_OFF)
    hass.states.async_set("light.test_light", STATE_OFF)
    hass.services.async_register("test", "turn_on", AsyncMock())


@pytest.mark.asyncio
async def test_conditions_passed(hass, entities):
    """Conditions are combined with the condition type of the timeslot."""
    assert conditions_passed(hass, [], const.CONDITION_TYPE_AND)
    both = [condition(HOLIDAY), condition(GUESTS)]
    assert not conditions_passed(hass, both, const.CONDITION_TYPE_AND)
    assert conditions_passed(hass, both, const.CONDITION_TYPE_OR)
    assert conditions_passed(hass, [condition(GUESTS, STATE_OFF)], const.CONDITION_TYPE_AND)

    # an unavailable condition entity counts as not met
    hass.states.async_set(HOLIDAY, "unavailable")
    assert not conditions_passed(hass, [condition(HOLIDAY)], const.CONDITION_TYPE_AND)


@pytest.mark.asyncio
async def test_condition_change_is_reported_with_track_conditions(hass, entities):
    """The existing listener of a timeslot with track_conditions reports condition changes."""
    changed = Mock()
    handler = ActionHandler(hass, "schedule-id", changed)
    await handler.async_queue_actions(
        timeslot([condition(HOLIDAY)], track_conditions=True), "Heating", "switch.schedule_1"
    )
    await hass.async_block_till_done()
    changed.assert_not_called()

    hass.states.async_set(HOLIDAY, STATE_OFF)
    await hass.async_block_till_done()
    assert changed.call_count == 1

    # attribute-only updates and changes of the action entity are not reported
    hass.states.async_set(HOLIDAY, STATE_OFF, {"friendly_name": "Holiday"})
    hass.states.async_set("light.test_light", STATE_ON)
    await hass.async_block_till_done()
    assert changed.call_count == 1

    await handler.async_empty_queue()


@pytest.mark.asyncio
async def test_condition_change_is_not_reported_without_track_conditions(hass, entities):
    """Without track_conditions the result from the start of the timeslot is kept."""
    changed = Mock()
    handler = ActionHandler(hass, "schedule-id", changed)
    await handler.async_queue_actions(
        timeslot([condition(HOLIDAY)]), "Heating", "switch.schedule_1"
    )
    await hass.async_block_till_done()

    hass.states.async_set(HOLIDAY, STATE_OFF)
    await hass.async_block_till_done()
    changed.assert_not_called()

    await handler.async_empty_queue()


def create_entity(hass, slots, enabled=True):
    """Create a schedule entity with mocked timer and action handlers."""
    coordinator = SimpleNamespace(state=const.STATE_INIT, time_shutdown=None)
    entity = ScheduleEntity(coordinator, hass, "abc123", "switch.schedule_abc123")
    entity.schedule = {
        ATTR_NAME: "Heating",
        const.ATTR_WEEKDAYS: ["daily"],
        const.ATTR_ENABLED: enabled,
        const.ATTR_TIMESLOTS: slots,
        const.ATTR_REPEAT_TYPE: const.REPEAT_TYPE_REPEAT,
        const.ATTR_END_DATE: None,
    }
    entity._state = STATE_ON if enabled else STATE_OFF
    entity._timer_handler = SimpleNamespace(
        slot_queue=[0],
        timestamps=[dt_util.utcnow() + datetime.timedelta(hours=1)],
        current_slot=None,
        _next_trigger=dt_util.as_local(dt_util.utcnow()) + datetime.timedelta(hours=1),
    )
    entity._action_handler = SimpleNamespace(
        async_queue_actions=AsyncMock(), async_empty_queue=AsyncMock()
    )
    entity.async_write_ha_state = Mock()
    return entity


async def enter_slot(entity, slot):
    """Let the timer report that a timeslot is running."""
    entity._timer_handler.current_slot = slot
    await entity.async_timer_updated(entity.schedule_id)


@pytest.mark.asyncio
async def test_active_follows_current_slot_and_conditions(hass, entities):
    """active = enabled and current_slot is set and the conditions are met."""
    entity = create_entity(hass, [timeslot([condition(HOLIDAY)]), timeslot([condition(GUESTS)])])
    assert entity.state_attributes["active"] is False

    await enter_slot(entity, 0)
    assert entity.state_attributes["current_slot"] == 0
    assert entity.state_attributes["active"] is True

    # the next timeslot has conditions that are not met
    await enter_slot(entity, 1)
    assert entity.state_attributes["active"] is False

    # outside a timeslot
    await enter_slot(entity, None)
    assert entity.state_attributes["active"] is False

    # a timeslot without conditions
    entity.schedule[const.ATTR_TIMESLOTS][0][CONF_CONDITIONS] = []
    await enter_slot(entity, 0)
    assert entity.active is True

    # a disabled schedule is never active
    entity.schedule[const.ATTR_ENABLED] = False
    assert entity.active is False


@pytest.mark.asyncio
async def test_active_is_evaluated_when_timeslot_starts(hass, entities):
    """The timer reaching a timeslot evaluates its conditions."""
    entity = create_entity(hass, [timeslot([condition(HOLIDAY)])])
    entity._init = False
    entity._timer_handler.current_slot = 0
    await entity.async_timer_finished(entity.schedule_id)
    await entity.async_cancel_timer()
    assert entity.active is True


@pytest.mark.asyncio
async def test_active_keeps_result_without_track_conditions(hass, entities):
    """Without track_conditions, active keeps the result from the start of the timeslot."""
    entity = create_entity(hass, [timeslot([condition(HOLIDAY)])])
    await enter_slot(entity, 0)
    assert entity.active is True

    hass.states.async_set(HOLIDAY, STATE_OFF)
    entity._async_conditions_changed()
    # the timer is updated again while the timeslot is still running
    await enter_slot(entity, 0)
    assert entity.active is True

    # re-evaluated when the schedule is edited or enabled, or after a restart
    entity._init = True
    await enter_slot(entity, 0)
    assert entity.active is False


@pytest.mark.asyncio
async def test_active_follows_conditions_with_track_conditions(hass, entities):
    """With track_conditions, a change of a condition entity updates active."""
    entity = create_entity(hass, [timeslot([condition(HOLIDAY)], track_conditions=True)])
    await enter_slot(entity, 0)
    entity.async_write_ha_state.reset_mock()

    hass.states.async_set(HOLIDAY, STATE_OFF)
    entity._async_conditions_changed()
    assert entity.active is False
    entity.async_write_ha_state.assert_called_once()

    # no state update if the result did not change
    hass.states.async_set(HOLIDAY, "unavailable")
    entity._async_conditions_changed()
    assert entity.active is False
    entity.async_write_ha_state.assert_called_once()

    hass.states.async_set(HOLIDAY, STATE_ON)
    entity._async_conditions_changed()
    assert entity.active is True
    assert entity.async_write_ha_state.call_count == 2
