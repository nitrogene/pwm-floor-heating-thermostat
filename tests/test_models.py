"""Unit tests for pluggable thermal models (base, Gamma1DModel, Rc2NodeModel)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.pwm_floor_heating_thermostat.models import (
    MODEL_REGISTRY,
    Gamma1DModel,
    ModelObservation,
    Rc2NodeModel,
)


def test_registry_contains_both_models() -> None:
    """Both gamma_1d and rc_2node should be registered in MODEL_REGISTRY."""
    assert "gamma_1d" in MODEL_REGISTRY
    assert "rc_2node" in MODEL_REGISTRY


def test_rc2_predict_trajectory_off_vs_on_without_mutating_state() -> None:
    """predict_trajectory must differentiate u=0 vs u=1 and never mutate observer state."""
    model = Rc2NodeModel(
        p_chauffe=0.88685,
        a=0.0642,
        b=0.07704,
        k_ext=0.02629,
        lookahead_hours=2.25,
    )
    t0 = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    obs = ModelObservation(
        now_utc=t0,
        room_temp=18.8,
        outdoor_temp=0.0,
        heater_active=False,
        window_open=False,
        in_post_airing_recovery=False,
    )
    snap0 = model.update(obs)
    assert snap0.slab_temp_est is not None
    slab_before = model.dump_state()["t_slab"]

    traj_off = model.predict_trajectory(obs, horizon_hours=4.0, u_profile=0.0, dt_minutes=5.0)
    traj_on = model.predict_trajectory(obs, horizon_hours=4.0, u_profile=1.0, dt_minutes=5.0)

    assert len(traj_off) == 48
    assert len(traj_on) == 48
    assert traj_on[-1] > traj_off[-1] + 0.3
    # State must remain untouched by predict_trajectory
    assert model.dump_state()["t_slab"] == slab_before


def test_rc2_observer_tracks_heating_and_persists_state() -> None:
    """Observer should raise estimated slab temp during heating and round-trip dump/restore."""
    model = Rc2NodeModel()
    t0 = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    slab_vals: list[float] = []

    for step in range(36):  # 3 hours at 5-min steps
        ts = t0 + timedelta(minutes=5 * step)
        obs = ModelObservation(
            now_utc=ts,
            room_temp=18.5 + 0.015 * step,
            outdoor_temp=0.0,
            heater_active=True,
            window_open=False,
            in_post_airing_recovery=False,
        )
        snap = model.update(obs)
        assert snap.slab_temp_est is not None
        slab_vals.append(snap.slab_temp_est)

    assert slab_vals[-1] > slab_vals[0] + 1.0

    dumped = model.dump_state()
    restored = Rc2NodeModel()
    restored.restore_state(dumped)
    assert restored.dump_state() == dumped


def test_rc2_window_open_skips_rms_pollution() -> None:
    """Error samples during or shortly after window opening must not pollute 24h RMS."""
    model = Rc2NodeModel(lookahead_hours=2.0)
    t0 = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)

    for step in range(25):  # 2h05m pre-window
        ts = t0 + timedelta(minutes=5 * step)
        model.update(
            ModelObservation(
                now_utc=ts,
                room_temp=19.0,
                outdoor_temp=2.0,
                heater_active=False,
                window_open=False,
                in_post_airing_recovery=False,
            )
        )

    # Window opens and drops room temperature sharply
    for step in range(25, 31):
        ts = t0 + timedelta(minutes=5 * step)
        snap = model.update(
            ModelObservation(
                now_utc=ts,
                room_temp=17.2,
                outdoor_temp=2.0,
                heater_active=False,
                window_open=True,
                in_post_airing_recovery=False,
            )
        )

    # Shortly after window closes, RMS should remain clean (None or unaffected by -1.8°C drop)
    snap_after = model.update(
        ModelObservation(
            now_utc=t0 + timedelta(minutes=5 * 32),
            room_temp=17.5,
            outdoor_temp=2.0,
            heater_active=False,
            window_open=False,
            in_post_airing_recovery=False,
        )
    )
    assert snap_after.model_error_rms is None or snap_after.model_error_rms < 0.3
    assert snap.filtered_temp == 17.2


def test_rc2_from_physical_params_and_forecast_trajectory() -> None:
    """from_physical_params and outdoor_forecast_hourly should produce valid trajectories."""
    model = Rc2NodeModel.from_physical_params(
        power_watts=6500.0,
        heat_loss_wk=140.0,
        thermal_capacity_kwh_k=11.0,
        dead_time_hours=2.25,
    )
    t0 = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    forecast = [(t0 + timedelta(hours=h), -4.0) for h in range(1, 5)]
    obs_cold = ModelObservation(
        now_utc=t0,
        room_temp=19.0,
        outdoor_temp=2.0,
        heater_active=False,
        window_open=False,
        in_post_airing_recovery=False,
        outdoor_forecast_hourly=forecast,
    )
    obs_mild = ModelObservation(
        now_utc=t0,
        room_temp=19.0,
        outdoor_temp=2.0,
        heater_active=False,
        window_open=False,
        in_post_airing_recovery=False,
        outdoor_forecast_hourly=[(t0 + timedelta(hours=h), 10.0) for h in range(1, 5)],
    )
    traj_cold = model.predict_trajectory(obs_cold, horizon_hours=4.0, u_profile=0.0)
    traj_mild = model.predict_trajectory(obs_mild, horizon_hours=4.0, u_profile=0.0)
    assert traj_cold[-1] < traj_mild[-1]


def test_gamma1d_model_parity_and_trajectory() -> None:
    """Gamma1DModel should track pulses, compute projections, and round-trip state."""
    model = Gamma1DModel(
        power_watts=6500.0,
        heat_loss_wk=140.0,
        thermal_capacity_kwh_k=11.0,
        dead_time_hours=2.25,
    )
    t0 = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)

    for step in range(12):  # 1 hour heating
        ts = t0 + timedelta(minutes=5 * step)
        snap = model.update(
            ModelObservation(
                now_utc=ts,
                room_temp=18.5,
                outdoor_temp=0.0,
                heater_active=True,
                window_open=False,
                in_post_airing_recovery=False,
            )
        )

    assert snap.slab_energy_in_transit_kwh is not None
    assert snap.slab_energy_in_transit_kwh > 4.0
    assert snap.projected_temp is not None

    obs_now = ModelObservation(
        now_utc=t0 + timedelta(minutes=60),
        room_temp=18.5,
        outdoor_temp=0.0,
        heater_active=False,
        window_open=False,
        in_post_airing_recovery=False,
    )
    traj_off = model.predict_trajectory(obs_now, horizon_hours=2.25, u_profile=0.0)
    traj_on = model.predict_trajectory(obs_now, horizon_hours=2.25, u_profile=1.0)
    assert traj_on[-1] > traj_off[-1]

    dumped = model.dump_state()
    restored = Gamma1DModel()
    restored.restore_state(dumped)
    assert restored.dump_state() == dumped


def test_config_flow_two_step_for_rc2_and_one_step_for_gamma() -> None:
    """Selecting rc_2node (active or shadow) opens step 2 rc2_params; gamma_1d stays 1-step."""
    import asyncio

    from custom_components.pwm_floor_heating_thermostat.config_flow import (
        PwmFloorHeatingConfigFlow,
    )
    from custom_components.pwm_floor_heating_thermostat.const import (
        CONF_ACTIVE_MODEL,
        CONF_HEATER,
        CONF_OUTDOOR_SENSOR,
        CONF_RC2_A,
        CONF_RC2_B,
        CONF_RC2_K_EXT,
        CONF_RC2_P_CHAUFFE,
        CONF_SHADOW_MODELS,
        CONF_TARGET_SENSOR,
        CONF_WEATHER_ENTITY,
        MODEL_GAMMA_1D,
        MODEL_RC_2NODE,
    )

    async def _run() -> None:
        flow1 = PwmFloorHeatingConfigFlow()
        res1 = await flow1.async_step_user(
            user_input={
                "name": "Salon",
                CONF_TARGET_SENSOR: "sensor.temp_salon",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
                CONF_WEATHER_ENTITY: "weather.home",
                CONF_HEATER: "switch.comp_salon",
                CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                CONF_SHADOW_MODELS: [],
            }
        )
        assert res1["type"] == "create_entry"

        flow2 = PwmFloorHeatingConfigFlow()
        res2 = await flow2.async_step_user(
            user_input={
                "name": "Salon",
                CONF_TARGET_SENSOR: "sensor.temp_salon",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
                CONF_WEATHER_ENTITY: "weather.home",
                CONF_HEATER: "switch.comp_salon",
                CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                CONF_SHADOW_MODELS: [MODEL_RC_2NODE],
            }
        )
        assert res2["type"] == "form"
        assert res2["step_id"] == "rc2_params"

        res3 = await flow2.async_step_rc2_params(
            user_input={
                CONF_RC2_P_CHAUFFE: 0.88,
                CONF_RC2_A: 0.064,
                CONF_RC2_B: 0.077,
                CONF_RC2_K_EXT: 0.026,
            }
        )
        assert res3["type"] == "create_entry"
        assert res3["data"][CONF_RC2_P_CHAUFFE] == 0.88
        assert res3["data"][CONF_SHADOW_MODELS] == [MODEL_RC_2NODE]

    asyncio.run(_run())


def test_thermostat_runs_shadow_rc2_and_exposes_shadow_sensors() -> None:
    """Thermostat with gamma_1d active and rc_2node shadow populates shadow sensors & Store."""
    import asyncio
    from unittest.mock import MagicMock

    from homeassistant.config_entries import MockConfigEntry

    from custom_components.pwm_floor_heating_thermostat.climate import (
        PwmFloorHeatingThermostat,
    )
    from custom_components.pwm_floor_heating_thermostat.const import (
        CONF_ACTIVE_MODEL,
        CONF_HEATER,
        CONF_OUTDOOR_SENSOR,
        CONF_SHADOW_MODELS,
        CONF_TARGET_SENSOR,
        CONF_WEATHER_ENTITY,
        DOMAIN,
        MODEL_GAMMA_1D,
        MODEL_RC_2NODE,
    )
    from custom_components.pwm_floor_heating_thermostat.coordinator import (
        PwmThermostatCoordinator,
    )
    from custom_components.pwm_floor_heating_thermostat.sensor import (
        async_setup_entry as sensor_async_setup_entry,
    )

    async def _run() -> None:
        hass = MagicMock()
        hass.data = {}
        entry = MockConfigEntry(
            entry_id="test_salon_entry",
            title="Salon",
            data={
                "name": "Salon",
                CONF_TARGET_SENSOR: "sensor.temp_salon",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
                CONF_WEATHER_ENTITY: "weather.home",
                CONF_HEATER: "switch.comp_salon",
                CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                CONF_SHADOW_MODELS: [MODEL_RC_2NODE],
            },
        )
        thermostat = PwmFloorHeatingThermostat(hass, {**entry.data}, entry.entry_id)
        thermostat._cur_temp = 18.8
        thermostat._outdoor_temp = 1.0
        thermostat._update_trajectory_projection(datetime(2026, 12, 12, 10, 0, tzinfo=UTC))

        assert MODEL_RC_2NODE in thermostat._shadow_snapshots
        snap = thermostat._shadow_snapshots[MODEL_RC_2NODE]
        assert snap.projected_temp is not None
        assert snap.slab_temp_est is not None

        persisted = thermostat._build_persisted_state()
        assert MODEL_RC_2NODE in persisted["shadow_models_state"]

        # Verify dynamic shadow sensors are added by sensor.py
        coord = PwmThermostatCoordinator(hass, entry)
        coord.register_thermostat(thermostat)
        hass.data[DOMAIN] = {entry.entry_id: coord}
        added: list = []
        await sensor_async_setup_entry(hass, entry, added.extend)
        keys = [e.entity_description.key for e in added]
        assert "shadow_rc_2node_projected_temp" in keys
        assert "shadow_rc_2node_slab_temp_est" in keys

    asyncio.run(_run())


def test_rc2_slab_power_not_overwritten_by_pulse_recording() -> None:
    """When rc_2node is active, _record_slab_energy_pulse must not overwrite _slab_power_w."""
    from unittest.mock import MagicMock

    from homeassistant.config_entries import MockConfigEntry

    from custom_components.pwm_floor_heating_thermostat.climate import (
        PwmFloorHeatingThermostat,
    )
    from custom_components.pwm_floor_heating_thermostat.const import (
        CONF_ACTIVE_MODEL,
        CONF_HEATER,
        CONF_OUTDOOR_SENSOR,
        CONF_TARGET_SENSOR,
        CONF_WEATHER_ENTITY,
        MODEL_RC_2NODE,
    )

    hass = MagicMock()
    hass.data = {}
    entry = MockConfigEntry(
        entry_id="test_rc2_slab_power",
        title="Salon",
        data={
            "name": "Salon",
            CONF_TARGET_SENSOR: "sensor.temp_salon",
            CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
            CONF_WEATHER_ENTITY: "weather.home",
            CONF_HEATER: "switch.comp_salon",
            CONF_ACTIVE_MODEL: MODEL_RC_2NODE,
        },
    )
    thermostat = PwmFloorHeatingThermostat(hass, {**entry.data}, entry.entry_id)
    thermostat._cur_temp = 19.0
    thermostat._outdoor_temp = 5.0
    t0 = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
    thermostat._update_trajectory_projection(t0)

    rc2_slab_power = thermostat._slab_power_w
    assert rc2_slab_power > 0.0

    # Recording a pulse must preserve the RC2-computed slab_power_w instead of zeroing it via Gamma 1D
    thermostat._record_slab_energy_pulse(t0 + timedelta(minutes=1))
    assert thermostat._slab_power_w == rc2_slab_power


def test_rc2_predict_trajectory_uses_smoothed_room_est() -> None:
    """predict_trajectory should start from smoothed _t_room_est rather than quantized room_temp."""
    model = Rc2NodeModel(
        p_chauffe=0.88685,
        a=0.0642,
        b=0.07704,
        k_ext=0.02629,
        lookahead_hours=2.25,
    )
    t0 = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
    # Initialize at 19.0°C
    model.update(
        ModelObservation(
            now_utc=t0,
            room_temp=19.0,
            outdoor_temp=5.0,
            heater_active=False,
            window_open=False,
            in_post_airing_recovery=False,
        )
    )
    # Step quantized sensor by +0.1°C after 1 min; _t_room_est changes smoothly (< 0.1°C)
    obs_step = ModelObservation(
        now_utc=t0 + timedelta(minutes=1),
        room_temp=19.1,
        outdoor_temp=5.0,
        heater_active=False,
        window_open=False,
        in_post_airing_recovery=False,
    )
    snap = model.update(obs_step)
    assert snap.filtered_temp is not None
    assert snap.filtered_temp < 19.05
    traj = model.predict_trajectory(obs_step, horizon_hours=2.25, u_profile=0.0, dt_minutes=5.0)
    # First step must stay anchored near filtered_temp (~19.01), not jump to raw 19.1
    assert traj[0] < 19.06


def test_polymorphic_factory_and_metadata() -> None:
    """create_thermal_model and get_model_class resolve registered models without concrete branching."""
    from custom_components.pwm_floor_heating_thermostat.models import (
        create_thermal_model,
        get_model_class,
    )

    gamma = create_thermal_model("gamma_1d", {"heat_loss_wk": 75.0, "thermal_capacity_kwh_k": 5.5})
    rc2 = create_thermal_model("rc_2node", {"heat_loss_wk": 120.0, "rc2_p_chauffe": 0.9, "rc2_a": 0.06, "rc2_b": 0.08, "rc2_k_ext": 0.025})

    assert isinstance(gamma, Gamma1DModel)
    assert isinstance(rc2, Rc2NodeModel)
    assert get_model_class("gamma_1d").supports_slab_temp is False
    assert get_model_class("rc_2node").supports_slab_temp is True
    assert get_model_class("rc_2node").short_label == "RC2"


def test_climate_always_uses_active_model_and_migrates_legacy_gamma_store() -> None:
    """PwmFloorHeatingThermostat instantiates Gamma1DModel (never None) and migrates pre-v0.9 top-level Store."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    from custom_components.pwm_floor_heating_thermostat.climate import PwmFloorHeatingThermostat

    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    hass = MagicMock()
    hass.states.get.return_value = None
    hass.data = {}

    t = PwmFloorHeatingThermostat(
        hass,
        {
            "name": "Salon",
            "target_sensor": "sensor.salon_temp",
            "outdoor_sensor": "sensor.outdoor_temp",
            "weather_entity": "weather.home",
        },
    )
    assert isinstance(t._active_model, Gamma1DModel)

    legacy_store = {
        "filtered_temp": 19.3,
        "temp_derivative": 0.12,
        "derivative_smooth": 0.10,
        "observer_last_update": (now - timedelta(minutes=2)).isoformat(),
        "slab_energy_pulses": [[(now - timedelta(minutes=20)).isoformat(), 2.5]],
        "projection_history": [[(now - timedelta(hours=1)).isoformat(), 19.4]],
        "model_error_history": [[(now - timedelta(hours=1)).isoformat(), 0.25]],
    }
    mock_store = MagicMock()
    mock_store.async_load = AsyncMock(return_value=legacy_store)
    t._state_store = mock_store

    with patch("custom_components.pwm_floor_heating_thermostat.climate.dt_util.utcnow", return_value=now):
        asyncio.run(t._async_restore_persisted_store())

    assert t._filtered_temp == 19.3
    assert t._model_error_rms == 0.25
    assert t._slab_energy_in_transit_kwh > 2.0


