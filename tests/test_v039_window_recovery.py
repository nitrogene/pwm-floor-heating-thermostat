"""Tests for Kalata observer freeze and passive rebound handling during/after window airing."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_NAME

from custom_components.pwm_floor_heating_thermostat.climate import PwmFloorHeatingThermostat
from custom_components.pwm_floor_heating_thermostat.const import (
    CONF_COMFORT_TEMP,
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_OUTDOOR_SENSOR,
    CONF_POST_AIRING_RECOVERY_MINUTES,
    CONF_POST_AIRING_RECOVERY_TOLERANCE,
    CONF_POWER_WATTS,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    CONF_WINDOW_DETECTION,
    CONF_WINDOW_SENSOR,
    CONF_WINDOW_TIMEOUT,
    DECISION_ANTICIPATED_DROP,
    DECISION_ENERGY_BALANCE_SATISFIED,
    DECISION_POST_AIRING_RECOVERY,
    DECISION_WINDOW_OPEN,
    FSM_IDLE,
    FSM_RUNNING_NORMAL,
)
from custom_components.pwm_floor_heating_thermostat.environment import update_window_recovery_state
from custom_components.pwm_floor_heating_thermostat.strategy import (
    StrategyContext,
    evaluate_heating_strategy,
)


def _make_thermostat(hass, extra_config=None):
    config = {
        CONF_NAME: "Test Chambre",
        CONF_TARGET_SENSOR: "sensor.chambre_temp",
        CONF_OUTDOOR_SENSOR: "sensor.ext_temp",
        CONF_HEATER: "switch.chambre_heater",
        CONF_WINDOW_SENSOR: "binary_sensor.chambre_window",
        CONF_WINDOW_DETECTION: True,
        CONF_HEAT_LOSS: 8.5,
        CONF_POWER_WATTS: 3250.0,
        CONF_THERMAL_CAPACITY: 15.0,
        CONF_DEAD_TIME: 2.0,
        CONF_COMFORT_TEMP: 19.0,
        CONF_DRY_RUN: False,
    }
    if extra_config:
        config.update(extra_config)
    t = PwmFloorHeatingThermostat(hass, config)
    t._hvac_mode = HVACMode.HEAT
    t._target_temp = 19.0
    t._outdoor_temp = 9.0
    t.async_write_ha_state = MagicMock()
    return t


def test_observer_frozen_during_airing_and_passive_recovery():
    """Verify Kalata observer freezes during window open and 30-min passive rebound without false heating."""

    async def _test():
        hass = MagicMock()
        hass.services.async_call = AsyncMock()
        hass.data = {}

        win_state = MagicMock()
        win_state.state = "off"
        ext_state = MagicMock()
        ext_state.state = "9.0"

        def get_state(eid):
            if eid == "binary_sensor.chambre_window":
                return win_state
            if eid == "sensor.ext_temp":
                return ext_state
            return None

        hass.states.get.side_effect = get_state
        t = _make_thermostat(hass)

        t0 = datetime(2026, 11, 22, 9, 0, 0, tzinfo=UTC)

        # 1. Room steady at 19.4°C before window opens
        t._cur_temp = 19.4
        t._cur_temp_ts = t0
        t._update_trajectory_projection(t0)
        assert t._filtered_temp == 19.4
        assert t._temp_projected == 19.4

        # 2. Window opens for 20 min, air drops to 15.4°C
        win_state.state = "on"
        for step, temp in enumerate([18.4, 16.9, 15.4], start=1):
            now = t0 + timedelta(minutes=5 * step)
            t._cur_temp = temp
            t._cur_temp_ts = now
            with patch("homeassistant.util.dt.utcnow", return_value=now):
                t._check_window_open_state(now)
                t._update_trajectory_projection(now)
                await t._async_control_heating(now=now)
            assert t._window_open is True
            assert t._decision_key == DECISION_WINDOW_OPEN
            # Pre-airing slab temperature and projection remain intact
            assert t._filtered_temp == 19.4
            assert t._temp_projected == 19.4
            assert t._derivative_smooth == 0.0

        # 3. Window closes at t0 + 20m; air rebounds passively 15.4 -> 18.5°C over 25 min
        win_state.state = "off"
        t_close = t0 + timedelta(minutes=20)
        for step, temp in enumerate([15.9, 16.9, 17.8, 18.5], start=0):
            now = t_close + timedelta(minutes=7 * step)
            t._cur_temp = temp
            t._cur_temp_ts = now
            with patch("homeassistant.util.dt.utcnow", return_value=now):
                t._check_window_open_state(now)
                t._update_trajectory_projection(now)
                await t._async_control_heating(now=now)
            assert t._window_open is False
            assert t._temp_projected == 19.4
            assert t._derivative_smooth == 0.0
            assert t._decision_key == DECISION_POST_AIRING_RECOVERY
            assert t._simulated_heater_state is False

        # 4. After 45-min default recovery window, observer realigns cleanly on stabilized room air (18.9°C)
        t_after = t_close + timedelta(minutes=46)
        t._cur_temp = 18.9
        t._cur_temp_ts = t_after
        with patch("homeassistant.util.dt.utcnow", return_value=t_after):
            t._update_trajectory_projection(t_after)
        assert t._window_recovery_until is None
        assert t._filtered_temp == 18.9
        # Heat-balance projection reflects passive outdoor heat loss (E_slab=0, E_ext>0)
        assert t._temp_projected < 18.9
        assert t._derivative_smooth == 0.0

    asyncio.run(_test())


def test_post_airing_recovery_early_exit_and_timeout_transition():
    """Verify early exit within tolerance and immediate recovery arming on software timeout."""

    async def _test():
        hass = MagicMock()
        hass.services.async_call = AsyncMock()
        hass.data = {}
        ext_state = MagicMock()
        ext_state.state = "6.0"
        hass.states.get.side_effect = lambda eid: ext_state if eid == "sensor.ext_temp" else None

        # Software window detection (no binary_sensor) with custom 60-min recovery & 0.2°C tolerance
        t = _make_thermostat(
            hass,
            {
                CONF_WINDOW_SENSOR: None,
                CONF_WINDOW_TIMEOUT: timedelta(minutes=30),
                CONF_POST_AIRING_RECOVERY_MINUTES: 60,
                CONF_POST_AIRING_RECOVERY_TOLERANCE: 0.2,
            },
        )
        t0 = datetime(2026, 11, 23, 17, 0, 0, tzinfo=UTC)

        # Steady at 19.0°C
        t._cur_temp = 19.0
        t._cur_temp_ts = t0
        t._update_trajectory_projection(t0)

        # Sudden drop to 17.0°C triggers window_open (deficit = 2.0°C >= emergency 1.5°C)
        t_drop = t0 + timedelta(minutes=5)
        t._cur_temp = 17.0
        t._cur_temp_ts = t_drop
        with patch("homeassistant.util.dt.utcnow", return_value=t_drop):
            t._update_trajectory_projection(t_drop)
            t._check_window_open_state(t_drop)
            await t._async_control_heating(now=t_drop)
        assert t._window_open is True
        assert t._decision_key == DECISION_WINDOW_OPEN

        # At t_drop + 30 min, _async_control_heating expires window_timeout WITHOUT prior sensor event:
        # recovery must arm immediately in the same tick, preventing emergency_deficit!
        t_expire = t_drop + timedelta(minutes=30)
        t._cur_temp_ts = t_expire
        with patch("homeassistant.util.dt.utcnow", return_value=t_expire):
            await t._async_control_heating(now=t_expire)
        assert t._window_open is False
        assert t._window_recovery_until == t_expire + timedelta(minutes=60)
        assert t._decision_key == DECISION_POST_AIRING_RECOVERY
        assert t._simulated_heater_state is False

        # Early exit: room rebounds to 18.8°C (within 0.2°C of pre-airing 19.0°C) at +15 min
        t_rebound = t_expire + timedelta(minutes=15)
        t._cur_temp = 18.8
        t._cur_temp_ts = t_rebound
        with patch("homeassistant.util.dt.utcnow", return_value=t_rebound):
            t._update_trajectory_projection(t_rebound)
        assert t._window_recovery_until is None
        assert t._filtered_temp == 18.8

    asyncio.run(_test())


def test_recovery_arms_without_self_canceling_when_filtered_temp_drifts():
    """Verify recovery arms for the full window even if filtered_temp cooled during airing."""
    t0 = datetime(2026, 12, 20, 8, 14, 0, tzinfo=UTC)

    # Window opens when room is 19.3°C
    res_open = update_window_recovery_state(
        now=t0,
        was_window_open=False,
        window_open=True,
        window_recovery_until=None,
        post_airing_recovery_minutes=80,
        post_airing_recovery_tolerance=0.2,
        cur_temp=18.8,
        filtered_temp=19.3,
        pre_airing_temp=None,
    )
    assert res_open["pre_airing_temp"] == 19.3

    # Window closes after 30 min; filtered_temp drifted down to 18.8°C and cur_temp is 18.7°C
    t_close = t0 + timedelta(minutes=30)
    res_close = update_window_recovery_state(
        now=t_close,
        was_window_open=True,
        window_open=False,
        window_recovery_until=None,
        post_airing_recovery_minutes=80,
        post_airing_recovery_tolerance=0.2,
        cur_temp=18.7,
        filtered_temp=18.8,
        pre_airing_temp=res_open["pre_airing_temp"],
    )
    assert res_close["window_recovery_until"] == t_close + timedelta(minutes=80)
    assert res_close["pre_airing_temp"] == 19.3

    # Next tick at 18.7°C still stays in recovery because 18.7 < 19.3 - 0.2 (19.1)
    res_stay = update_window_recovery_state(
        now=t_close + timedelta(minutes=5),
        was_window_open=False,
        window_open=False,
        window_recovery_until=res_close["window_recovery_until"],
        post_airing_recovery_minutes=80,
        post_airing_recovery_tolerance=0.2,
        cur_temp=18.7,
        filtered_temp=18.8,
        pre_airing_temp=res_close["pre_airing_temp"],
    )
    assert res_stay["window_recovery_until"] == t_close + timedelta(minutes=80)

    # Early exit only once room rebounds to >= 19.1°C
    res_exit = update_window_recovery_state(
        now=t_close + timedelta(minutes=20),
        was_window_open=False,
        window_open=False,
        window_recovery_until=res_stay["window_recovery_until"],
        post_airing_recovery_minutes=80,
        post_airing_recovery_tolerance=0.2,
        cur_temp=19.1,
        filtered_temp=18.8,
        pre_airing_temp=res_stay["pre_airing_temp"],
    )
    assert res_exit["window_recovery_until"] is None
    assert res_exit["pre_airing_temp"] is None
    assert res_exit["filtered_temp"] == 19.1


def _make_strategy_ctx(**overrides):
    now = datetime(2026, 12, 20, 10, 56, 0, tzinfo=UTC)
    defaults = {
        "now_utc": now,
        "cur_temp": 18.7,
        "target_temp": 19.0,
        "projected_temp": 19.06,
        "derivative_smooth": 0.054,
        "model_error_rms": 0.3,
        "effective_dead_time": 2.0,
        "effective_capacity_kwh_k": 7.03,
        "outdoor_ref": 7.2,
        "off_peak_active": False,
        "t_hc_end": None,
        "hours_until_next_hc": 10.0,
        "forecast_energy_need_24h_kwh": 16.59,
        "net_energy_needed_kwh": 1.76,
        "planned_heating_hours": 0.54,
        "e_transit_kwh": 7.03,
        "fsm_state": FSM_IDLE,
        "cycle_start_time": now - timedelta(minutes=40),
        "cycle_start_decision_key": None,
        "last_stop_time": None,
        "last_stop_decision_key": None,
        "min_cycle_duration": timedelta(minutes=30),
        "min_off_duration": timedelta(minutes=15),
        "peak_max_run_duration": timedelta(minutes=90),
        "max_continuous_run_minutes": 120,
        "off_peak_comfort_margin": 0.4,
        "outdoor_precharge_max_temp": 12.0,
        "comfort_safety_deficit": 0.8,
        "rule_b_min_threshold": 0.25,
        "hard_overshoot_margin": 1.0,
        "sensor_stale": False,
        "cur_temp_ts": now,
        "sensor_stale_timeout_minutes": 0,
        "window_open": False,
        "in_recovery": False,
        "stagger_remaining_sec": 0,
        "thermal_runaway_derivative": 1.5,
        "thermal_runaway_start_time": None,
    }
    defaults.update(overrides)
    return StrategyContext(**defaults)


def test_strategy_in_recovery_blocks_projected_drop_and_emits_decision():
    """Verify post-airing recovery blocks pessimistic projections and reports dedicated decision."""
    now = datetime(2026, 12, 20, 10, 56, 0, tzinfo=UTC)
    ctx = _make_strategy_ctx(
        now_utc=now,
        cur_temp=18.2,
        target_temp=19.0,
        projected_temp=17.9,
        net_energy_needed_kwh=6.0,
        in_recovery=True,
        window_recovery_until=now + timedelta(minutes=55),
        pre_airing_temp=19.3,
    )
    decision = evaluate_heating_strategy(ctx)
    assert decision.should_heat is False
    assert decision.decision_key == DECISION_POST_AIRING_RECOVERY
    assert "55 min remaining" in decision.decision_reason
    assert "19.3°C" in decision.decision_reason


def test_strategy_peak_cycle_latch_respects_m07_contract():
    """Verify [M-07] active peak cycle stays latched while error > min threshold until peak cap."""
    ctx = _make_strategy_ctx(
        fsm_state=FSM_RUNNING_NORMAL,
        cycle_start_decision_key=DECISION_ANTICIPATED_DROP,
        cur_temp=18.7,
        target_temp=19.0,
        projected_temp=19.06,
        net_energy_needed_kwh=1.76,
    )
    decision = evaluate_heating_strategy(ctx)
    assert decision.should_heat is True
    assert decision.decision_key == DECISION_ANTICIPATED_DROP


def test_strategy_peak_skip_reasons_are_distinct():
    """Verify near_hc and MPC overshoot skips emit accurate reasons instead of balance-met."""
    ctx_near = _make_strategy_ctx(
        net_energy_needed_kwh=6.0,
        hours_until_next_hc=0.8,
        projected_temp=18.2,
    )
    dec_near = evaluate_heating_strategy(ctx_near)
    assert dec_near.should_heat is False
    assert dec_near.decision_key == DECISION_ENERGY_BALANCE_SATISFIED
    assert "near off-peak window" in dec_near.decision_reason

    ctx_mpc = _make_strategy_ctx(
        net_energy_needed_kwh=6.0,
        hours_until_next_hc=8.0,
        projected_temp=18.2,
        predict_trajectory_fn=lambda h, u=0.0, dt=15.0: (
            [18.0] * 12 if isinstance(u, (int, float)) else [20.2] * 12
        ),
    )
    dec_mpc = evaluate_heating_strategy(ctx_mpc)
    assert dec_mpc.should_heat is False
    assert dec_mpc.decision_key == DECISION_ENERGY_BALANCE_SATISFIED
    assert "MPC overshoot risk" in dec_mpc.decision_reason
