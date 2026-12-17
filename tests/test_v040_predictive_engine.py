"""Comprehensive unit and E2E tests for v0.4.0 unified predictive HC/HP energy-balance engine."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_NAME

from custom_components.pwm_floor_heating_thermostat.climate import (
    PwmFloorHeatingThermostat,
)
from custom_components.pwm_floor_heating_thermostat.config_flow import (
    PwmFloorHeatingConfigFlow,
)
from custom_components.pwm_floor_heating_thermostat.const import (
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_OFF_PEAK_COMFORT_MARGIN,
    CONF_OFF_PEAK_DURATION_HOURS,
    CONF_OFF_PEAK_END_ENTITY,
    CONF_OFF_PEAK_SENSOR,
    CONF_OFF_PEAK_START_ENTITY,
    CONF_OUTDOOR_SENSOR,
    CONF_POWER_WATTS,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    CONF_WEATHER_ENTITY,
    DECISION_ANTICIPATED_DROP,
    DECISION_ENERGY_BALANCE_SATISFIED,
    DECISION_IDLE,
    DECISION_OFF_PEAK_DEFERRED,
    DECISION_OFF_PEAK_PRECHARGE,
    DECISION_OVERSHOOT_CUTOFF,
    DEMAND_CURVE_TIER_KALATA_DERIVATIVE,
    DEMAND_CURVE_TIER_OUTDOOR_PERSISTENCE,
    DEMAND_CURVE_TIER_WEATHER_API,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
)


@pytest.fixture
def base_config():
    """Create a realistic v0.4.0 zone configuration (Chambre-like)."""
    return {
        CONF_NAME: "Thermostat Chambre PWM",
        CONF_TARGET_SENSOR: "sensor.temperature_chambre",
        CONF_OUTDOOR_SENSOR: "sensor.temperature_exterieure_anticipee",
        CONF_WEATHER_ENTITY: "weather.meteo_france",
        CONF_OFF_PEAK_SENSOR: "binary_sensor.heures_creuses_nuit",
        CONF_OFF_PEAK_START_ENTITY: "input_datetime.hc_debut",
        CONF_OFF_PEAK_END_ENTITY: "input_datetime.hc_fin",
        CONF_OFF_PEAK_DURATION_HOURS: 8.0,
        CONF_OFF_PEAK_COMFORT_MARGIN: 0.3,
        CONF_HEATER: "switch.compresseur_chambre",
        CONF_HEAT_LOSS: 8.5,
        CONF_POWER_WATTS: 3250.0,
        CONF_THERMAL_CAPACITY: 0.5,
        CONF_DEAD_TIME: 2.0,
        CONF_DRY_RUN: True,
    }


def _mock_hass_states(state_map: dict[str, tuple[str, dict | None]]):
    """Build a mock hass with states.get backed by a dictionary."""
    hass = MagicMock()

    def _get(entity_id):
        if entity_id not in state_map:
            return None
        val, attrs = state_map[entity_id]
        st = MagicMock()
        st.state = val
        st.attributes = attrs or {}
        return st

    hass.states.get = MagicMock(side_effect=_get)
    hass.services.has_service = MagicMock(return_value=True)
    hass.services.async_call = AsyncMock(return_value={})
    hass.data = {}
    return hass


def test_config_flow_requires_weather_entity():
    """Verify ConfigFlow rejects submission when weather_entity is missing."""

    async def _test():
        flow = PwmFloorHeatingConfigFlow()
        result = await flow.async_step_user(
            user_input={
                CONF_NAME: "Test Zone",
                CONF_TARGET_SENSOR: "sensor.room",
                CONF_OUTDOOR_SENSOR: "sensor.ext",
                CONF_DRY_RUN: True,
            }
        )
        assert result["type"] == "form"
        assert result["errors"][CONF_WEATHER_ENTITY] == "missing_weather_entity"

    asyncio.run(_test())


def test_three_tier_demand_curve_fallback(base_config):
    """Verify strict 3-tier fallback: weather_api -> outdoor_persistence -> kalata_derivative."""

    async def _test():
        t0 = datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC)

        # Tier 1: Weather API hourly forecast
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 6.0}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._cur_temp = 19.0
        thermostat._target_temp = 19.0
        thermostat._outdoor_temp = 8.0

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)

        assert thermostat._demand_curve_tier == DEMAND_CURVE_TIER_WEATHER_API
        assert thermostat._weather_outage_fallback_active is False
        assert thermostat._forecast_outdoor_temp_24h == 6.0
        # 8.5 * (19.0 - 6.0) * 24 / 1000 = 2.652 kWh
        assert thermostat._forecast_energy_need_24h_kwh == 2.65

        # Tier 2: Weather API unavailable & cache empty -> outdoor_sensor persistence
        thermostat._weather_forecast_curve = []
        thermostat._weather_forecast_cache_ts = None
        hass_t2 = _mock_hass_states(
            {
                "weather.meteo_france": ("unavailable", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {}),
            }
        )
        thermostat.hass = hass_t2
        thermostat._outdoor_temp = 9.0
        thermostat._outdoor_history_24h = [
            (t0 - timedelta(hours=3), 9.0),
            (t0 - timedelta(hours=2), 9.0),
            (t0 - timedelta(hours=1), 9.0),
        ]

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)

        assert thermostat._demand_curve_tier == DEMAND_CURVE_TIER_OUTDOOR_PERSISTENCE
        assert thermostat._weather_outage_fallback_active is True
        assert thermostat._forecast_outdoor_temp_24h == 9.0
        # 8.5 * (19.0 - 9.0) * 24 / 1000 = 2.04 kWh
        assert thermostat._forecast_energy_need_24h_kwh == 2.04

        # Tier 3: Outdoor sensor also missing -> Kalata passive cooling derivative
        thermostat._outdoor_temp = None
        thermostat._derivative_smooth = -0.15
        thermostat._observer_last_update = t0

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)

        assert thermostat._demand_curve_tier == DEMAND_CURVE_TIER_KALATA_DERIVATIVE
        assert thermostat._forecast_outdoor_temp_24h is None
        # c_eff = max(0.5, 8.5*15/1000) = 0.5 kWh/K -> 0.5 * 0.15 * 24 = 1.8 kWh
        assert thermostat._forecast_energy_need_24h_kwh == 1.8

    asyncio.run(_test())


def test_end_of_off_peak_scheduling_and_comfort_ceiling(base_config):
    """Verify HC defers charge to end of window, starts on time, and respects +0.3°C ceiling."""

    async def _test():
        # HC window: 21:00 UTC -> 05:00 UTC (8h). Current time: 22:00 UTC (7h before HC end)
        t_early = datetime(2026, 11, 24, 22, 0, 0, tzinfo=UTC)
        t_hc_end = datetime(2026, 11, 25, 5, 0, 0, tzinfo=UTC)

        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": (
                    "on",
                    {"next_end": t_hc_end.isoformat()},
                ),
            }
        )
        forecasts = [
            {"datetime": (t_early + timedelta(hours=i)).isoformat(), "temperature": 6.7}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._outdoor_temp = 7.0

        # Case 1: Room is at 19.3°C (>= target + 0.3°C HC comfort margin) -> must NOT heat!
        thermostat._cur_temp = 19.3
        with patch("homeassistant.util.dt.utcnow", return_value=t_early):
            await thermostat._async_control_heating(now=t_early)
        assert thermostat._decision_key == DECISION_OVERSHOOT_CUTOFF
        assert thermostat._fsm_state == FSM_IDLE

        # Case 2: Room is at 19.0°C at 22:00 UTC, only ~0.77h needed -> deferred to end of HC!
        thermostat._cur_temp = 19.0
        thermostat._filtered_temp = 19.0
        thermostat._temp_projected = 19.0
        with patch("homeassistant.util.dt.utcnow", return_value=t_early):
            await thermostat._async_control_heating(now=t_early)
        assert thermostat._decision_key == DECISION_OFF_PEAK_DEFERRED
        assert thermostat._fsm_state == FSM_IDLE
        assert thermostat._scheduled_off_peak_start_time is not None
        assert thermostat._scheduled_off_peak_start_time > t_early

        # Case 3: Advance to 04:20 UTC (40 min before HC end) -> starts charging!
        t_late = datetime(2026, 11, 25, 4, 20, 0, tzinfo=UTC)
        with patch("homeassistant.util.dt.utcnow", return_value=t_late):
            await thermostat._async_control_heating(now=t_late)
        assert thermostat._decision_key == DECISION_OFF_PEAK_PRECHARGE
        assert thermostat._fsm_state == FSM_RUNNING_MIN_LOCK

    asyncio.run(_test())


def test_slab_in_transit_energy_prevents_back_to_back_overheating(base_config):
    """Verify slab energy in transit stops HC charging once horizon energy is injected."""

    async def _test():
        t0 = datetime(2026, 11, 25, 4, 0, 0, tzinfo=UTC)
        t_hc_end = datetime(2026, 11, 25, 5, 0, 0, tzinfo=UTC)

        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("on", {"next_end": t_hc_end.isoformat()}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 6.7}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 19.0
        thermostat._outdoor_temp = 6.7

        # Simulate compressor already ran 48 minutes (~2.6 kWh injected into slab)
        thermostat._fsm_state = FSM_RUNNING_NORMAL
        thermostat._cycle_start_time = t0 - timedelta(minutes=48)
        thermostat._last_state_change = t0 - timedelta(minutes=48)
        thermostat._last_energy_tick_ts = t0
        thermostat._active_model._slab_energy_pulses = [(t0 - timedelta(minutes=5), 2.8)]

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)

        # Energy in transit (~2.72 kWh) exceeds 24h need (~2.51 kWh) -> stops cleanly!
        assert thermostat._slab_energy_in_transit_kwh > 2.5
        assert thermostat._planned_heating_hours == 0.0
        assert thermostat._decision_key == DECISION_ENERGY_BALANCE_SATISFIED
        assert thermostat._fsm_state != FSM_RUNNING_NORMAL

    asyncio.run(_test())


def test_peak_hour_strict_top_up_skips_when_hc_imminent_or_energy_in_transit(base_config):
    """Verify Peak-hour top-up is skipped if energy is in transit or HC starts soon, and fires otherwise."""

    async def _test():
        t0 = datetime(2026, 11, 25, 14, 0, 0, tzinfo=UTC)
        t_hc_soon = t0 + timedelta(minutes=45)
        t_hc_far = t0 + timedelta(hours=8)

        # 1. HC starts in 45 min (< 0.5 * dead_time = 1h) -> skip peak top-up
        hass_soon = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {"next_start": t_hc_soon.isoformat()}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 5.0}
            for i in range(24)
        ]
        hass_soon.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass_soon, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.6
        thermostat._temp_projected = 18.4
        thermostat._outdoor_temp = 5.0

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._decision_key == DECISION_ENERGY_BALANCE_SATISFIED
        assert thermostat._fsm_state == FSM_IDLE

        # 2. HC is 8h away, no energy in transit -> fires strict Peak top-up
        hass_far = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {"next_start": t_hc_far.isoformat()}),
            }
        )
        hass_far.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )
        thermostat.hass = hass_far

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._decision_key == DECISION_ANTICIPATED_DROP
        assert thermostat._fsm_state == FSM_RUNNING_MIN_LOCK

    asyncio.run(_test())


def test_zero_impact_restart_persistence_store_roundtrip(base_config):
    """Verify Store roundtrip preserves E_transit, outdoor history, weather curve, and post-airing recovery."""

    async def _test():
        t0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("unavailable", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {}),
            }
        )

        t1 = PwmFloorHeatingThermostat(hass, base_config)
        t1._active_model._slab_energy_pulses = [(t0 - timedelta(minutes=30), 2.0)]
        t1._active_model._last_energy_tick_ts = t0 - timedelta(minutes=30)
        t1._last_energy_tick_ts = t0 - timedelta(minutes=30)
        t1._outdoor_history_24h = [
            (t0 - timedelta(hours=2), 7.0),
            (t0 - timedelta(hours=1), 7.5),
            (t0, 8.0),
        ]
        t1._weather_forecast_curve = [
            (t0 + timedelta(hours=i), 6.5) for i in range(12)
        ]
        t1._weather_forecast_cache_ts = t0
        t1._window_open = False
        t1._was_window_open = False
        t1._window_recovery_until = t0 + timedelta(minutes=35)
        t1._active_model._filtered_temp = 19.2
        t1._filtered_temp = 19.2
        t1._temp_history = [(t0 - timedelta(minutes=5), 17.5), (t0, 17.8)]

        persisted = t1._build_persisted_state()

        # Simulate HA restart 10 minutes later during a brief weather API outage
        t_reboot = t0 + timedelta(minutes=10)
        t2 = PwmFloorHeatingThermostat(hass, base_config)
        mock_store = MagicMock()
        mock_store.async_load = AsyncMock(return_value=persisted)
        t2._state_store = mock_store

        with patch("homeassistant.util.dt.utcnow", return_value=t_reboot):
            await t2._async_restore_persisted_store()

            # 1. Slab in-transit energy restored with 10 min downtime accurately subtracted (40 min age, gamma delay 36 min)
            assert len(t2._active_model._slab_energy_pulses) == 1
            assert 1.99 <= t2._slab_energy_in_transit_kwh <= 2.0

            # 2. Outdoor history & weather forecast curve restored
            assert len(t2._outdoor_history_24h) == 3
            assert len(t2._weather_forecast_curve) == 12

            # 3. Post-airing recovery preserved -> room at 17.4°C must NOT trigger emergency_deficit
            assert t2._window_recovery_until == t0 + timedelta(minutes=35)
            t2._cur_temp = 17.4
            t2._target_temp = 19.0
            t2._outdoor_temp = 8.0
            await t2._async_control_heating(now=t_reboot)
            assert t2._demand_curve_tier == DEMAND_CURVE_TIER_WEATHER_API
            assert "Emergency comfort deficit" not in t2._decision_reason

    asyncio.run(_test())


def test_slab_pulse_gamma_horizon_preserved_across_restart(base_config):
    """Verify slab pulses older than 4h within gamma tail (5.2 * theta) survive restart."""

    async def _test():
        hass = MagicMock()
        t_reboot = datetime(2026, 12, 13, 9, 0, 0, tzinfo=UTC)
        t_pulse_5h5 = t_reboot - timedelta(hours=5, minutes=30)

        t1 = PwmFloorHeatingThermostat(hass, base_config)
        t1._effective_dead_time = 2.0
        t1._active_model._effective_dead_time = 2.0
        t1._active_model._slab_energy_pulses = [(t_pulse_5h5, 3.0)]
        persisted = t1._build_persisted_state()

        t2 = PwmFloorHeatingThermostat(hass, base_config)
        t2._effective_dead_time = 2.0
        t2._active_model._effective_dead_time = 2.0
        mock_store = MagicMock()
        mock_store.async_load = AsyncMock(return_value=persisted)
        t2._state_store = mock_store

        with patch("homeassistant.util.dt.utcnow", return_value=t_reboot):
            await t2._async_restore_persisted_store()

        assert len(t2._active_model._slab_energy_pulses) == 1
        assert t2._active_model._compute_slab_power_w(t_reboot) > 0.0

    asyncio.run(_test())


def test_decision_key_resets_to_idle_when_room_stabilizes(base_config):
    """Verify decision_key returns to idle on next tick instead of sticking to energy_balance_satisfied."""

    async def _test():
        t0 = datetime(2026, 11, 25, 11, 0, 0, tzinfo=UTC)
        t_next_hc = datetime(2026, 11, 25, 21, 6, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {"next_start": t_next_hc.isoformat()}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 6.5}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._outdoor_temp = 7.5
        thermostat._active_model._slab_energy_pulses = [(t0, 2.2)]

        # Tick 1: room slightly cold (18.6°C), but covered by E_transit -> energy_balance_satisfied
        thermostat._cur_temp = 18.6
        thermostat._temp_projected = 18.5
        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._decision_key == DECISION_ENERGY_BALANCE_SATISFIED

        # Tick 2: slab has dissipated and room is stable at 19.2°C -> must transition cleanly back to idle!
        t1 = t0 + timedelta(minutes=15)
        thermostat._active_model._slab_energy_pulses = []
        thermostat._active_model._slab_energy_in_transit_kwh = 0.0
        thermostat._slab_energy_in_transit_kwh = 0.0
        thermostat._cur_temp = 19.2
        thermostat._active_model._filtered_temp = 19.2
        thermostat._filtered_temp = 19.2
        thermostat._temp_projected = 19.1
        with patch("homeassistant.util.dt.utcnow", return_value=t1):
            await thermostat._async_control_heating(now=t1)
        assert thermostat._decision_key == DECISION_IDLE
        assert "Idle (stable trajectory" in thermostat._decision_reason

    asyncio.run(_test())


def test_peak_cycle_latch_prevents_energy_balance_abort_and_runs_to_peak_cap(base_config):
    """[M-07] An active Peak-hour anticipated_drop cycle must not be aborted at t+1 min by rising E_transit."""

    async def _test():
        from custom_components.pwm_floor_heating_thermostat.const import (
            DECISION_PEAK_CYCLE_CAP,
            FSM_WAITING_MIN_OFF,
        )

        t0 = datetime(2026, 11, 26, 6, 58, 0, tzinfo=UTC)
        t_next_hc = datetime(2026, 11, 26, 21, 6, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {"next_start": t_next_hc.isoformat()}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 4.0}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.5
        thermostat._temp_projected = 18.3
        thermostat._outdoor_temp = 4.0
        thermostat._peak_max_run_duration = timedelta(minutes=45)

        # Tick 1 (t0): meaningful deficit -> starts anticipated_drop and latches cycle start key
        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._decision_key == DECISION_ANTICIPATED_DROP
        assert thermostat._fsm_state == FSM_RUNNING_MIN_LOCK
        assert thermostat._cycle_start_decision_key == DECISION_ANTICIPATED_DROP

        # Tick 2 (t0 + 1 min): inject large E_transit so net_energy_needed_kwh == 0.0
        # Latch must keep anticipated_drop active instead of flipping to energy_balance_satisfied
        t1 = t0 + timedelta(minutes=1)
        thermostat._active_model._slab_energy_pulses = [(t1, 6.0)]
        with patch("homeassistant.util.dt.utcnow", return_value=t1):
            await thermostat._async_control_heating(now=t1)
        assert thermostat._planned_heating_hours == 0.0
        assert thermostat._decision_key == DECISION_ANTICIPATED_DROP
        assert thermostat._fsm_state == FSM_RUNNING_MIN_LOCK

        # Tick 3 (t0 + 32 min): past Danfoss 30-min lock, still latched -> continues running toward 45-min cap
        t32 = t0 + timedelta(minutes=32)
        thermostat._active_model._slab_energy_pulses = [(t32, 6.0)]
        with patch("homeassistant.util.dt.utcnow", return_value=t32):
            await thermostat._async_control_heating(now=t32)
        assert thermostat._decision_key == DECISION_ANTICIPATED_DROP
        assert thermostat._fsm_state == FSM_RUNNING_NORMAL

        # Tick 4 (t0 + 46 min): peak_max_run_duration (45 min) reached -> stops cleanly and clears latch
        t46 = t0 + timedelta(minutes=46)
        with patch("homeassistant.util.dt.utcnow", return_value=t46):
            await thermostat._async_control_heating(now=t46)
        assert thermostat._decision_key == DECISION_PEAK_CYCLE_CAP
        assert thermostat._fsm_state == FSM_WAITING_MIN_OFF
        assert thermostat._cycle_start_decision_key is None

    asyncio.run(_test())


def test_peak_hour_ignores_negligible_energy_deficit_below_rule_b_threshold(base_config):
    """[M-07] Peak-hour entry requires delta_t_equiv >= rule_b_threshold (no startup on tiny kWh noise)."""

    async def _test():
        t0 = datetime(2026, 11, 26, 14, 0, 0, tzinfo=UTC)
        t_next_hc = datetime(2026, 11, 26, 21, 6, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {"next_start": t_next_hc.isoformat()}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 5.0}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.6
        thermostat._temp_projected = 18.3
        thermostat._outdoor_temp = 5.0
        thermostat._model_error_rms = 0.30  # rule_b_threshold = 0.60°C

        # Set E_transit just 0.02 kWh below horizon need -> net_energy_needed_kwh > 0 but delta_t_equiv << 0.60°C
        c_eff = thermostat._effective_thermal_capacity_kwh_k()
        hourly_loss_kw = thermostat._effective_heat_loss * (19.0 - 5.0) / 1000.0
        horizon_kwh = hourly_loss_kw * 7.1
        room_excess_kwh = c_eff * (18.6 - 19.0)
        e_transit_almost_full = max(0.0, horizon_kwh - room_excess_kwh - 0.02)
        thermostat._active_model._slab_energy_pulses = [(t0, e_transit_almost_full)]

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._decision_key == DECISION_ENERGY_BALANCE_SATISFIED
        assert thermostat._fsm_state == FSM_IDLE

    asyncio.run(_test())


def test_off_peak_cycle_not_latched_into_peak_when_balance_met(base_config):
    """[M-07] A cycle started by off_peak_precharge must not stay latched into Peak hours once balance is met."""

    async def _test():
        from custom_components.pwm_floor_heating_thermostat.const import (
            DECISION_OFF_PEAK_PRECHARGE,
            FSM_WAITING_MIN_OFF,
        )

        t0 = datetime(2026, 11, 26, 5, 6, 0, tzinfo=UTC)
        t_next_hc = datetime(2026, 11, 26, 21, 6, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {"next_start": t_next_hc.isoformat()}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 5.0}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.6
        thermostat._temp_projected = 18.5
        thermostat._outdoor_temp = 5.0
        # Simulate HC precharge cycle already past 30-min lock with full slab energy in transit
        thermostat._fsm_state = FSM_RUNNING_NORMAL
        thermostat._cycle_start_time = t0 - timedelta(minutes=45)
        thermostat._last_state_change = t0 - timedelta(minutes=45)
        thermostat._cycle_start_decision_key = DECISION_OFF_PEAK_PRECHARGE
        thermostat._active_model._slab_energy_pulses = [(t0, 6.0)]

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._decision_key == DECISION_ENERGY_BALANCE_SATISFIED
        assert thermostat._fsm_state == FSM_WAITING_MIN_OFF
        assert thermostat._cycle_start_decision_key is None

    asyncio.run(_test())


def test_non_circular_24h_energy_balance_heat_loss_calibration(base_config):
    """[v0.4.3] Rolling 24h energy-balance calibration measures true H (W/K) independent of initial H."""

    async def _test():
        t0 = datetime(2026, 11, 27, 8, 0, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 4.7}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        cfg = dict(base_config)
        cfg["heat_loss_wk"] = 13.1  # Intentionally underestimated initial H
        cfg["power_watts"] = 6500.0
        cfg["auto_calibrate_heat_loss"] = False

        thermostat = PwmFloorHeatingThermostat(hass, cfg)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.8
        thermostat._outdoor_temp = 4.7

        # Populate 23 hourly snapshots over 23h with 40.82 kWh injected (~6.28h at 6.5 kW) at ΔT = 14.1 K
        thermostat._energy_balance_history = [
            (t0 - timedelta(hours=24 - i), (40.82 * i) / 24.0, 18.8, 4.7)
            for i in range(24)
        ]
        thermostat._cumulative_injected_kwh = 40.82

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)

        # True H = 40820 Wh / (24h * 14.1 K) = 120.6 W/K (completely independent of configured 13.1 W/K!)
        assert thermostat._heat_loss_measured_wk is not None
        assert 115.0 <= thermostat._heat_loss_measured_wk <= 126.0
        assert thermostat._heat_loss_samples_count == 1
        # Because auto_calibrate_heat_loss is False, effective H stays strictly at configured baseline
        assert thermostat._effective_heat_loss == 13.1

    asyncio.run(_test())


def test_temp_projected_includes_slab_energy_in_transit_when_cooling(base_config):
    """[M-10] T_projected reflects full slab energy in transit via pure heat balance without artificial +0.5°C cap."""
    t0 = datetime(2026, 11, 27, 8, 0, 0, tzinfo=UTC)
    hass = _mock_hass_states({})
    thermostat = PwmFloorHeatingThermostat(hass, base_config)
    thermostat._cur_temp = 18.8
    thermostat._filtered_temp = 18.8
    thermostat._outdoor_temp = 3.0
    thermostat._active_model._filtered_temp = 19.5
    thermostat._active_model._temp_derivative = -0.04
    thermostat._active_model._derivative_smooth = -0.04
    thermostat._active_model._observer_last_update = t0 - timedelta(minutes=5)

    # Without slab pulses: T_filtered - E_ext / C_eff
    thermostat._active_model._slab_energy_pulses = []
    thermostat._update_trajectory_projection(t0)
    proj_without = thermostat._temp_projected

    # With active 2.0 kWh pulse in slab: lifts T_projected by E_slab(t -> t+theta) / C_eff
    thermostat._active_model._slab_energy_pulses = [(t0 - timedelta(minutes=30), 2.0)]
    thermostat._active_model._observer_last_update = t0
    thermostat._observer_last_update = t0
    thermostat._update_trajectory_projection(t0 + timedelta(minutes=1))
    proj_with = thermostat._temp_projected

    c_eff = thermostat._effective_thermal_capacity_kwh_k()
    e_horizon = thermostat._active_model._compute_slab_energy_over_horizon(t0 + timedelta(minutes=1), 2.0)
    assert proj_with > proj_without
    assert abs((proj_with - proj_without) - (e_horizon / c_eff)) < 0.05


def test_dead_time_calibration_requires_relaxed_slab_rest(base_config):
    """[v0.4.3] Dead-time inflection samples are rejected after back-to-back cycles and accepted after rest."""

    async def _test():
        t0 = datetime(2026, 11, 27, 2, 0, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("on", {}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 3.0}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.6
        thermostat._outdoor_temp = 3.0

        # 1. Back-to-back cycle (not started from rest) -> inflection ignored
        thermostat._fsm_state = FSM_RUNNING_NORMAL
        thermostat._cycle_start_time = t0 - timedelta(hours=1.2)
        thermostat._last_state_change = t0 - timedelta(hours=1.2)
        thermostat._cycle_started_from_rest = False
        thermostat._heating_start_derivative = -0.05
        thermostat._active_model._filtered_temp = 18.6
        thermostat._active_model._temp_derivative = 0.08
        thermostat._active_model._derivative_smooth = 0.08
        thermostat._active_model._observer_last_update = t0 - timedelta(seconds=30)
        thermostat._observer_last_update = t0 - timedelta(seconds=30)

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._dead_time_measured_hours is None
        assert thermostat._dead_time_samples_count == 0

        # 2. Cycle started after relaxed slab (>= 2 * theta rest) -> inflection accepted (~1.2h)
        thermostat._cycle_started_from_rest = True
        thermostat._heating_start_derivative = -0.05
        thermostat._active_model._temp_derivative = 0.08
        thermostat._active_model._derivative_smooth = 0.08
        thermostat._active_model._observer_last_update = t0
        thermostat._observer_last_update = t0

        t1 = t0 + timedelta(seconds=30)
        with patch("homeassistant.util.dt.utcnow", return_value=t1):
            await thermostat._async_control_heating(now=t1)
        assert thermostat._dead_time_measured_hours is not None
        assert 1.1 <= thermostat._dead_time_measured_hours <= 1.3
        assert thermostat._dead_time_samples_count == 1

    asyncio.run(_test())


def _populate_energy_balance(thermostat, t0, e_kwh=40.82, tin=18.8, tout=4.7):
    """Populate a full 24h rolling energy-balance window (24 hourly snapshots)."""
    thermostat._energy_balance_history = [
        (t0 - timedelta(hours=24 - i), (e_kwh * i) / 24.0, tin, tout)
        for i in range(24)
    ]
    thermostat._cumulative_injected_kwh = e_kwh


def test_mode_a_rejects_window_contaminated_sampling_window(base_config):
    """[v0.4.4] Sampling is skipped when a ventilation event occurred during the window."""

    async def _test():
        t0 = datetime(2026, 11, 27, 8, 0, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 4.7}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        cfg = dict(base_config)
        cfg["heat_loss_wk"] = 13.1
        cfg["power_watts"] = 6500.0
        cfg["auto_calibrate_heat_loss"] = False

        thermostat = PwmFloorHeatingThermostat(hass, cfg)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.8
        thermostat._outdoor_temp = 4.7

        _populate_energy_balance(thermostat, t0)
        thermostat._last_window_open_ts = t0 - timedelta(hours=10)

        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)

        assert thermostat._heat_loss_measured_wk is None
        assert thermostat._heat_loss_samples_count == 0

    asyncio.run(_test())


def test_heat_balance_projection_and_power_sensors(base_config):
    """[M-10] temp_projected_ahead follows pure heat balance H(t) = Slab(t) - Ext(t) with instantaneous powers."""

    t0 = datetime(2026, 11, 27, 8, 0, 0, tzinfo=UTC)
    hass = _mock_hass_states({})
    cfg = dict(base_config)
    cfg["heat_loss_wk"] = 100.0
    cfg["thermal_capacity_kwh_k"] = 1.5
    cfg["dead_time_hours"] = 1.5
    thermostat = PwmFloorHeatingThermostat(hass, cfg)
    thermostat._cur_temp = 19.0
    thermostat._outdoor_temp = 9.0
    thermostat._effective_heat_loss = 100.0
    thermostat._effective_dead_time = 1.5
    thermostat._active_model._effective_heat_loss = 100.0
    thermostat._active_model._effective_dead_time = 1.5
    thermostat._active_model._filtered_temp = 19.0
    thermostat._active_model._temp_derivative = 0.2
    thermostat._active_model._derivative_smooth = 0.2
    thermostat._active_model._observer_last_update = t0
    thermostat._observer_last_update = t0

    # Before delay (0.3*theta = 27m): pulse is still traveling through concrete -> P_slab == 0 W
    thermostat._active_model._slab_energy_pulses = [(t0 - timedelta(minutes=20), 4.5)]
    assert thermostat._active_model._compute_slab_power_w(t0) == 0.0

    # Active slab pulse after delay: 4.5 kWh injected 45m ago under gamma order-2 kernel (tau_diff = 0.7*theta = 1.05h)
    thermostat._active_model._slab_energy_pulses = [(t0 - timedelta(minutes=45), 4.5)]
    thermostat._update_trajectory_projection(t0 + timedelta(minutes=1))

    c_eff = thermostat._effective_thermal_capacity_kwh_k()
    assert abs(c_eff - 1.5) < 1e-6

    # P_ext = 100 * (19.0 - 9.0) = 1000 W; P_slab follows smooth gamma kernel (~956 W)
    expected_p_slab = thermostat._active_model._compute_slab_power_w(t0 + timedelta(minutes=1))
    assert 900.0 <= expected_p_slab <= 1050.0
    assert abs(thermostat._slab_power_w - expected_p_slab) < 1e-6
    assert abs(thermostat._heat_loss_power_w - 1000.0) < 10.0

    # T_proj = T_filtered + (E_slab - E_ext) / C_eff (monotonic, no derivative fade plateau)
    expected_e_slab = thermostat._active_model._compute_slab_energy_over_horizon(t0 + timedelta(minutes=1), 1.5)
    expected_e_ext = (thermostat._heat_loss_power_w / 1000.0) * 1.5
    expected_t_proj = thermostat._filtered_temp + (expected_e_slab - expected_e_ext) / c_eff
    assert abs(thermostat._temp_projected - expected_t_proj) <= 0.01

    # P_residual = C_eff * dT/dt * 1000 - (P_slab - P_ext)
    expected_p_res = c_eff * thermostat._derivative_smooth * 1000.0 - (
        thermostat._slab_power_w - thermostat._heat_loss_power_w
    )
    assert abs(thermostat._residual_power_w - round(expected_p_res, 1)) < 1.0


def test_auto_diffusion_pause_after_peak_cycle_cap(base_config):
    """[v0.4.4] Automatic diffusion pause (0.5 * effective_dead_time) holds Peak restart until elapsed or comfort emergency."""

    async def _test():
        from custom_components.pwm_floor_heating_thermostat.const import DECISION_PEAK_CYCLE_CAP

        t0 = datetime(2026, 11, 29, 8, 0, 0, tzinfo=UTC)
        t_next_hc = datetime(2026, 11, 29, 21, 6, 0, tzinfo=UTC)
        hass = _mock_hass_states(
            {
                "weather.meteo_france": ("cloudy", {}),
                "binary_sensor.heures_creuses_nuit": ("off", {"next_start": t_next_hc.isoformat()}),
            }
        )
        forecasts = [
            {"datetime": (t0 + timedelta(hours=i)).isoformat(), "temperature": 2.0}
            for i in range(24)
        ]
        hass.services.async_call = AsyncMock(
            return_value={"weather.meteo_france": {"forecast": forecasts}}
        )

        thermostat = PwmFloorHeatingThermostat(hass, base_config)
        thermostat._hvac_mode = HVACMode.HEAT
        thermostat._target_temp = 19.0
        thermostat._cur_temp = 18.6
        thermostat._temp_projected = 18.4
        thermostat._outdoor_temp = 2.0
        thermostat._dead_time = 2.0
        thermostat._effective_dead_time = 2.0  # 0.5 * 2.0h = 60 min diffusion pause
        thermostat._fsm_state = FSM_IDLE
        thermostat._last_stop_decision_key = DECISION_PEAK_CYCLE_CAP

        # 1. 30 min after peak_cycle_cap (< 60 min): diffusion pause holds off restart
        thermostat._last_stop_time = t0 - timedelta(minutes=30)
        with patch("homeassistant.util.dt.utcnow", return_value=t0):
            await thermostat._async_control_heating(now=t0)
        assert thermostat._decision_key == DECISION_PEAK_CYCLE_CAP
        assert thermostat._fsm_state == FSM_IDLE

        # 2. Comfort emergency (18.0°C -> error 1.0 >= 0.8°C) bypasses diffusion pause immediately
        thermostat._temp_history = []
        thermostat._cur_temp = 18.0
        thermostat._filtered_temp = 18.0
        thermostat._temp_projected = 17.8
        t1 = t0 + timedelta(minutes=1)
        with patch("homeassistant.util.dt.utcnow", return_value=t1):
            await thermostat._async_control_heating(now=t1)
        assert thermostat._decision_key == DECISION_ANTICIPATED_DROP
        assert thermostat._fsm_state == FSM_RUNNING_MIN_LOCK

    asyncio.run(_test())


def test_projection_aligns_e_slab_with_theta_horizon_and_none_residual_on_airing(base_config):
    """[v0.5.1] Fresh slab pulse releases theta/(1.5*theta)=2/3 of energy over theta_eff, and airing sets residual_power_w=None."""

    t0 = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
    hass = _mock_hass_states({})
    cfg = dict(base_config)
    cfg["heat_loss_wk"] = 100.0
    cfg["thermal_capacity_kwh_k"] = 9.0  # Decoupled directly in kWh/K
    cfg["dead_time_hours"] = 2.0
    thermostat = PwmFloorHeatingThermostat(hass, cfg)
    assert thermostat._thermal_capacity_kwh_k == 9.0
    assert abs(thermostat._effective_thermal_capacity_kwh_k() - 9.0) < 1e-6

    thermostat._cur_temp = 20.0
    thermostat._outdoor_temp = 10.0
    thermostat._effective_heat_loss = 100.0
    thermostat._effective_dead_time = 2.0
    thermostat._active_model._effective_heat_loss = 100.0
    thermostat._active_model._effective_dead_time = 2.0
    thermostat._active_model._filtered_temp = 20.0
    thermostat._active_model._temp_derivative = 0.0
    thermostat._active_model._derivative_smooth = 0.0
    thermostat._active_model._observer_last_update = t0
    thermostat._observer_last_update = t0

    # Fresh 3.0 kWh pulse at t0: gamma order-2 kernel (delay 0.6h, tau_diff 1.4h)
    # By t + theta (2.0h), ~26-27% (~0.81 kWh) is released while the rest diffuses smoothly over ~3*theta
    thermostat._active_model._slab_energy_pulses = [(t0, 3.0)]
    thermostat._update_trajectory_projection(t0 + timedelta(minutes=1))

    e_horizon = thermostat._active_model._compute_slab_energy_over_horizon(t0 + timedelta(minutes=1), 2.0)
    assert 0.75 <= e_horizon <= 0.90
    e_ext = 1.0 * 2.0  # 100 W/K * 10 K = 1.0 kW * 2.0 h = 2.0 kWh
    expected_proj = 20.0 + (e_horizon - e_ext) / 9.0
    assert abs(thermostat._temp_projected - expected_proj) <= 0.01

    # During open window, residual_power_w is None (unmeasured ventilation loss) rather than 0.0
    thermostat._window_open = True
    thermostat._update_trajectory_projection(t0 + timedelta(minutes=2))
    assert thermostat._residual_power_w is None


def test_physical_window_sensor_marks_last_window_open_ts(base_config):
    """[v0.5.1] Physical window_sensor opening records _last_window_open_ts so Mode A rejects contaminated 24h windows."""

    t0 = datetime(2026, 12, 4, 9, 0, 0, tzinfo=UTC)
    hass = _mock_hass_states({"binary_sensor.salon_window": ("on", {})})
    cfg = dict(base_config)
    cfg["window_detection"] = True
    cfg["window_sensor"] = "binary_sensor.salon_window"
    thermostat = PwmFloorHeatingThermostat(hass, cfg)
    assert thermostat._last_window_open_ts is None

    thermostat._check_window_open_state(t0)
    assert thermostat._window_open is True
    assert thermostat._last_window_open_ts == t0


def test_temp_predicted_for_now_exposes_lagged_projection(base_config):
    """[v0.5.2] _temp_predicted_for_now exposes T_projected(t - theta) matching model_error."""
    t0 = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
    hass = _mock_hass_states({})
    cfg = dict(base_config)
    cfg["dead_time_hours"] = 2.0
    thermostat = PwmFloorHeatingThermostat(hass, cfg)
    thermostat._effective_dead_time = 2.0
    thermostat._cur_temp = 20.0
    thermostat._outdoor_temp = 10.0
    thermostat._effective_heat_loss = 100.0
    thermostat._active_model._effective_dead_time = 2.0
    thermostat._active_model._effective_heat_loss = 100.0
    thermostat._active_model._filtered_temp = 20.0
    thermostat._active_model._observer_last_update = t0
    thermostat._observer_last_update = t0
    thermostat._active_model._projection_history = [
        (t0 - timedelta(hours=3), 19.2),
        (t0 - timedelta(hours=1), 19.6),
    ]

    thermostat._update_trajectory_projection(t0 + timedelta(minutes=1))
    assert thermostat._temp_predicted_for_now is not None
    assert abs(thermostat._temp_predicted_for_now - 19.4) <= 0.02
    assert abs(thermostat._model_error - (20.0 - thermostat._temp_predicted_for_now)) <= 0.02