def test_rc2_consistent_c_slab_between_snapshot_and_energy_need() -> None:
    """_build_snapshot and estimate_energy_need_kwh must share _c_slab_kwh_k = P_kw / p_chauffe."""
    # Bureau-like parameters where C_room*(b/a) != P_kw/p_chauffe
    model = Rc2NodeModel(
        p_chauffe=0.51185,
        a=0.01238,
        b=0.09225,
        k_ext=0.01363,
        power_watts=3250.0,
        heat_loss_wk=19.0,
        lookahead_hours=1.75,
    )
    t0 = datetime(2026, 12, 17, 20, 0, tzinfo=UTC)
    obs = ModelObservation(
        now_utc=t0,
        room_temp=19.0,
        outdoor_temp=5.0,
        heater_active=False,
        window_open=False,
        in_post_airing_recovery=False,
    )
    model.update(obs)
    # Force slab +2.0°C above equilibrium at 19.0°C
    t_slab_eq = 19.0 + (0.01363 / 0.09225) * (19.0 - 5.0)
    model._t_slab = t_slab_eq + 2.0

    snap = model._build_snapshot(obs)
    expected_c_slab = (3250.0 / 1000.0) / 0.51185
    assert snap.slab_energy_in_transit_kwh == round(expected_c_slab * 2.0, 2)

    # Energy need over 1h at constant 5°C: gross = 0.019*(19-5)*1 = 0.266 kWh < stored_excess (~12.7 kWh) -> 0.0
    # At +20h with 19-5=14°C delta: gross = 0.266 * 20 = 5.32; stored = expected_c_slab * 2.0 (~12.70)
    # With 60h: gross = 0.266 * 60 = 15.96 kWh; net must equal 15.96 - expected_c_slab * 2.0
    need = model.estimate_energy_need_kwh(obs, target_temp=19.0, horizon_hours=60.0)
    expected_gross = (19.0 * 14.0 / 1000.0) * 60.0
    assert abs(need - round(expected_gross - expected_c_slab * 2.0, 3)) < 1e-3

    # Fallback with outdoor_temp=None and outdoor_forecast_hourly must match outdoor_temp=5.0
    obs_no_ext = ModelObservation(
        now_utc=t0,
        room_temp=19.0,
        outdoor_temp=None,
        heater_active=False,
        window_open=False,
        in_post_airing_recovery=False,
        outdoor_forecast_hourly=[(t0, 5.0)],
    )
    snap_fc = model._build_snapshot(obs_no_ext)
    assert snap_fc.slab_energy_in_transit_kwh == snap.slab_energy_in_transit_kwh


