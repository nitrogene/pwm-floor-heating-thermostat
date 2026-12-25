"""Tests for P0 hardware protection fixes (short-cycle guard, control lock, unload cutoff, fault latch)."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_NAME

from custom_components.pwm_floor_heating_thermostat.climate import (
    PwmFloorHeatingThermostat,
)
from custom_components.pwm_floor_heating_thermostat.const import (
    ATTR_FAULT_LATCHED,
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_OUTDOOR_SENSOR,
    CONF_POWER_WATTS,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    CONF_WEATHER_ENTITY,
    DECISION_ACTUATOR_FAULT,
    DECISION_OFF,
    DECISION_THERMAL_RUNAWAY,
    DOMAIN,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
    MAX_CONSECUTIVE_ACTUATOR_FAILURES,
)


def _make_config(dry_run: bool = False) -> dict:
    return {
        CONF_NAME: "P0 Safety Thermostat",
        CONF_TARGET_SENSOR: "sensor.room_temp",
        CONF_OUTDOOR_SENSOR: "sensor.ext_temp",
        CONF_HEATER: "switch.compressor_relay",
        CONF_WEATHER_ENTITY: "weather.home",
        CONF_HEAT_LOSS: 140.0,
        CONF_POWER_WATTS: 6500.0,
        CONF_THERMAL_CAPACITY: 8.5,
        CONF_DEAD_TIME: 2.0,
        CONF_DRY_RUN: dry_run,
    }


def _make_hass() -> MagicMock:
    hass = MagicMock()
    hass.data = {DOMAIN: {}}
    hass.is_stopping = False
    hass.states.get.return_value = None
    hass.services.async_call = AsyncMock()
    hass.async_create_task = MagicMock(side_effect=lambda coro: asyncio.create_task(coro))
    return hass


def test_p0_1_early_external_cutoff_blocks_restart_for_full_min_off():
    """Relay turning OFF 60s after start must enforce 15-min WAITING_MIN_OFF and keep cycle counted."""
    async def _test():
        hass = _make_hass()
        t0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)
        t = PwmFloorHeatingThermostat(hass, _make_config(dry_run=False))
        t._hvac_mode = HVACMode.HEAT
        t._fsm_state = FSM_RUNNING_MIN_LOCK
        t._cycle_start_time = t0
        t._last_state_change = t0
        t._cycles_today = 1

        off_state = MagicMock()
        off_state.state = "off"
        hass.states.get.return_value = off_state

        # Relay drops OFF 60 seconds after start
        t_60s = t0 + timedelta(seconds=60)
        with patch("homeassistant.util.dt.utcnow", return_value=t_60s):
            reconciled = t._reconcile_rejected_or_stopped_heater(t_60s, force=True)
            assert reconciled is True
            assert t._fsm_state == FSM_WAITING_MIN_OFF
            assert t._cycles_today == 1
            assert t._last_state_change == t_60s

        # Attempt to restart 10 minutes later (< 15-min min_off) -> MUST be blocked
        t_10m = t_60s + timedelta(minutes=10)
        with patch("homeassistant.util.dt.utcnow", return_value=t_10m):
            await t._async_start_heating_safe()
            assert t._fsm_state == FSM_WAITING_MIN_OFF
            hass.services.async_call.assert_not_called()

        # After full 15 minutes -> allowed to start again
        t_16m = t_60s + timedelta(minutes=16)
        with patch("homeassistant.util.dt.utcnow", return_value=t_16m):
            t._fsm_state = FSM_IDLE
            await t._async_start_heating_safe()
            assert t._fsm_state == FSM_RUNNING_MIN_LOCK
            hass.services.async_call.assert_awaited_once_with(
                "switch", "turn_on", {"entity_id": "switch.compressor_relay"}, blocking=False
            )

    asyncio.run(_test())


def test_p0_1_consecutive_early_cutoffs_latch_actuator_fault():
    """Repeated early cutoffs must latch DECISION_ACTUATOR_FAULT until OFF -> HEAT acknowledgement."""
    async def _test():
        hass = _make_hass()
        t0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)
        t = PwmFloorHeatingThermostat(hass, _make_config(dry_run=False))
        t._hvac_mode = HVACMode.HEAT
        t._cur_temp = 17.0
        t._target_temp = 20.0
        t._outdoor_temp = 2.0
        t._cur_temp_ts = t0

        off_state = MagicMock()
        off_state.state = "off"
        hass.states.get.return_value = off_state

        for i in range(MAX_CONSECUTIVE_ACTUATOR_FAILURES):
            ts_start = t0 + timedelta(minutes=30 * i)
            ts_drop = ts_start + timedelta(seconds=45)
            t._fsm_state = FSM_RUNNING_MIN_LOCK
            t._cycle_start_time = ts_start
            t._last_state_change = ts_start
            t._cycles_today += 1
            t._reconcile_rejected_or_stopped_heater(ts_drop, force=True)

        assert t._fault_latched == DECISION_ACTUATOR_FAULT
        assert t._decision_key == DECISION_ACTUATOR_FAULT
        assert t.extra_state_attributes[ATTR_FAULT_LATCHED] == DECISION_ACTUATOR_FAULT

        # Even well past min_off, control loop must NOT start heating
        t_later = t0 + timedelta(hours=3)
        t._cur_temp_ts = t_later
        with patch("homeassistant.util.dt.utcnow", return_value=t_later):
            await t._async_control_heating(now=t_later)
            assert t._decision_key == DECISION_ACTUATOR_FAULT
            hass.services.async_call.assert_not_called()

        # Acknowledge via OFF -> HEAT clears the latch
        t.async_write_ha_state = MagicMock()
        await t.async_set_hvac_mode(HVACMode.OFF)
        assert t._fault_latched is None
        assert t._consecutive_actuator_failures == 0

    asyncio.run(_test())


def test_p0_2_control_lock_prevents_turn_on_when_off_requested_during_await():
    """Concurrent HVACMode.OFF during a slow weather await must prevent any turn_on call."""
    async def _test():
        hass = _make_hass()
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
        t = PwmFloorHeatingThermostat(hass, _make_config(dry_run=False))
        t._hvac_mode = HVACMode.HEAT
        t._cur_temp = 17.0  # Emergency deficit -> would heat if still in HEAT mode
        t._target_temp = 20.0
        t._outdoor_temp = 0.0
        t._cur_temp_ts = t0
        t._last_state_change = t0 - timedelta(hours=2)
        t._fsm_state = FSM_IDLE
        t.async_write_ha_state = MagicMock()

        weather_started = asyncio.Event()
        release_weather = asyncio.Event()

        async def slow_weather_service(domain, service, data, **kwargs):
            if domain == "weather":
                weather_started.set()
                await release_weather.wait()
                return {"weather.home": {"forecast": []}}
            return None

        weather_state = MagicMock()
        weather_state.state = "cloudy"
        hass.states.get.side_effect = lambda eid: weather_state if eid == "weather.home" else None
        hass.services.has_service = MagicMock(return_value=True)
        hass.services.async_call = AsyncMock(side_effect=slow_weather_service)

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            control_task = asyncio.create_task(t._async_control_heating(now=t0))
            await asyncio.wait_for(weather_started.wait(), timeout=2.0)

            # User switches thermostat OFF while _async_control_heating is awaiting weather
            off_task = asyncio.create_task(t.async_set_hvac_mode(HVACMode.OFF))
            await asyncio.sleep(0.01)
            release_weather.set()

            await asyncio.wait_for(asyncio.gather(control_task, off_task), timeout=2.0)

        assert t._hvac_mode == HVACMode.OFF
        assert t._decision_key == DECISION_OFF
        assert t._fsm_state == FSM_IDLE

        # Verify switch.turn_on was NEVER called
        for call in hass.services.async_call.await_args_list:
            assert not (call.args[0] == "switch" and call.args[1] == "turn_on")

    asyncio.run(_test())


def test_p0_3_unload_turns_off_relay_on_removal_but_preserves_on_reload_and_shutdown():
    """Permanent unload must turn off relay; options reload and HA shutdown must preserve Danfoss cycle."""
    async def _test():
        # 1. Permanent removal / disable -> MUST turn off relay
        hass = _make_hass()
        entry = MagicMock()
        entry.entry_id = "entry_123"
        t = PwmFloorHeatingThermostat(hass, _make_config(dry_run=False), entry=entry)
        t._fsm_state = FSM_RUNNING_MIN_LOCK
        t._async_save_state_now = AsyncMock()

        on_state = MagicMock()
        on_state.state = "on"
        hass.states.get.return_value = on_state

        await t.async_will_remove_from_hass()
        hass.services.async_call.assert_awaited_once_with(
            "switch", "turn_off", {"entity_id": "switch.compressor_relay"}, blocking=False
        )

        # 2. Options reload -> MUST NOT turn off relay
        hass_reload = _make_hass()
        hass_reload.data[DOMAIN]["_reloading_entries"] = {"entry_123"}
        hass_reload.states.get.return_value = on_state
        t_reload = PwmFloorHeatingThermostat(hass_reload, _make_config(dry_run=False), entry=entry)
        t_reload._fsm_state = FSM_RUNNING_MIN_LOCK
        t_reload._async_save_state_now = AsyncMock()

        await t_reload.async_will_remove_from_hass()
        hass_reload.services.async_call.assert_not_called()

        # 3. HA shutdown -> MUST NOT turn off relay
        hass_stop = _make_hass()
        hass_stop.is_stopping = True
        hass_stop.states.get.return_value = on_state
        t_stop = PwmFloorHeatingThermostat(hass_stop, _make_config(dry_run=False), entry=entry)
        t_stop._fsm_state = FSM_RUNNING_MIN_LOCK
        t_stop._async_save_state_now = AsyncMock()

        await t_stop.async_will_remove_from_hass()
        hass_stop.services.async_call.assert_not_called()

    asyncio.run(_test())


def test_p0_4_thermal_runaway_fault_latches_across_restart_until_acknowledged():
    """Thermal runaway must latch persistently and block restarts until OFF -> HEAT."""
    async def _test():
        hass = _make_hass()
        t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
        t = PwmFloorHeatingThermostat(hass, _make_config(dry_run=True))
        t._hvac_mode = HVACMode.HEAT
        t._cur_temp = 18.5
        t._target_temp = 19.0
        t._outdoor_temp = 5.0
        t._temp_projected = 18.8
        t._cur_temp_ts = t0
        t._fsm_state = FSM_RUNNING_NORMAL
        t._derivative_smooth = 1.8
        t._observer_last_update = t0
        t._thermal_runaway_start_time = t0 - timedelta(minutes=35)
        t.async_write_ha_state = MagicMock()

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await t._async_control_heating(now=t0)

        assert t._fault_latched == DECISION_THERMAL_RUNAWAY
        assert t._decision_key == DECISION_THERMAL_RUNAWAY
        assert t._fsm_state == FSM_WAITING_MIN_OFF

        # Persist and restore into a brand new thermostat instance (simulating HA restart)
        persisted = t._build_persisted_state()
        assert persisted["fault_latched"] == DECISION_THERMAL_RUNAWAY

        t2 = PwmFloorHeatingThermostat(hass, _make_config(dry_run=True))
        t2._state_store = MagicMock()
        t2._state_store.async_load = AsyncMock(return_value=persisted)
        t2.async_write_ha_state = MagicMock()
        await t2._async_restore_persisted_store()
        assert t2._fault_latched == DECISION_THERMAL_RUNAWAY

        # Even 2 hours later with cold room (emergency deficit), fault latch blocks heating
        t_later = t0 + timedelta(hours=2)
        t2._hvac_mode = HVACMode.HEAT
        t2._cur_temp = 16.0
        t2._target_temp = 20.0
        t2._cur_temp_ts = t_later
        t2._outdoor_temp = 0.0
        with patch("homeassistant.util.dt.utcnow", return_value=t_later):
            await t2._async_control_heating(now=t_later)
            assert t2._fsm_state == FSM_IDLE
            assert t2._decision_key == DECISION_THERMAL_RUNAWAY

        # Switch OFF -> HEAT acknowledges and clears the fault, allowing heating to resume
        with patch("homeassistant.util.dt.utcnow", return_value=t_later):
            await t2.async_set_hvac_mode(HVACMode.OFF)
            assert t2._fault_latched is None
            await t2.async_set_hvac_mode(HVACMode.HEAT)
            assert t2._fsm_state == FSM_RUNNING_MIN_LOCK

    asyncio.run(_test())
