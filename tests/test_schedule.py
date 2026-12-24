"""Unit tests for native Home Assistant schedule integration and Auto preset."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate import (
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, CONF_NAME

from custom_components.pwm_floor_heating_thermostat.climate import PwmFloorHeatingThermostat
from custom_components.pwm_floor_heating_thermostat.const import (
    CONF_AWAY_TEMP,
    CONF_COMFORT_TEMP,
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_ECO_TEMP,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_OUTDOOR_SENSOR,
    CONF_POWER_WATTS,
    CONF_SCHEDULE_ENTITY,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    DECISION_ANTICIPATED_DROP,
    DECISION_ENERGY_BALANCE_SATISFIED,
    FSM_IDLE,
    PRESET_AUTO,
)
from custom_components.pwm_floor_heating_thermostat.environment import (
    find_next_schedule_transition,
    parse_schedule_blocks,
    resolve_schedule_temp_at,
)
from custom_components.pwm_floor_heating_thermostat.strategy import (
    StrategyContext,
    evaluate_heating_strategy,
)


def _sample_schedule_payload():
    """Return a weekly schedule payload mixing binary blocks and optional YAML data."""
    return {
        "monday": [
            {"from": "00:00:00", "to": "07:00:00"},
            {"from": "09:00:00", "to": "17:00:00", "data": {"preset": "away"}},
            {"from": "19:00:00", "to": "24:00:00", "data": {"temperature": 19.5}},
        ],
        "tuesday": [
            {"from": "00:00:00", "to": "07:00:00"},
            {"from": "20:00:00", "to": "24:00:00"},
        ],
    }


def _make_thermostat(hass, extra_config=None):
    config = {
        CONF_NAME: "Test Chambre",
        CONF_TARGET_SENSOR: "sensor.chambre_temp",
        CONF_OUTDOOR_SENSOR: "sensor.ext_temp",
        CONF_HEATER: "switch.chambre_heater",
        CONF_HEAT_LOSS: 50.0,
        CONF_POWER_WATTS: 3250.0,
        CONF_THERMAL_CAPACITY: 7.0,
        CONF_DEAD_TIME: 2.0,
        CONF_COMFORT_TEMP: 19.0,
        CONF_ECO_TEMP: 17.0,
        CONF_AWAY_TEMP: 15.0,
        CONF_DRY_RUN: False,
    }
    if extra_config:
        config.update(extra_config)
    t = PwmFloorHeatingThermostat(hass, config)
    t._hvac_mode = HVACMode.HEAT
    t._outdoor_temp = 5.0
    t.async_write_ha_state = MagicMock()
    return t


def test_parse_schedule_accepts_time_objects_and_midnight_end():
    """Verify HA schedule.get_schedule datetime.time objects and 00:00:00 end-of-day are parsed."""
    from datetime import time

    payload = {
        "sunday": [
            {"from": time(0, 0), "to": time(7, 0)},
            {"from": time(22, 0), "to": time(0, 0)},
        ]
    }
    blocks = parse_schedule_blocks(payload)
    assert blocks[6] == [(0, 420, None, None), (1320, 1440, None, None)]


def test_parse_resolve_and_next_transition():
    """Verify binary blocks, optional preset/temperature data, and next transition lookup."""
    blocks = parse_schedule_blocks(_sample_schedule_payload())
    # Construct timestamps in local tz converted to UTC so weekday/hour assertions are TZ-independent
    local_tz = datetime.now().astimezone().tzinfo
    mon_06 = datetime(2026, 12, 21, 6, 30, tzinfo=local_tz).astimezone(UTC)
    mon_08 = datetime(2026, 12, 21, 8, 0, tzinfo=local_tz).astimezone(UTC)
    mon_12 = datetime(2026, 12, 21, 12, 0, tzinfo=local_tz).astimezone(UTC)
    mon_20 = datetime(2026, 12, 21, 20, 0, tzinfo=local_tz).astimezone(UTC)

    assert resolve_schedule_temp_at(mon_06, blocks, 19.0, 17.0, 15.0) == 19.0
    assert resolve_schedule_temp_at(mon_08, blocks, 19.0, 17.0, 15.0) == 17.0
    assert resolve_schedule_temp_at(mon_12, blocks, 19.0, 17.0, 15.0) == 15.0
    assert resolve_schedule_temp_at(mon_20, blocks, 19.0, 17.0, 15.0) == 19.5

    next_ts, next_temp = find_next_schedule_transition(mon_06, blocks, 19.0, 17.0, 15.0)
    assert next_ts is not None
    assert next_ts.astimezone(local_tz).hour == 7
    assert next_ts.astimezone(local_tz).minute == 0
    assert next_temp == 17.0


def test_preset_modes_expose_auto_only_with_schedule():
    """Verify Auto preset is hidden when no schedule_entity is configured and shown otherwise."""
    hass = MagicMock()
    t_no_sched = _make_thermostat(hass)
    assert t_no_sched.preset_modes == [PRESET_COMFORT, PRESET_ECO, PRESET_AWAY]
    assert t_no_sched.preset_mode == PRESET_COMFORT

    t_with_sched = _make_thermostat(hass, {CONF_SCHEDULE_ENTITY: "schedule.planning_chambre"})
    assert t_with_sched.preset_modes == [PRESET_AUTO, PRESET_COMFORT, PRESET_ECO, PRESET_AWAY]
    assert t_with_sched.preset_mode == PRESET_AUTO


def test_auto_preset_override_and_return():
    """Verify Eco/manual overrides exit Auto without clobbering comfort_temp, and Auto resumes schedule."""

    async def _test():
        hass = MagicMock()
        hass.states.get.return_value = None
        hass.services.async_call = AsyncMock(
            return_value={"schedule.planning_chambre": _sample_schedule_payload()}
        )
        t = _make_thermostat(hass, {CONF_SCHEDULE_ENTITY: "schedule.planning_chambre"})
        local_tz = datetime.now().astimezone().tzinfo
        mon_06 = datetime(2026, 12, 21, 6, 30, tzinfo=local_tz).astimezone(UTC)

        with patch("homeassistant.util.dt.utcnow", return_value=mon_06):
            await t._async_control_heating(now=mon_06)
            assert t.preset_mode == PRESET_AUTO
            assert t.target_temperature == 19.0
            assert t.extra_state_attributes["schedule_entity"] == "schedule.planning_chambre"
            assert t.extra_state_attributes["next_schedule_temp"] == 17.0

            # Switch to Eco override -> comfort_temp must stay 19.0
            await t.async_set_preset_mode(PRESET_ECO)
            assert t.preset_mode == PRESET_ECO
            assert t.target_temperature == 17.0
            assert t._comfort_temp == 19.0

            # Return to Auto -> immediately reapplies scheduled 19.0°C
            await t.async_set_preset_mode(PRESET_AUTO)
            assert t.preset_mode == PRESET_AUTO
            assert t.target_temperature == 19.0

            # Manual dial adjustment exits Auto to PRESET_NONE
            await t.async_set_temperature(**{ATTR_TEMPERATURE: 20.0})
            assert t.preset_mode == PRESET_NONE
            assert t.target_temperature == 20.0

    asyncio.run(_test())


def test_strategy_anticipates_scheduled_eco_to_comfort_and_skips_comfort_to_eco():
    """Verify target_temp_fn lets strategy preheat before Eco->Comfort and stop before Comfort->Eco."""
    now = datetime(2026, 12, 21, 17, 0, 0, tzinfo=UTC)
    base_kwargs = dict(
        now_utc=now,
        cur_temp=17.2,
        target_temp=17.0,
        projected_temp=17.1,
        derivative_smooth=-0.05,
        model_error_rms=0.10,
        effective_dead_time=2.0,
        outdoor_ref=5.0,
        off_peak_active=False,
        t_hc_end=None,
        hours_until_next_hc=8.0,
        fsm_state=FSM_IDLE,
        cycle_start_time=None,
        last_stop_time=None,
        last_stop_decision_key=None,
        min_cycle_duration=timedelta(minutes=30),
        min_off_duration=timedelta(minutes=15),
        peak_max_run_duration=timedelta(minutes=45),
        max_continuous_run_minutes=120,
        off_peak_comfort_margin=0.4,
        outdoor_precharge_max_temp=12.0,
        comfort_safety_deficit=0.8,
        rule_b_min_threshold=0.25,
        hard_overshoot_margin=1.0,
        sensor_stale=False,
        cur_temp_ts=now,
        sensor_stale_timeout_minutes=0,
        window_open=False,
        in_recovery=False,
        stagger_remaining_sec=0,
        thermal_runaway_derivative=1.5,
        thermal_runaway_start_time=None,
    )

    # Eco now (17.0°C), switching to Comfort (19.0°C) in 2.0h -> must preheat now!
    dec_preheat = evaluate_heating_strategy(
        StrategyContext(
            **base_kwargs,
            target_temp_fn=lambda h: 19.0 if h >= 2.0 else 17.0,
            predict_trajectory_fn=lambda h, u=0.0, dt=15.0: (
                [17.1] * 12
                if isinstance(u, (int, float))
                else [17.2 if (i + 1) * 0.25 < 2.0 else 18.6 for i in range(14)]
            ),
        )
    )
    assert dec_preheat.should_heat is True
    assert dec_preheat.decision_key == DECISION_ANTICIPATED_DROP

    # Comfort now (19.0°C), switching to Eco (17.0°C) in 0.5h -> must NOT start heating!
    comfort_kwargs = dict(base_kwargs)
    comfort_kwargs.update(cur_temp=18.9, target_temp=19.0, projected_temp=18.6)
    dec_skip = evaluate_heating_strategy(
        StrategyContext(
            **comfort_kwargs,
            target_temp_fn=lambda h: 17.0 if h >= 0.5 else 19.0,
            predict_trajectory_fn=lambda h, u=0.0, dt=15.0: [18.6] * 12,
        )
    )
    assert dec_skip.should_heat is False
    assert dec_skip.decision_key == DECISION_ENERGY_BALANCE_SATISFIED


def test_parse_schedule_normalizes_2359_to_midnight():
    """Verify 23:59:00 / 23:59:59 end-of-day blocks do not leave a 1-minute eco gap."""
    from datetime import time

    payload = {
        "monday": [{"from": "00:00:00", "to": "23:59:00"}],
        "tuesday": [{"from": time(0, 0), "to": time(23, 59, 59)}],
    }
    blocks = parse_schedule_blocks(payload)
    assert blocks[0] == [(0, 1440, None, None)]
    assert blocks[1] == [(0, 1440, None, None)]

    local_tz = datetime.now().astimezone().tzinfo
    mon_2359 = datetime(2026, 12, 21, 23, 59, tzinfo=local_tz).astimezone(UTC)
    assert resolve_schedule_temp_at(mon_2359, blocks, 19.0, 18.0, 15.0) == 19.0

    next_ts, next_temp = find_next_schedule_transition(mon_2359, blocks, 19.0, 18.0, 15.0)
    assert next_ts is not None
    assert next_ts.astimezone(local_tz).weekday() == 2  # Wednesday 00:00 (after Tuesday ends)
    assert next_ts.astimezone(local_tz).hour == 0
    assert next_ts.astimezone(local_tz).minute == 0
    assert next_temp == 18.0


def test_rule_c_aligns_with_upcoming_target_during_preheat():
    """Verify Rule C does not cut a preheat cycle against the lower current Eco setpoint."""
    from custom_components.pwm_floor_heating_thermostat.const import (
        DECISION_OVERSHOOT_CUTOFF,
        FSM_RUNNING_NORMAL,
    )

    now = datetime(2026, 12, 23, 18, 30, 0, tzinfo=UTC)
    dec = evaluate_heating_strategy(
        StrategyContext(
            now_utc=now,
            cur_temp=18.7,
            target_temp=18.0,
            projected_temp=18.33,
            derivative_smooth=-0.10,
            model_error_rms=0.22,
            effective_dead_time=2.0,
            outdoor_ref=1.5,
            off_peak_active=False,
            t_hc_end=None,
            hours_until_next_hc=3.0,
            fsm_state=FSM_RUNNING_NORMAL,
            cycle_start_time=now - timedelta(minutes=30),
            last_stop_time=None,
            last_stop_decision_key=None,
            min_cycle_duration=timedelta(minutes=30),
            min_off_duration=timedelta(minutes=15),
            peak_max_run_duration=timedelta(minutes=90),
            max_continuous_run_minutes=120,
            off_peak_comfort_margin=0.3,
            outdoor_precharge_max_temp=12.0,
            comfort_safety_deficit=0.8,
            rule_b_min_threshold=0.25,
            hard_overshoot_margin=1.0,
            sensor_stale=False,
            cur_temp_ts=now,
            sensor_stale_timeout_minutes=0,
            window_open=False,
            in_recovery=False,
            stagger_remaining_sec=0,
            thermal_runaway_derivative=1.5,
            thermal_runaway_start_time=None,
            target_temp_fn=lambda h: 19.0 if h >= 1.5 else 18.0,
            predict_trajectory_fn=lambda h, u=0.0, dt=15.0: [18.3] * 12,
        )
    )
    assert dec.should_heat is True
    assert dec.decision_key != DECISION_OVERSHOOT_CUTOFF


def test_rule_c_hysteresis_holds_cutoff_until_rearm_band():
    """Verify Rule C keeps heating off between -0.6°C cutoff and -0.3°C re-arm threshold."""
    from custom_components.pwm_floor_heating_thermostat.const import DECISION_OVERSHOOT_CUTOFF

    now = datetime(2026, 12, 23, 18, 45, 0, tzinfo=UTC)
    dec = evaluate_heating_strategy(
        StrategyContext(
            now_utc=now,
            cur_temp=18.5,
            target_temp=18.0,
            projected_temp=18.2,
            derivative_smooth=-0.05,
            model_error_rms=0.10,
            effective_dead_time=2.0,
            outdoor_ref=2.0,
            off_peak_active=False,
            t_hc_end=None,
            hours_until_next_hc=3.0,
            fsm_state=FSM_IDLE,
            cycle_start_time=None,
            last_stop_time=now - timedelta(minutes=15),
            last_stop_decision_key=DECISION_OVERSHOOT_CUTOFF,
            min_cycle_duration=timedelta(minutes=30),
            min_off_duration=timedelta(minutes=15),
            peak_max_run_duration=timedelta(minutes=90),
            max_continuous_run_minutes=120,
            off_peak_comfort_margin=0.3,
            outdoor_precharge_max_temp=12.0,
            comfort_safety_deficit=0.8,
            rule_b_min_threshold=0.25,
            hard_overshoot_margin=1.0,
            sensor_stale=False,
            cur_temp_ts=now,
            sensor_stale_timeout_minutes=0,
            window_open=False,
            in_recovery=False,
            stagger_remaining_sec=0,
            thermal_runaway_derivative=1.5,
            thermal_runaway_start_time=None,
        )
    )
    assert dec.should_heat is False
    assert dec.decision_key == DECISION_OVERSHOOT_CUTOFF


def test_off_peak_tail_rebound_guard():
    """Verify off-peak charge does not restart for <45 min right after being satisfied."""
    now = datetime(2026, 12, 24, 4, 31, 0, tzinfo=UTC)
    t_hc_end = datetime(2026, 12, 24, 5, 6, 0, tzinfo=UTC)  # 35 min left
    dec = evaluate_heating_strategy(
        StrategyContext(
            now_utc=now,
            cur_temp=19.2,
            target_temp=19.0,
            projected_temp=19.2,
            derivative_smooth=0.0,
            model_error_rms=0.15,
            effective_dead_time=2.0,
            outdoor_ref=3.0,
            off_peak_active=True,
            t_hc_end=t_hc_end,
            hours_until_next_hc=0.0,
            fsm_state=FSM_IDLE,
            cycle_start_time=None,
            last_stop_time=now - timedelta(minutes=15),
            last_stop_decision_key=DECISION_ENERGY_BALANCE_SATISFIED,
            min_cycle_duration=timedelta(minutes=30),
            min_off_duration=timedelta(minutes=15),
            peak_max_run_duration=timedelta(minutes=90),
            max_continuous_run_minutes=120,
            off_peak_comfort_margin=0.3,
            outdoor_precharge_max_temp=12.0,
            comfort_safety_deficit=0.8,
            rule_b_min_threshold=0.25,
            hard_overshoot_margin=1.0,
            sensor_stale=False,
            cur_temp_ts=now,
            sensor_stale_timeout_minutes=0,
            window_open=False,
            in_recovery=False,
            stagger_remaining_sec=0,
            thermal_runaway_derivative=1.5,
            thermal_runaway_start_time=None,
            predict_trajectory_fn=lambda h, u=0.0, dt=15.0: [19.2] * max(1, int(round(h / (dt / 60.0)))),
        )
    )
    assert dec.should_heat is False
    assert dec.decision_key == DECISION_ENERGY_BALANCE_SATISFIED
