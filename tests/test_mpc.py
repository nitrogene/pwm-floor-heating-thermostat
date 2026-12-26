"""Tests for per-zone finite-horizon MPC and Shadow Strategy comparison."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from custom_components.pwm_floor_heating_thermostat.config_flow import (
    PwmFloorHeatingOptionsFlowHandler,
)
from custom_components.pwm_floor_heating_thermostat.const import (
    CONF_CONTROL_STRATEGY,
    CONF_MPC_CYCLE_PENALTY,
    CONF_MPC_HORIZON_HOURS,
    CONF_MPC_PEAK_TARIFF_RATIO,
    CONF_SHADOW_STRATEGY_ENABLED,
    DECISION_HARD_OVERSHOOT_CUTOFF,
    DECISION_OFF_PEAK_PRECHARGE,
    DECISION_POST_AIRING_RECOVERY,
    DECISION_SENSOR_STALE,
    DECISION_WINDOW_OPEN,
    DOMAIN,
    FSM_IDLE,
    FSM_RUNNING_NORMAL,
    STRATEGY_HEURISTIC,
    STRATEGY_MPC,
)
from custom_components.pwm_floor_heating_thermostat.models.base import ModelObservation
from custom_components.pwm_floor_heating_thermostat.models.rc_2node import Rc2NodeModel
from custom_components.pwm_floor_heating_thermostat.mpc import build_off_peak_horizon_flags
from custom_components.pwm_floor_heating_thermostat.sensor import async_setup_entry
from custom_components.pwm_floor_heating_thermostat.strategy import (
    StrategyContext,
    evaluate_heating_strategy,
    get_shadow_strategy_id,
)


def _make_rc2_context(
    *,
    now: datetime | None = None,
    t_room: float = 19.0,
    target: float = 19.0,
    t_ext: float = 4.0,
    off_peak_active: bool = False,
    t_hc_end: datetime | None = None,
    hours_until_next_hc: float = 8.0,
    fsm_state: str = FSM_IDLE,
    control_strategy: str = STRATEGY_MPC,
    target_temp_fn=None,
    window_open: bool = False,
    in_recovery: bool = False,
    sensor_stale: bool = False,
    hard_overshoot_margin: float = 1.0,
    mpc_peak_tariff_ratio: float = 1.5,
) -> StrategyContext:
    now_utc = now or datetime(2026, 1, 15, 2, 0, tzinfo=UTC)
    model = Rc2NodeModel.from_physical_params(6500.0, 120.0, 10.0, 2.0)
    fc = [(now_utc + timedelta(hours=h), t_ext) for h in range(24)]
    obs = ModelObservation(
        now_utc=now_utc,
        room_temp=t_room,
        outdoor_temp=t_ext,
        heater_active=(fsm_state == FSM_RUNNING_NORMAL),
        outdoor_forecast_hourly=fc,
    )
    snap = model.update(obs)
    return StrategyContext(
        now_utc=now_utc,
        cur_temp=t_room,
        target_temp=target,
        projected_temp=snap.projected_temp,
        derivative_smooth=snap.derivative_hourly or 0.0,
        model_error_rms=0.15,
        effective_dead_time=2.0,
        outdoor_ref=t_ext,
        off_peak_active=off_peak_active,
        t_hc_end=t_hc_end,
        hours_until_next_hc=hours_until_next_hc,
        fsm_state=fsm_state,
        cycle_start_time=now_utc - timedelta(minutes=45) if fsm_state == FSM_RUNNING_NORMAL else None,
        last_stop_time=now_utc - timedelta(hours=2),
        last_stop_decision_key=None,
        min_cycle_duration=timedelta(minutes=30),
        min_off_duration=timedelta(minutes=15),
        peak_max_run_duration=timedelta(minutes=90),
        max_continuous_run_minutes=120,
        off_peak_comfort_margin=0.4,
        outdoor_precharge_max_temp=18.0,
        comfort_safety_deficit=0.8,
        rule_b_min_threshold=0.2,
        hard_overshoot_margin=hard_overshoot_margin,
        sensor_stale=sensor_stale,
        cur_temp_ts=now_utc,
        sensor_stale_timeout_minutes=60,
        window_open=window_open,
        in_recovery=in_recovery,
        stagger_remaining_sec=0,
        thermal_runaway_derivative=1.5,
        thermal_runaway_start_time=None,
        slab_temp_est=snap.slab_temp_est,
        predict_trajectory_fn=lambda h, u=0.0, dt=15.0: model.predict_trajectory(obs, h, u, dt),
        target_temp_fn=target_temp_fn,
        control_strategy=control_strategy,
        off_peak_duration_hours=8.0,
        mpc_horizon_hours=12.0,
        mpc_peak_tariff_ratio=mpc_peak_tariff_ratio,
        mpc_cycle_penalty=0.25,
    )


def test_build_off_peak_horizon_flags_during_hc_and_hp() -> None:
    """Off-peak flags reflect remaining HC window and upcoming HC transitions."""
    now = datetime(2026, 1, 15, 2, 0, tzinfo=UTC)
    flags_hc = build_off_peak_horizon_flags(
        now_utc=now,
        n_steps=16,
        step_hours=0.5,
        off_peak_active=True,
        t_hc_end=now + timedelta(hours=3),
        hours_until_next_hc=0.0,
        off_peak_duration_hours=8.0,
    )
    assert flags_hc[:6] == [True] * 6
    assert flags_hc[6:] == [False] * 10

    flags_hp = build_off_peak_horizon_flags(
        now_utc=now,
        n_steps=16,
        step_hours=0.5,
        off_peak_active=False,
        t_hc_end=None,
        hours_until_next_hc=2.0,
        off_peak_duration_hours=8.0,
    )
    assert flags_hp[:4] == [False] * 4
    assert flags_hp[4:] == [True] * 12


def test_mpc_precharges_during_hc_when_cold_outside() -> None:
    """MPC starts off-peak precharge near end of HC when room is below setpoint and outdoor is cold."""
    now = datetime(2026, 1, 15, 4, 0, tzinfo=UTC)
    ctx = _make_rc2_context(
        now=now,
        t_room=18.5,
        target=19.0,
        t_ext=1.0,
        off_peak_active=True,
        t_hc_end=now + timedelta(hours=2),
    )
    dec = evaluate_heating_strategy(ctx)
    assert dec.should_heat is True
    assert dec.decision_key == DECISION_OFF_PEAK_PRECHARGE
    assert "[MPC]" in dec.decision_reason


def test_mpc_defers_heating_in_hp_when_hc_is_imminent() -> None:
    """MPC waits for imminent off-peak window instead of firing in peak hours."""
    now = datetime(2026, 1, 15, 20, 30, tzinfo=UTC)
    ctx = _make_rc2_context(
        now=now,
        t_room=19.1,
        target=19.0,
        t_ext=5.0,
        off_peak_active=False,
        hours_until_next_hc=1.0,
        mpc_peak_tariff_ratio=2.0,
    )
    dec = evaluate_heating_strategy(ctx)
    assert dec.should_heat is False
    assert "[MPC]" in dec.decision_reason


def test_mpc_anticipates_schedule_eco_to_comfort_transition() -> None:
    """MPC precharges at end of HC ahead of a scheduled Eco -> Comfort step."""
    now = datetime(2026, 1, 15, 4, 30, tzinfo=UTC)
    ctx = _make_rc2_context(
        now=now,
        t_room=18.0,
        target=18.0,
        t_ext=2.0,
        off_peak_active=True,
        t_hc_end=now + timedelta(hours=1.5),
        target_temp_fn=lambda off_h: 19.0 if off_h >= 2.0 else 18.0,
    )
    dec = evaluate_heating_strategy(ctx)
    assert dec.should_heat is True
    assert dec.decision_key == DECISION_OFF_PEAK_PRECHARGE


def test_mpc_respects_shared_safety_envelope() -> None:
    """Hard safety guards (window open, hard ceiling, sensor stale, recovery) override MPC."""
    now = datetime(2026, 1, 15, 3, 0, tzinfo=UTC)

    dec_win = evaluate_heating_strategy(_make_rc2_context(now=now, t_room=18.0, window_open=True))
    assert dec_win.should_heat is False
    assert dec_win.decision_key == DECISION_WINDOW_OPEN

    dec_ceil = evaluate_heating_strategy(_make_rc2_context(now=now, t_room=20.2, target=19.0, hard_overshoot_margin=1.0))
    assert dec_ceil.should_heat is False
    assert dec_ceil.decision_key == DECISION_HARD_OVERSHOOT_CUTOFF

    dec_stale = evaluate_heating_strategy(_make_rc2_context(now=now, t_room=18.0, sensor_stale=True))
    assert dec_stale.should_heat is False
    assert dec_stale.decision_key == DECISION_SENSOR_STALE

    dec_rec = evaluate_heating_strategy(_make_rc2_context(now=now, t_room=18.0, in_recovery=True))
    assert dec_rec.should_heat is False
    assert dec_rec.decision_key == DECISION_POST_AIRING_RECOVERY


def test_get_shadow_strategy_id() -> None:
    """Shadow strategy is always the opposite of the active strategy."""
    assert get_shadow_strategy_id(STRATEGY_HEURISTIC) == STRATEGY_MPC
    assert get_shadow_strategy_id(STRATEGY_MPC) == STRATEGY_HEURISTIC


def test_shadow_strategy_sensor_registration_and_attributes() -> None:
    """shadow_strategy_decision sensor is created only when shadow_strategy_enabled is True."""
    import asyncio

    async def _run() -> None:
        thermostat = MagicMock()
        thermostat._shadow_strategy_decision = {
            "strategy": STRATEGY_MPC,
            "decision_key": DECISION_OFF_PEAK_PRECHARGE,
            "should_heat": True,
            "decision_reason": "[MPC] Off-peak optimal charge",
            "agrees_with_active": False,
        }

        hass = MagicMock()
        entry_disabled = MagicMock()
        entry_disabled.entry_id = "e_disabled"
        entry_disabled.title = "Zone"
        entry_disabled.data = {}
        entry_disabled.options = {CONF_SHADOW_STRATEGY_ENABLED: False}
        hass.data = {DOMAIN: {entry_disabled.entry_id: thermostat}}

        added_disabled: list = []
        await async_setup_entry(hass, entry_disabled, added_disabled.extend)
        assert not any(e.entity_description.key == "shadow_strategy_decision" for e in added_disabled)

        entry_enabled = MagicMock()
        entry_enabled.entry_id = "e_enabled"
        entry_enabled.title = "Zone"
        entry_enabled.data = {}
        entry_enabled.options = {CONF_SHADOW_STRATEGY_ENABLED: True}
        hass.data = {DOMAIN: {entry_enabled.entry_id: thermostat}}

        added_enabled: list = []
        await async_setup_entry(hass, entry_enabled, added_enabled.extend)
        shadow_sensors = [e for e in added_enabled if e.entity_description.key == "shadow_strategy_decision"]
        assert len(shadow_sensors) == 1
        sensor = shadow_sensors[0]
        assert sensor.native_value == DECISION_OFF_PEAK_PRECHARGE
        assert sensor.extra_state_attributes == {
            "shadow_strategy": STRATEGY_MPC,
            "shadow_should_heat": True,
            "shadow_decision_reason": "[MPC] Off-peak optimal charge",
            "agrees_with_active": False,
        }

    asyncio.run(_run())


def test_options_flow_strategy_select_saves_mpc_and_shadow_settings() -> None:
    """OptionsFlow strategy_select mirrors model_select and gates MPC parameters."""
    import asyncio

    async def _run() -> None:
        entry = MagicMock()
        entry.data = {}
        entry.options = {}
        flow = PwmFloorHeatingOptionsFlowHandler(entry)

        # Heuristic without shadow saves immediately without showing MPC params
        form = await flow.async_step_strategy_select(None)
        assert form["type"] == "form"
        assert form["step_id"] == "strategy_select"

        direct = await flow.async_step_strategy_select(
            {
                CONF_CONTROL_STRATEGY: STRATEGY_HEURISTIC,
                "shadow_strategies": [],
            }
        )
        assert direct["type"] == "create_entry"
        assert direct["data"][CONF_CONTROL_STRATEGY] == STRATEGY_HEURISTIC
        assert direct["data"][CONF_SHADOW_STRATEGY_ENABLED] is False

        # Heuristic with MPC shadow opens strategy_params form
        params_form = await flow.async_step_strategy_select(
            {
                CONF_CONTROL_STRATEGY: STRATEGY_HEURISTIC,
                "shadow_strategies": [STRATEGY_MPC],
            }
        )
        assert params_form["type"] == "form"
        assert params_form["step_id"] == "strategy_params"

        result_shadow = await flow.async_step_strategy_params(
            {
                STRATEGY_MPC: {
                    CONF_MPC_HORIZON_HOURS: 14.0,
                    CONF_MPC_PEAK_TARIFF_RATIO: 1.8,
                    CONF_MPC_CYCLE_PENALTY: 0.3,
                }
            }
        )
        assert result_shadow["type"] == "create_entry"
        assert result_shadow["data"][CONF_CONTROL_STRATEGY] == STRATEGY_HEURISTIC
        assert result_shadow["data"][CONF_SHADOW_STRATEGY_ENABLED] is True
        assert result_shadow["data"][CONF_MPC_HORIZON_HOURS] == 14.0
        assert result_shadow["data"][CONF_MPC_PEAK_TARIFF_RATIO] == 1.8
        assert result_shadow["data"][CONF_MPC_CYCLE_PENALTY] == 0.3

        # Active MPC opens strategy_params even without shadow selected
        mpc_form = await flow.async_step_strategy_select(
            {
                CONF_CONTROL_STRATEGY: STRATEGY_MPC,
                "shadow_strategies": [],
            }
        )
        assert mpc_form["type"] == "form"
        assert mpc_form["step_id"] == "strategy_params"

    asyncio.run(_run())