def test_rc2_ignores_mode_b_online_calibration() -> None:
    """Rc2NodeModel must not allow Mode B sync_calibration to distort heat_loss_wk (M-14)."""
    model = Rc2NodeModel(heat_loss_wk=140.0)
    assert model.supports_online_calibration is False
    model.sync_calibration(effective_heat_loss_wk=90.0, effective_dead_time_hours=1.5)
    assert model._heat_loss_wk == 140.0
    assert model.lookahead_hours == 2.25


def test_rc2_free_gain_observer_tracks_and_decays_in_trajectory() -> None:
    """Rc2NodeModel should track slow _free_gain_w, persist it, and decay it in predict_trajectory (M-16)."""
    model = Rc2NodeModel(
        p_chauffe=0.88685,
        a=0.0642,
        b=0.07704,
        k_ext=0.02629,
        heat_loss_wk=140.0,
        lookahead_hours=2.25,
    )
    t0 = datetime(2026, 12, 17, 13, 0, tzinfo=UTC)
    for step in range(15):
        ts = t0 + timedelta(minutes=5 * step)
        # Room warms up despite compressor OFF (solar gain)
        snap = model.update(
            ModelObservation(
                now_utc=ts,
                room_temp=19.0 + 0.08 * step,
                outdoor_temp=5.0,
                heater_active=False,
                window_open=False,
                in_post_airing_recovery=False,
            )
        )
    assert snap.free_gain_w is not None
    assert snap.free_gain_w > 50.0

    dumped = model.dump_state()
    assert dumped["free_gain_w"] > 50.0
    restored = Rc2NodeModel()
    restored.restore_state(dumped)
    assert restored._free_gain_w == dumped["free_gain_w"]


