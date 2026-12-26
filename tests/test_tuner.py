"""Unit tests for the shared Nelder-Mead auto-tuner and eligibility checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.pwm_floor_heating_thermostat.models.base import ModelObservation
from custom_components.pwm_floor_heating_thermostat.models.gamma_1d import Gamma1DModel
from custom_components.pwm_floor_heating_thermostat.models.rc_2node import Rc2NodeModel
from custom_components.pwm_floor_heating_thermostat.models.tuner import (
    check_eligibility,
    nelder_mead,
    resample_series_to_observations,
    tune_model,
)


def _generate_synthetic_rc2_observations(
    days: int = 8,
    p_chauffe: float = 0.85,
    a: float = 0.06,
    b: float = 0.08,
    k_ext: float = 0.025,
) -> list[ModelObservation]:
    """Generate synthetic 5-min observations from a ground-truth RC 2-node plant."""
    t0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)
    steps = days * 24 * 12
    dt_h = 5.0 / 60.0
    t_slab = 22.0
    t_room = 19.0
    t_ext = 4.0
    obs_list: list[ModelObservation] = []

    for step in range(steps):
        now = t0 + timedelta(minutes=5 * step)
        # Daily off-peak heating block (4h) + afternoon top-up (1.5h)
        hour = now.hour + now.minute / 60.0
        heater_on = (1.0 <= hour < 5.0) or (15.0 <= hour < 16.5)
        u = 1.0 if heater_on else 0.0
        t_slab += dt_h * (p_chauffe * u - a * (t_slab - t_room))
        t_room += dt_h * (b * (t_slab - t_room) - k_ext * (t_room - t_ext))
        obs_list.append(
            ModelObservation(
                now_utc=now,
                room_temp=round(t_room, 3),
                outdoor_temp=t_ext,
                heater_active=heater_on,
            )
        )
    return obs_list


def test_nelder_mead_bounded_quadratic():
    """Verify bounded Nelder-Mead finds minimum inside box constraints."""
    best_x, best_f = nelder_mead(
        lambda v: (v[0] - 2.5) ** 2 + (v[1] + 1.0) ** 2,
        x0=[0.5, 0.5],
        bounds=[(0.0, 5.0), (0.0, 5.0)],
        max_iter=100,
    )
    assert abs(best_x[0] - 2.5) < 0.05
    assert abs(best_x[1] - 0.0) < 0.05
    assert best_f < 1.01


def test_check_eligibility_thresholds():
    """Verify eligibility rejects insufficient days, cycles, heating, or delta-T."""
    t0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)

    # 2 days only -> insufficient_days for min_days=7
    short_obs = [
        ModelObservation(t0 + timedelta(minutes=5 * i), 19.0, 5.0, i % 40 < 10)
        for i in range(2 * 24 * 12)
    ]
    rep_short = check_eligibility(short_obs, min_days=7)
    assert not rep_short.eligible
    assert rep_short.reason_key == "insufficient_days"

    # 8 days with no cycles -> insufficient_cycles
    no_cycle_obs = [
        ModelObservation(t0 + timedelta(minutes=5 * i), 19.0, 5.0, False)
        for i in range(8 * 24 * 12)
    ]
    rep_no_cyc = check_eligibility(no_cycle_obs, min_days=7)
    assert not rep_no_cyc.eligible
    assert rep_no_cyc.reason_key == "insufficient_cycles"

    # 8 days with warm outdoor temp (delta_t = 1°C) -> insufficient_delta_t
    warm_obs = [
        ModelObservation(t0 + timedelta(minutes=5 * i), 19.0, 18.0, (i % 60) < 12)
        for i in range(8 * 24 * 12)
    ]
    rep_warm = check_eligibility(warm_obs, min_days=7)
    assert not rep_warm.eligible
    assert rep_warm.reason_key == "insufficient_delta_t"


def test_tune_rc2_reduces_rms_from_perturbed_initial_guess():
    """Verify shared tuner improves RC2 parameters on synthetic plant history."""
    obs = _generate_synthetic_rc2_observations(days=8)
    elig = check_eligibility(obs, min_days=7)
    assert elig.eligible is True

    # Perturbed starting guess inside floor-heating bounds
    initial = {
        "rc2_p_chauffe": 0.45,
        "rc2_a": 0.13,
        "rc2_b": 0.25,
        "rc2_k_ext": 0.05,
    }
    res = tune_model(
        Rc2NodeModel,
        initial,
        context={"dead_time_hours": 2.25, "power_watts": 6500.0, "heat_loss_wk": 140.0},
        observations=obs,
        min_days=7,
        max_iter=60,
    )
    assert res.eligibility.eligible is True
    assert res.rms_before is not None and res.rms_after is not None
    assert res.improved is True
    assert res.rms_after < res.rms_before


def test_gamma1d_tunable_spec_and_resample():
    """Verify Gamma1DModel tunable spec and sparse series resampling."""
    assert len(Gamma1DModel.tunable_params()) == 3
    t0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)
    obs = resample_series_to_observations(
        room_series=[(t0, 19.0), (t0 + timedelta(minutes=15), 19.2)],
        outdoor_series=[(t0, 4.0)],
        heater_series=[(t0, True), (t0 + timedelta(minutes=10), False)],
        window_series=[(t0, False)],
        start_utc=t0,
        end_utc=t0 + timedelta(minutes=20),
        step_minutes=5,
    )
    assert len(obs) == 5
    assert obs[0].heater_active is True
    assert obs[2].heater_active is False
    assert obs[3].room_temp == 19.2


def test_gamma1d_tunes_with_fixed_eval_horizon():
    """Verify Gamma1DModel tunes (H, C_eff, theta) at fixed eval_horizon_hours."""
    obs = _generate_synthetic_rc2_observations(days=8)
    m_fixed = Gamma1DModel.from_tunable_params(
        {"heat_loss_wk": 120.0, "thermal_capacity_kwh_k": 10.0, "dead_time_hours": 1.0},
        context={"dead_time_hours": 2.25, "power_watts": 6500.0},
    )
    assert m_fixed.lookahead_hours == 2.25
    assert m_fixed._effective_dead_time == 1.0

    res = tune_model(
        Gamma1DModel,
        {"heat_loss_wk": 90.0, "thermal_capacity_kwh_k": 8.0, "dead_time_hours": 1.5},
        context={"dead_time_hours": 2.25, "power_watts": 6500.0, "kalata_process_noise": 0.003},
        observations=obs,
        min_days=7,
        max_iter=35,
    )
    assert res.eligibility.eligible is True
    assert res.rms_before is not None and res.rms_after is not None


def test_rc2_tuning_penalty_blocks_unphysical_regimes():
    """Verify RC2 tuning_penalty is 0 for healthy slabs and >0 when a > b or C_slab < 3.5."""
    ctx_3250 = {"power_watts": 3250.0}
    healthy = {"rc2_p_chauffe": 0.49, "rc2_a": 0.012, "rc2_b": 0.091, "rc2_k_ext": 0.013}
    assert Rc2NodeModel.tuning_penalty(healthy, ctx_3250) == 0.0

    unphysical_chambre = {
        "rc2_p_chauffe": 1.5,
        "rc2_a": 0.0708,
        "rc2_b": 0.0522,
        "rc2_k_ext": 0.0147,
    }
    assert Rc2NodeModel.tuning_penalty(unphysical_chambre, ctx_3250) > 0.3


def test_out_of_sample_train_val_split_and_confidence():
    """Verify chronological train/validation split, confidence tiers, and overfitting rejection."""
    from unittest.mock import patch

    from custom_components.pwm_floor_heating_thermostat.models.tuner import (
        EligibilityReport,
        compute_tuning_confidence,
        evaluate_model_train_val_rms,
    )

    obs = _generate_synthetic_rc2_observations(days=8)
    split_ts = obs[int(len(obs) * 0.75)].now_utc
    true_params = {
        "rc2_p_chauffe": 0.85,
        "rc2_a": 0.06,
        "rc2_b": 0.08,
        "rc2_k_ext": 0.025,
    }
    ctx = {"dead_time_hours": 2.25, "power_watts": 6500.0, "heat_loss_wk": 140.0}

    rms_tr, rms_val = evaluate_model_train_val_rms(
        Rc2NodeModel, true_params, ctx, obs, split_ts=split_ts
    )
    assert rms_tr is not None and rms_val is not None
    assert rms_tr < 0.08
    assert rms_val < 0.08

    # Confidence tier rules
    rich_elig = EligibilityReport(True, None, 10.0, 8, 24.0, 12.0, 2000)
    assert compute_tuning_confidence(0.10, 0.14, True, rich_elig) == "high"
    assert compute_tuning_confidence(0.10, 0.25, True, rich_elig) == "medium"
    # Large generalization gap (overfitting) -> low confidence
    assert compute_tuning_confidence(0.08, 0.26, True, rich_elig) == "low"
    assert compute_tuning_confidence(0.10, 0.12, False, rich_elig) == "low"

    # Out-of-sample guard: if train improves (0.40 -> 0.15) but validation worsens (0.30 -> 0.35), improved=False
    with (
        patch(
            "custom_components.pwm_floor_heating_thermostat.models.tuner.evaluate_model_train_val_rms",
            side_effect=[(0.40, 0.30), (0.15, 0.35)],
        ),
        patch(
            "custom_components.pwm_floor_heating_thermostat.models.tuner.nelder_mead",
            return_value=([0.85, 0.06, 0.08, 0.025], 0.15),
        ),
    ):
        res_overfit = tune_model(Rc2NodeModel, true_params, ctx, obs, min_days=7, max_iter=5)
        assert res_overfit.improved is False
        assert res_overfit.validation_rms_before == 0.3
        assert res_overfit.validation_rms_after == 0.35
        assert res_overfit.confidence == "low"
