"""Real Home Assistant integration tests using pytest-homeassistant-custom-component (no MagicMock HA)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pwm_floor_heating_thermostat import async_reload_entry
from custom_components.pwm_floor_heating_thermostat.const import (
    ATTR_FAULT_LATCHED,
    CONF_CONTROL_STRATEGY,
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_OUTDOOR_SENSOR,
    CONF_POWER_WATTS,
    CONF_SHADOW_STRATEGY_ENABLED,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    CONF_WEATHER_ENTITY,
    DECISION_THERMAL_RUNAWAY,
    DOMAIN,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
    STRATEGY_HEURISTIC,
    STRATEGY_MPC,
)
from custom_components.pwm_floor_heating_thermostat.environment import (
    find_next_schedule_transition,
    parse_schedule_blocks,
)


def _base_entry_data(dry_run: bool = False) -> dict:
    return {
        CONF_NAME: "Salon PAC",
        CONF_TARGET_SENSOR: "sensor.salon_temp",
        CONF_OUTDOOR_SENSOR: "sensor.ext_temp",
        CONF_HEATER: "switch.salon_pac_relay",
        CONF_WEATHER_ENTITY: "weather.home",
        CONF_HEAT_LOSS: 140.0,
        CONF_POWER_WATTS: 6500.0,
        CONF_THERMAL_CAPACITY: 8.5,
        CONF_DEAD_TIME: 2.0,
        CONF_DRY_RUN: dry_run,
    }


def _seed_entities(hass: HomeAssistant, room_temp: str = "19.0", relay: str = "off") -> None:
    hass.states.async_set("sensor.salon_temp", room_temp)
    hass.states.async_set("sensor.ext_temp", "2.0")
    hass.states.async_set("switch.salon_pac_relay", relay)
    hass.states.async_set("weather.home", "cloudy")


async def _register_switch_services(hass: HomeAssistant) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def _handle_on(call: ServiceCall) -> None:
        eid = call.data["entity_id"]
        calls.append(("turn_on", eid))
        hass.states.async_set(eid, "on")

    async def _handle_off(call: ServiceCall) -> None:
        eid = call.data["entity_id"]
        calls.append(("turn_off", eid))
        hass.states.async_set(eid, "off")

    hass.services.async_register("switch", "turn_on", _handle_on)
    hass.services.async_register("switch", "turn_off", _handle_off)
    return calls


@pytest.mark.asyncio
async def test_integration_external_relay_cutoff_enforces_waiting_min_off(hass: HomeAssistant):
    """Real HA state event turning relay OFF mid-cycle enforces WAITING_MIN_OFF and keeps cycle."""
    _seed_entities(hass, room_temp="19.0", relay="on")
    await _register_switch_services(hass)

    entry = MockConfigEntry(domain=DOMAIN, title="Salon PAC", data=_base_entry_data(dry_run=False))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    thermostat = hass.data[DOMAIN][entry.entry_id].thermostat
    assert thermostat is not None

    # Simulate an active cycle started 60s ago
    now = dt_util.utcnow()
    thermostat._fsm_state = FSM_RUNNING_MIN_LOCK
    thermostat._cycle_start_time = now - timedelta(seconds=60)
    thermostat._last_state_change = now - timedelta(seconds=60)
    thermostat._cycles_today = 1

    # Physical relay drops OFF externally -> real HA event listener fires
    hass.states.async_set("switch.salon_pac_relay", "off")
    await hass.async_block_till_done()

    assert thermostat._fsm_state == FSM_WAITING_MIN_OFF
    assert thermostat._cycles_today == 1
    assert thermostat._consecutive_actuator_failures == 1

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_integration_off_during_slow_weather_service_prevents_turn_on(hass: HomeAssistant):
    """Real concurrent climate.set_hvac_mode(off) during a slow weather.get_forecasts prevents turn_on."""
    _seed_entities(hass, room_temp="19.5", relay="off")
    switch_calls = await _register_switch_services(hass)

    entry = MockConfigEntry(domain=DOMAIN, title="Salon PAC", data=_base_entry_data(dry_run=False))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    weather_started = asyncio.Event()
    release_weather = asyncio.Event()

    async def _slow_weather(call: ServiceCall) -> dict:
        weather_started.set()
        await release_weather.wait()
        return {"weather.home": {"forecast": []}}

    hass.services.async_register(
        "weather",
        "get_forecasts",
        _slow_weather,
        supports_response=SupportsResponse.ONLY,
    )

    thermostat = hass.data[DOMAIN][entry.entry_id].thermostat
    thermostat._cur_temp = 16.5
    thermostat._target_temp = 20.0
    thermostat._cur_temp_ts = dt_util.utcnow()
    thermostat._weather_forecast_cache_ts = None

    control_task = hass.async_create_task(thermostat._async_control_heating())
    await asyncio.wait_for(weather_started.wait(), timeout=2.0)

    off_task = hass.async_create_task(
        hass.services.async_call(
            CLIMATE_DOMAIN,
            "set_hvac_mode",
            {"entity_id": thermostat.entity_id, "hvac_mode": HVACMode.OFF},
            blocking=True,
        )
    )
    await asyncio.sleep(0.02)
    release_weather.set()
    await asyncio.wait_for(asyncio.gather(control_task, off_task), timeout=2.0)
    await hass.async_block_till_done()

    assert thermostat._hvac_mode == HVACMode.OFF
    assert ("turn_on", "switch.salon_pac_relay") not in switch_calls

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_integration_reload_preserves_relay_but_unload_turns_it_off(hass: HomeAssistant):
    """Options reload preserves active compressor relay; permanent unload turns it OFF."""
    _seed_entities(hass, room_temp="19.0", relay="on")
    switch_calls = await _register_switch_services(hass)

    entry = MockConfigEntry(domain=DOMAIN, title="Salon PAC", data=_base_entry_data(dry_run=False))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    thermostat = hass.data[DOMAIN][entry.entry_id].thermostat
    thermostat._fsm_state = FSM_RUNNING_MIN_LOCK
    thermostat._cycle_start_time = dt_util.utcnow() - timedelta(minutes=10)
    thermostat._last_state_change = thermostat._cycle_start_time

    # 1. Reload via async_reload_entry -> must NOT turn off relay
    await async_reload_entry(hass, entry)
    await hass.async_block_till_done()
    assert ("turn_off", "switch.salon_pac_relay") not in switch_calls

    # 2. Permanent unload -> MUST turn off relay
    thermostat2 = hass.data[DOMAIN][entry.entry_id].thermostat
    assert thermostat2._fsm_state == FSM_RUNNING_MIN_LOCK
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert ("turn_off", "switch.salon_pac_relay") in switch_calls


@pytest.mark.asyncio
async def test_integration_fault_latch_persists_in_real_store_and_clears_on_off_heat(
    hass: HomeAssistant,
):
    """Latched thermal runaway fault survives real Store unload/reload and clears on OFF -> HEAT."""
    _seed_entities(hass, room_temp="19.0", relay="off")
    await _register_switch_services(hass)

    entry = MockConfigEntry(domain=DOMAIN, title="Salon PAC", data=_base_entry_data(dry_run=True))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    thermostat = hass.data[DOMAIN][entry.entry_id].thermostat
    thermostat._fault_latched = DECISION_THERMAL_RUNAWAY
    thermostat._fsm_state = FSM_RUNNING_NORMAL
    await thermostat._async_save_state_now()

    # Unload and re-setup entry (simulating real restart with HA Store)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    restored = hass.data[DOMAIN][entry.entry_id].thermostat
    assert restored._fault_latched == DECISION_THERMAL_RUNAWAY
    assert restored.extra_state_attributes[ATTR_FAULT_LATCHED] == DECISION_THERMAL_RUNAWAY

    # Acknowledge via real climate service OFF -> HEAT
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        "set_hvac_mode",
        {"entity_id": restored.entity_id, "hvac_mode": HVACMode.OFF},
        blocking=True,
    )
    assert restored._fault_latched is None

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_integration_real_ha_timezone_paris_dst(hass: HomeAssistant):
    """Real Home Assistant timezone (Europe/Paris) resolves spring-forward DST schedule accurately."""
    await hass.config.async_set_time_zone("Europe/Paris")
    blocks = parse_schedule_blocks({"sunday": [{"from": "06:00:00", "to": "22:00:00"}]})

    # 2026-03-29 00:30 UTC (01:30 CET) -> 06:00 CEST is 04:00 UTC
    now_utc = datetime(2026, 3, 29, 0, 30, 0, tzinfo=UTC)
    next_ts, next_temp = find_next_schedule_transition(now_utc, blocks, 20.0, 17.5, 16.0)
    assert next_temp == 20.0
    assert next_ts == datetime(2026, 3, 29, 4, 0, 0, tzinfo=UTC)


@pytest.mark.asyncio
async def test_integration_shadow_strategy_sensor_and_mpc_passive_eval(hass: HomeAssistant):
    """Enabling shadow_strategy_enabled exposes the diagnostic sensor and runs MPC passively."""
    _seed_entities(hass, room_temp="18.7", relay="off")
    await _register_switch_services(hass)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Salon PAC",
        data=_base_entry_data(dry_run=True),
        options={
            CONF_CONTROL_STRATEGY: STRATEGY_HEURISTIC,
            CONF_SHADOW_STRATEGY_ENABLED: True,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    thermostat = hass.data[DOMAIN][entry.entry_id].thermostat
    await thermostat._async_control_heating()
    await hass.async_block_till_done()

    shadow_state = hass.states.get("sensor.salon_pac_shadow_strategy_decision")
    assert shadow_state is not None
    assert shadow_state.attributes.get("shadow_strategy") == STRATEGY_MPC
    assert isinstance(shadow_state.attributes.get("shadow_should_heat"), bool)
    assert isinstance(shadow_state.attributes.get("agrees_with_active"), bool)
    assert "[MPC]" in (shadow_state.attributes.get("shadow_decision_reason") or "")

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