def test_strategy_mpc_trajectory_peak_and_off_peak() -> None:
    """evaluate_heating_strategy should use predict_trajectory_fn for Peak & Off-Peak MPC (M-13)."""
    from custom_components.pwm_floor_heating_thermostat.const import (
        DECISION_ANTICIPATED_DROP,
        DECISION_ENERGY_BALANCE_SATISFIED,
        FSM_IDLE,
    )
    from custom_components.pwm_floor_heating_thermostat.strategy import (
        StrategyContext,
        evaluate_heating_strategy,
    )

    now = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)
    base_kwargs = dict(
        now_utc=now,
        cur_temp=19.0,
        target_temp=19.0,
        projected_temp=18.9,  # +theta looks fine, but trajectory drops later
        derivative_smooth=-0.05,
        model_error_rms=0.10,
        effective_dead_time=2.0,
        effective_capacity_kwh_k=12.0,
        outdoor_ref=4.0,
        off_peak_active=False,
        t_hc_end=None,
        hours_until_next_hc=8.0,
        forecast_energy_need_24h_kwh=30.0,
        net_energy_needed_kwh=4.0,  # meaningful deficit before HC (0.33°C >= 0.25°C)
        planned_heating_hours=0.8,
        e_transit_kwh=0.0,
        fsm_state=FSM_IDLE,
        cycle_start_time=None,
        cycle_start_decision_key=None,
        last_stop_time=None,
        last_stop_decision_key=None,
        min_cycle_duration=timedelta(minutes=30),
        min_off_duration=timedelta(minutes=15),
        peak_max_run_duration=timedelta(minutes=90),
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

    # 1. Free trajectory drops to 18.6°C (< 19.0 - 0.25) before HC, pulse stays <= 19.4°C -> should heat
    dec = evaluate_heating_strategy(
        StrategyContext(
            **base_kwargs,
            predict_trajectory_fn=lambda h, u=0.0, dt=15.0: (
                [18.9, 18.6] if u == 0.0 else [19.1, 19.4]
            ),
        )
    )
    assert dec.should_heat is True
    assert dec.decision_key == DECISION_ANTICIPATED_DROP

    # 2. Same free drop, but pulse would overshoot >= 20.0°C -> skipped
    dec_ov = evaluate_heating_strategy(
        StrategyContext(
            **base_kwargs,
            predict_trajectory_fn=lambda h, u=0.0, dt=15.0: (
                [18.9, 18.6] if u == 0.0 else [19.5, 20.1]
            ),
        )
    )
    assert dec_ov.should_heat is False
    assert dec_ov.decision_key == DECISION_ENERGY_BALANCE_SATISFIED

    # 3. Off-peak: free coast reaches >= 19.4°C at HC end -> satisfied
    hc_kwargs = dict(base_kwargs)
    hc_kwargs.update(
        off_peak_active=True,
        t_hc_end=now + timedelta(hours=4),
        net_energy_needed_kwh=5.0,
        planned_heating_hours=1.0,
    )
    dec_hc = evaluate_heating_strategy(
        StrategyContext(
            **hc_kwargs,
            predict_trajectory_fn=lambda h, u=0.0, dt=15.0: [19.1, 19.3, 19.45],
        )
    )
    assert dec_hc.should_heat is False
    assert dec_hc.decision_key == DECISION_ENERGY_BALANCE_SATISFIED



