"""Tests for per-zone finite-horizon MPC and Shadow Strategy comparison."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.pwm_floor_heating_thermostat import (
    config_flow as config_flow_mod,
)
from custom_components.pwm_floor_heating_thermostat.config_flow import (
    PwmFloorHeatingOptionsFlowHandler,
)
from custom_components.pwm_floor_heating_thermostat.const import (
    CONF_CONTROL_STRATEGY,
    CONF_MPC_CYCLE_PENALTY,
    CONF_MPC_ENERGY_WEIGHT,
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
from custom_components.pwm_floor_heating_thermostat.models.gamma_1d import Gamma1DModel
from custom_components.pwm_floor_heating_thermostat.models.rc_2node import Rc2NodeModel
from custom_components.pwm_floor_heating_thermostat.mpc import (
    _generate_candidate_profiles,
    build_off_peak_horizon_flags,
    evaluate_mpc_core,
)
from custom_components.pwm_floor_heating_thermostat.mpc_tuner import (
    MPC_PROFILE_BALANCED,
    MPC_PROFILE_COMFORT,
    MPC_PROFILE_ECO,
    MpcProfileMetrics,
    MpcTuneResult,
    tune_mpc_profiles,
)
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
    """OptionsFlow strategy_select mirrors model_select and gates MPC actions/params."""
    import asyncio

    async def _run() -> None:
        entry = MagicMock()
        entry.data = {}
        entry.options = {}
        flow = PwmFloorHeatingOptionsFlowHandler(entry)

        # Heuristic without shadow saves immediately without showing MPC menu/params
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

        # Heuristic with MPC shadow opens strategy_action menu
        action_menu = await flow.async_step_strategy_select(
            {
                CONF_CONTROL_STRATEGY: STRATEGY_HEURISTIC,
                "shadow_strategies": [STRATEGY_MPC],
            }
        )
        assert action_menu["type"] == "menu"
        assert action_menu["step_id"] == "strategy_action"
        assert action_menu["menu_options"] == [
            "strategy_params",
            "auto_tune_mpc_comfort",
            "auto_tune_mpc_balanced",
            "auto_tune_mpc_eco",
        ]

        params_form = await flow.async_step_strategy_params(None)
        assert params_form["type"] == "form"
        assert params_form["step_id"] == "strategy_params"

        result_shadow = await flow.async_step_strategy_params(
            {
                STRATEGY_MPC: {
                    CONF_MPC_HORIZON_HOURS: 14.0,
                    CONF_MPC_ENERGY_WEIGHT: 4.5,
                    CONF_MPC_PEAK_TARIFF_RATIO: 1.8,
                    CONF_MPC_CYCLE_PENALTY: 0.3,
                }
            }
        )
        assert result_shadow["type"] == "create_entry"
        assert result_shadow["data"][CONF_CONTROL_STRATEGY] == STRATEGY_HEURISTIC
        assert result_shadow["data"][CONF_SHADOW_STRATEGY_ENABLED] is True
        assert result_shadow["data"][CONF_MPC_HORIZON_HOURS] == 14.0
        assert result_shadow["data"][CONF_MPC_ENERGY_WEIGHT] == 4.5
        assert result_shadow["data"][CONF_MPC_PEAK_TARIFF_RATIO] == 1.8
        assert result_shadow["data"][CONF_MPC_CYCLE_PENALTY] == 0.3

        # Active MPC opens strategy_action menu even without shadow selected
        mpc_menu = await flow.async_step_strategy_select(
            {
                CONF_CONTROL_STRATEGY: STRATEGY_MPC,
                "shadow_strategies": [],
            }
        )
        assert mpc_menu["type"] == "menu"
        assert mpc_menu["step_id"] == "strategy_action"

    asyncio.run(_run())


def test_mpc_energy_weight_defers_peak_heating_when_raised() -> None:
    """A high mpc_energy_weight encourages deferring a borderline peak top-up to HC."""
    from dataclasses import replace

    base_ctx = _make_rc2_context(
        t_room=18.6,
        target=19.0,
        t_ext=2.0,
        off_peak_active=False,
        hours_until_next_hc=2.0,
    )
    low_energy_dec = evaluate_heating_strategy(
        replace(base_ctx, mpc_energy_weight=0.5, mpc_peak_tariff_ratio=1.5)
    )
    high_energy_dec = evaluate_heating_strategy(
        replace(base_ctx, mpc_energy_weight=15.0, mpc_peak_tariff_ratio=3.0)
    )
    assert low_energy_dec.should_heat is True
    assert high_energy_dec.should_heat is False


def test_mpc_tuner_returns_pareto_profiles_and_handles_short_history() -> None:
    """Replay MPC tuner rejects short history and produces 3 Pareto profiles on 3-day data."""
    t0 = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    short_obs = [
        ModelObservation(now_utc=t0 + timedelta(minutes=30 * i), room_temp=19.0, outdoor_temp=5.0, heater_active=False)
        for i in range(10)
    ]
    short_res = tune_mpc_profiles(Rc2NodeModel, {}, short_obs, min_days=3)
    assert short_res.eligible is False
    assert short_res.reason_key == "insufficient_days"

    obs_3d = [
        ModelObservation(
            now_utc=t0 + timedelta(minutes=30 * i),
            room_temp=19.0,
            outdoor_temp=4.0 + (2.0 if 10 <= (i // 2) % 24 <= 16 else -1.0),
            heater_active=False,
        )
        for i in range(3 * 48 + 1)
    ]
    res = tune_mpc_profiles(
        Rc2NodeModel,
        {"comfort_temp": 19.0, "off_peak_duration_hours": 8.0},
        obs_3d,
        min_days=3,
        selected_profile=MPC_PROFILE_ECO,
    )
    assert res.eligible is True
    assert set(res.profiles.keys()) == {
        MPC_PROFILE_COMFORT,
        MPC_PROFILE_BALANCED,
        MPC_PROFILE_ECO,
    }
    assert res.selected_profile == MPC_PROFILE_ECO
    assert res.current_metrics is not None
    assert (
        res.profiles[MPC_PROFILE_COMFORT].deficit_deg_hours
        <= res.profiles[MPC_PROFILE_ECO].deficit_deg_hours
    )


def test_options_flow_mpc_auto_tune_preview_not_saved_until_submit() -> None:
    """MPC Auto-Tune shows Pareto preview without mutating entry.options before submit."""
    import asyncio

    async def _run() -> None:
        entry = MagicMock()
        entry.data = {}
        entry.options = {CONF_MPC_ENERGY_WEIGHT: 3.0}
        flow = PwmFloorHeatingOptionsFlowHandler(entry)
        flow.hass = MagicMock()

        sample_pm = MpcProfileMetrics(
            params={
                CONF_MPC_HORIZON_HOURS: 12.0,
                CONF_MPC_ENERGY_WEIGHT: 4.5,
                CONF_MPC_PEAK_TARIFF_RATIO: 2.2,
                CONF_MPC_CYCLE_PENALTY: 0.4,
            },
            deficit_deg_hours=1.2,
            overshoot_deg_hours=0.5,
            total_heating_hours=10.0,
            off_peak_share_pct=78.5,
            cycles_per_day=2.5,
            rel_cost=11.1,
        )
        flow.hass.async_add_executor_job = AsyncMock(
            return_value=MpcTuneResult(
                eligible=True,
                reason_key=None,
                days_covered=7.0,
                selected_profile=MPC_PROFILE_BALANCED,
                before_params={CONF_MPC_ENERGY_WEIGHT: 3.0},
                profiles={
                    MPC_PROFILE_COMFORT: sample_pm,
                    MPC_PROFILE_BALANCED: sample_pm,
                    MPC_PROFILE_ECO: sample_pm,
                },
                current_metrics=sample_pm,
            )
        )

        await flow.async_step_strategy_select(
            {CONF_CONTROL_STRATEGY: STRATEGY_MPC, "shadow_strategies": []}
        )
        with patch.object(
            config_flow_mod,
            "async_load_history_observations",
            new=AsyncMock(return_value=[]),
        ):
            preview = await flow.async_step_auto_tune_mpc_balanced()

        assert preview["type"] == "form"
        assert preview["step_id"] == "strategy_params_tuned"
        assert "78.5%" in preview["description_placeholders"]["summary_table"]
        assert entry.options[CONF_MPC_ENERGY_WEIGHT] == 3.0

    asyncio.run(_run())


def test_predict_trajectories_batch_matches_sequential_rc2_and_gamma1d() -> None:
    """Batch trajectory predictors match sequential predict_trajectory identically."""
    now = datetime(2026, 1, 15, 2, 0, tzinfo=UTC)
    fc = [(now + timedelta(hours=h), 2.0 + 0.1 * h) for h in range(24)]
    obs = ModelObservation(
        now_utc=now,
        room_temp=18.5,
        outdoor_temp=2.0,
        heater_active=True,
        outdoor_forecast_hourly=fc,
    )
    profiles = [
        [0.0] * 16,
        [1.0] * 4 + [0.0] * 12,
        [0.0] * 6 + [1.0] * 4 + [0.0] * 6,
        [1.0] * 2 + [0.0] * 8 + [1.0] * 2 + [0.0] * 4,
    ]

    rc2 = Rc2NodeModel.from_physical_params(6500.0, 120.0, 10.0, 2.0)
    rc2.update(obs)
    rc2_batch = rc2.predict_trajectories_batch(obs, 8.0, profiles, dt_minutes=30.0)
    rc2_seq = [rc2.predict_trajectory(obs, 8.0, p, dt_minutes=30.0) for p in profiles]
    assert rc2_batch == rc2_seq

    g1d = Gamma1DModel(power_watts=6500.0, heat_loss_wk=120.0, thermal_capacity_kwh_k=10.0, dead_time_hours=2.0)
    g1d.update(obs)
    g1d.update(
        ModelObservation(
            now_utc=now + timedelta(minutes=15),
            room_temp=18.55,
            outdoor_temp=2.0,
            heater_active=True,
            outdoor_forecast_hourly=fc,
        )
    )
    g1d_batch = g1d.predict_trajectories_batch(obs, 8.0, profiles, dt_minutes=30.0)
    g1d_seq = [g1d.predict_trajectory(obs, 8.0, p, dt_minutes=30.0) for p in profiles]
    assert g1d_batch == g1d_seq


def test_mpc_candidates_respect_peak_max_run_duration_and_elapsed_time() -> None:
    """HP candidate blocks respect peak_max_steps while HC blocks may run up to max_steps."""
    # 12 steps HP followed by 8 steps HC
    flags = [False] * 12 + [True] * 8

    # OFF: peak blocks capped at peak_max_steps=2 (60m), HC blocks up to max_steps=6 (180m)
    cands_off = _generate_candidate_profiles(
        n_steps=20,
        min_steps=1,
        max_steps=6,
        is_running=False,
        lock_steps=0,
        min_off_wait_steps=0,
        off_peak_flags=flags,
        peak_max_steps=2,
    )
    for prof in cands_off:
        consec_hp = 0
        for u, is_hc in zip(prof, flags, strict=True):
            if u >= 0.5 and not is_hc:
                consec_hp += 1
                assert consec_hp <= 2
            else:
                consec_hp = 0
    # Ensure HC block > 2 steps IS still generated
    assert any(sum(prof[12:]) >= 4 for prof in cands_off)

    # RUNNING in HP with 1 step elapsed and peak_max_steps=2 -> at most 1 remaining HP step
    cands_run = _generate_candidate_profiles(
        n_steps=20,
        min_steps=1,
        max_steps=6,
        is_running=True,
        lock_steps=0,
        min_off_wait_steps=0,
        off_peak_flags=flags,
        peak_max_steps=2,
        elapsed_run_steps=1,
    )
    for prof in cands_run:
        # Initial run at step 0 cannot run 2 consecutive HP steps (1 elapsed + 2 = 3 > 2)
        assert not (prof[0] >= 0.5 and prof[1] >= 0.5)


def test_mpc_two_block_candidates_cover_hc_start_and_running_hp() -> None:
    """2-block schedules are generated both when starting in HC on long horizons and when running in HP."""
    # Starting in HC (6 steps HC + 26 steps HP = 16h horizon)
    flags_hc = [True] * 6 + [False] * 26
    cands_hc = _generate_candidate_profiles(
        n_steps=32,
        min_steps=1,
        max_steps=4,
        is_running=False,
        lock_steps=0,
        min_off_wait_steps=0,
        off_peak_flags=flags_hc,
        peak_max_steps=3,
    )
    # Must contain at least one 2-block profile: heating in HC (0..5) AND heating later in HP (6..31)
    assert any(sum(p[:6]) >= 1 and sum(p[6:]) >= 1 for p in cands_hc)

    # Running in HP with no HC in horizon -> must include stop-at-lock + future HP top-up
    flags_hp = [False] * 24
    cands_run_hp = _generate_candidate_profiles(
        n_steps=24,
        min_steps=1,
        max_steps=4,
        is_running=True,
        lock_steps=1,
        min_off_wait_steps=0,
        off_peak_flags=flags_hp,
        peak_max_steps=3,
        elapsed_run_steps=0,
    )
    assert any(p[0] == 1.0 and p[1] == 0.0 and sum(p[3:]) >= 1 for p in cands_run_hp)


def test_mpc_free_coast_tail_rollout_and_batch_callback() -> None:
    """MPC appends a zero-control diffusion tail and uses predict_trajectories_batch_fn when wired."""
    from dataclasses import replace

    ctx = _make_rc2_context(
        t_room=18.5,
        target=19.0,
        t_ext=2.0,
        off_peak_active=False,
        hours_until_next_hc=5.0,
    )
    recorded_horizons: list[float] = []
    recorded_tails: list[list[float]] = []

    def _spy_batch(horizon_h: float, profiles: list[list[float]], dt_min: float) -> list[list[float]]:
        recorded_horizons.append(horizon_h)
        # 6h control horizon = 12 steps; dead_time=2.0h -> 4 tail steps = 8h sim horizon
        for p in profiles:
            recorded_tails.append(p[12:])
        assert ctx.predict_trajectory_fn is not None
        return [ctx.predict_trajectory_fn(horizon_h, p, dt_min) for p in profiles]

    ctx_short = replace(
        ctx,
        mpc_horizon_hours=6.0,
        predict_trajectories_batch_fn=_spy_batch,
    )
    dec_batch = evaluate_mpc_core(ctx_short, 0.3)
    dec_seq = evaluate_mpc_core(replace(ctx_short, predict_trajectories_batch_fn=None), 0.3)

    assert recorded_horizons == [8.0]
    assert recorded_tails and all(tail == [0.0, 0.0, 0.0, 0.0] for tail in recorded_tails)
    assert dec_batch.should_heat == dec_seq.should_heat
    assert dec_batch.decision_reason == dec_seq.decision_reason

