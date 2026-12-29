"""Pure-Python replay-based Pareto auto-tuner for per-zone MPC weights."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .const import (
    CONF_COMFORT_TEMP,
    CONF_HARD_OVERSHOOT_MARGIN,
    CONF_MAX_CONTINUOUS_RUN_MINUTES,
    CONF_MIN_CYCLE_DURATION,
    CONF_MIN_OFF_CYCLE_DURATION,
    CONF_MPC_CYCLE_PENALTY,
    CONF_MPC_ENERGY_WEIGHT,
    CONF_MPC_HORIZON_HOURS,
    CONF_MPC_PEAK_TARIFF_RATIO,
    CONF_OFF_PEAK_COMFORT_MARGIN,
    CONF_OFF_PEAK_DURATION_HOURS,
    CONF_OUTDOOR_PRECHARGE_MAX_TEMP,
    CONF_PEAK_MAX_RUN_DURATION,
    CONF_RULE_B_MIN_THRESHOLD,
    CONF_THERMAL_RUNAWAY_DERIVATIVE,
    DEFAULT_COMFORT_SAFETY_DEFICIT,
    DEFAULT_HARD_OVERSHOOT_MARGIN,
    DEFAULT_MAX_CONTINUOUS_RUN_MINUTES,
    DEFAULT_MPC_CYCLE_PENALTY,
    DEFAULT_MPC_ENERGY_WEIGHT,
    DEFAULT_MPC_HORIZON_HOURS,
    DEFAULT_MPC_PEAK_TARIFF_RATIO,
    DEFAULT_OFF_PEAK_COMFORT_MARGIN,
    DEFAULT_OFF_PEAK_DURATION_HOURS,
    DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP,
    DEFAULT_RULE_B_MIN_THRESHOLD,
    DEFAULT_TARGET_TEMP,
    DEFAULT_THERMAL_RUNAWAY_DERIVATIVE,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
    STRATEGY_MPC,
)
from .models.base import ModelObservation, ThermalModelBase
from .mpc import MPC_STEP_HOURS, MPC_STEP_MINUTES, evaluate_mpc_core
from .strategy import StrategyContext

MPC_PROFILE_COMFORT = "comfort"
MPC_PROFILE_BALANCED = "balanced"
MPC_PROFILE_ECO = "eco"
MPC_PROFILE_KEYS = (MPC_PROFILE_COMFORT, MPC_PROFILE_BALANCED, MPC_PROFILE_ECO)

# Fixed reference tariff ratio used for apples-to-apples relative cost comparison
_REF_PEAK_TARIFF_RATIO = 1.5
_DEFAULT_HC_START_HOUR = 22
_DEFAULT_HC_START_MINUTE = 0
_MAX_ECO_EXTRA_DEFICIT_PER_DAY = 1.5

# Compact Pareto candidate grid spanning Comfort -> Balanced -> Eco / Off-Peak
MPC_CANDIDATE_GRID: tuple[dict[str, float], ...] = (
    {
        CONF_MPC_ENERGY_WEIGHT: 1.0,
        CONF_MPC_PEAK_TARIFF_RATIO: 1.2,
        CONF_MPC_CYCLE_PENALTY: 0.25,
    },
    {
        CONF_MPC_ENERGY_WEIGHT: 2.0,
        CONF_MPC_PEAK_TARIFF_RATIO: 1.5,
        CONF_MPC_CYCLE_PENALTY: 0.30,
    },
    {
        CONF_MPC_ENERGY_WEIGHT: 3.0,
        CONF_MPC_PEAK_TARIFF_RATIO: 1.8,
        CONF_MPC_CYCLE_PENALTY: 0.35,
    },
    {
        CONF_MPC_ENERGY_WEIGHT: 4.5,
        CONF_MPC_PEAK_TARIFF_RATIO: 2.2,
        CONF_MPC_CYCLE_PENALTY: 0.40,
    },
    {
        CONF_MPC_ENERGY_WEIGHT: 6.5,
        CONF_MPC_PEAK_TARIFF_RATIO: 2.6,
        CONF_MPC_CYCLE_PENALTY: 0.45,
    },
    {
        CONF_MPC_ENERGY_WEIGHT: 9.0,
        CONF_MPC_PEAK_TARIFF_RATIO: 3.0,
        CONF_MPC_CYCLE_PENALTY: 0.50,
    },
)


@dataclass(frozen=True, slots=True)
class MpcProfileMetrics:
    """Closed-loop replay metrics for a single MPC parameter candidate."""

    params: dict[str, float]
    deficit_deg_hours: float
    overshoot_deg_hours: float
    total_heating_hours: float
    off_peak_share_pct: float
    cycles_per_day: float
    rel_cost: float


@dataclass(frozen=True, slots=True)
class MpcTuneResult:
    """Outcome of a replay-based MPC Pareto auto-tuning run."""

    eligible: bool
    reason_key: str | None
    days_covered: float
    selected_profile: str
    before_params: dict[str, float]
    profiles: dict[str, MpcProfileMetrics]
    current_metrics: MpcProfileMetrics | None = None


def _resample_half_hourly(
    observations: list[ModelObservation],
) -> list[ModelObservation]:
    """Subsample valid observations onto an approximate 30-minute timeline."""
    valid = [
        o for o in observations if o.room_temp is not None and o.outdoor_temp is not None
    ]
    if not valid:
        return []
    valid.sort(key=lambda o: o.now_utc)
    resampled: list[ModelObservation] = [valid[0]]
    min_gap = timedelta(minutes=MPC_STEP_MINUTES - 1.0)
    for obs in valid[1:]:
        if obs.now_utc - resampled[-1].now_utc >= min_gap:
            resampled.append(obs)
    return resampled


def _off_peak_status(
    now_utc: datetime,
    hc_start_hour: int,
    hc_start_minute: int,
    hc_duration_hours: float,
) -> tuple[bool, datetime | None, float]:
    """Return (is_off_peak, t_hc_end, hours_until_next_hc) using UTC clock schedule."""
    hc_dur = max(1.0, min(16.0, float(hc_duration_hours)))
    start_today = now_utc.replace(
        hour=hc_start_hour, minute=hc_start_minute, second=0, microsecond=0
    )
    candidates = [
        start_today - timedelta(days=1),
        start_today,
        start_today + timedelta(days=1),
    ]
    for st in candidates:
        end = st + timedelta(hours=hc_dur)
        if st <= now_utc < end:
            return True, end, 0.0
    next_start = next((st for st in candidates if st > now_utc), start_today + timedelta(days=1))
    hours_until = max(0.0, (next_start - now_utc).total_seconds() / 3600.0)
    return False, None, hours_until


def _parse_minutes_timedelta(value: Any, default_minutes: int) -> timedelta:
    """Convert numeric minutes or timedelta configuration values safely."""
    if isinstance(value, timedelta):
        return value
    if isinstance(value, (int, float)):
        return timedelta(minutes=max(1.0, float(value)))
    return timedelta(minutes=float(default_minutes))


def _build_replay_model(
    model_cls: type[ThermalModelBase],
    config: dict[str, Any],
) -> ThermalModelBase:
    """Instantiate a fresh thermal model from merged configuration."""
    return model_cls.from_config(config)


def replay_mpc_candidate(
    model_cls: type[ThermalModelBase],
    config: dict[str, Any],
    samples: list[ModelObservation],
    candidate_params: dict[str, float],
    *,
    hc_start_hour: int = _DEFAULT_HC_START_HOUR,
    hc_start_minute: int = _DEFAULT_HC_START_MINUTE,
) -> MpcProfileMetrics:
    """Simulate closed-loop MPC control across resampled historical observations."""
    model = _build_replay_model(model_cls, config)
    target_temp = float(config.get(CONF_COMFORT_TEMP, DEFAULT_TARGET_TEMP))
    horizon_hours = float(candidate_params.get(CONF_MPC_HORIZON_HOURS, config.get(CONF_MPC_HORIZON_HOURS, DEFAULT_MPC_HORIZON_HOURS)))
    peak_ratio = float(candidate_params.get(CONF_MPC_PEAK_TARIFF_RATIO, DEFAULT_MPC_PEAK_TARIFF_RATIO))
    cycle_pen = float(candidate_params.get(CONF_MPC_CYCLE_PENALTY, DEFAULT_MPC_CYCLE_PENALTY))
    energy_weight = float(candidate_params.get(CONF_MPC_ENERGY_WEIGHT, DEFAULT_MPC_ENERGY_WEIGHT))

    min_cycle_dur = _parse_minutes_timedelta(config.get(CONF_MIN_CYCLE_DURATION), 30)
    min_off_dur = _parse_minutes_timedelta(config.get(CONF_MIN_OFF_CYCLE_DURATION), 15)
    peak_max_run = _parse_minutes_timedelta(config.get(CONF_PEAK_MAX_RUN_DURATION), 45)
    max_cont_min = int(config.get(CONF_MAX_CONTINUOUS_RUN_MINUTES, DEFAULT_MAX_CONTINUOUS_RUN_MINUTES))
    hc_dur = float(config.get(CONF_OFF_PEAK_DURATION_HOURS, DEFAULT_OFF_PEAK_DURATION_HOURS))
    hc_margin = float(config.get(CONF_OFF_PEAK_COMFORT_MARGIN, DEFAULT_OFF_PEAK_COMFORT_MARGIN))
    precharge_max = float(config.get(CONF_OUTDOOR_PRECHARGE_MAX_TEMP, DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP))
    rule_b_min = float(config.get(CONF_RULE_B_MIN_THRESHOLD, DEFAULT_RULE_B_MIN_THRESHOLD))
    hard_margin = float(config.get(CONF_HARD_OVERSHOOT_MARGIN, DEFAULT_HARD_OVERSHOOT_MARGIN))
    runaway_deriv = float(config.get(CONF_THERMAL_RUNAWAY_DERIVATIVE, DEFAULT_THERMAL_RUNAWAY_DERIVATIVE))

    cur_temp = float(samples[0].room_temp) if samples[0].room_temp is not None else target_temp
    fsm_state = FSM_IDLE
    cycle_start: datetime | None = None
    last_stop: datetime | None = None
    last_stop_key: str | None = None
    runaway_start: datetime | None = None

    deficit_dh = 0.0
    overshoot_dh = 0.0
    heat_hc_h = 0.0
    heat_hp_h = 0.0
    cycles = 0

    for idx in range(len(samples) - 1):
        raw_obs = samples[idx]
        now_utc = raw_obs.now_utc
        is_hc, t_hc_end, hours_until_hc = _off_peak_status(
            now_utc, hc_start_hour, hc_start_minute, hc_dur
        )

        # Keep FSM lock timers updated before querying MPC
        if fsm_state == FSM_RUNNING_MIN_LOCK and cycle_start is not None:
            if (now_utc - cycle_start) >= min_cycle_dur:
                fsm_state = FSM_RUNNING_NORMAL
        elif fsm_state == FSM_WAITING_MIN_OFF and last_stop is not None:
            if (now_utc - last_stop) >= min_off_dur:
                fsm_state = FSM_IDLE

        is_running = fsm_state in (FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL)
        sim_obs = ModelObservation(
            now_utc=now_utc,
            room_temp=cur_temp,
            outdoor_temp=raw_obs.outdoor_temp,
            heater_active=is_running,
            outdoor_forecast_hourly=None,
        )
        snap = model.update(sim_obs)

        ctx = StrategyContext(
            now_utc=now_utc,
            cur_temp=cur_temp,
            target_temp=target_temp,
            projected_temp=snap.projected_temp,
            derivative_smooth=snap.derivative_hourly or 0.0,
            model_error_rms=snap.model_error_rms,
            effective_dead_time=snap.effective_dead_time_hours or 2.25,
            outdoor_ref=raw_obs.outdoor_temp,
            off_peak_active=is_hc,
            t_hc_end=t_hc_end,
            hours_until_next_hc=hours_until_hc,
            fsm_state=fsm_state,
            cycle_start_time=cycle_start,
            last_stop_time=last_stop,
            last_stop_decision_key=last_stop_key,
            min_cycle_duration=min_cycle_dur,
            min_off_duration=min_off_dur,
            peak_max_run_duration=peak_max_run,
            max_continuous_run_minutes=max_cont_min,
            off_peak_comfort_margin=hc_margin,
            outdoor_precharge_max_temp=precharge_max,
            comfort_safety_deficit=DEFAULT_COMFORT_SAFETY_DEFICIT,
            rule_b_min_threshold=rule_b_min,
            hard_overshoot_margin=hard_margin,
            sensor_stale=False,
            cur_temp_ts=now_utc,
            sensor_stale_timeout_minutes=0,
            window_open=False,
            in_recovery=False,
            stagger_remaining_sec=0,
            thermal_runaway_derivative=runaway_deriv,
            thermal_runaway_start_time=runaway_start,
            slab_temp_est=snap.slab_temp_est,
            predict_trajectory_fn=lambda h, u=0.0, dt=MPC_STEP_MINUTES, _m=model, _o=sim_obs: _m.predict_trajectory(
                _o, h, u, dt
            ),
            target_temp_fn=None,
            control_strategy=STRATEGY_MPC,
            off_peak_duration_hours=hc_dur,
            mpc_horizon_hours=horizon_hours,
            mpc_peak_tariff_ratio=peak_ratio,
            mpc_cycle_penalty=cycle_pen,
            mpc_energy_weight=energy_weight,
        )
        decision = evaluate_mpc_core(ctx, rule_b_min)
        runaway_start = decision.thermal_runaway_start_time

        # Apply FSM transitions
        if decision.should_heat and fsm_state == FSM_IDLE:
            fsm_state = FSM_RUNNING_MIN_LOCK
            cycle_start = now_utc
            cycles += 1
        elif not decision.should_heat and fsm_state == FSM_RUNNING_NORMAL:
            fsm_state = FSM_WAITING_MIN_OFF
            last_stop = now_utc
            last_stop_key = decision.decision_key
            cycle_start = None

        heater_on = fsm_state in (FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL)
        if heater_on:
            if is_hc:
                heat_hc_h += MPC_STEP_HOURS
            else:
                heat_hp_h += MPC_STEP_HOURS

        if cur_temp < target_temp:
            deficit_dh += (target_temp - cur_temp) * MPC_STEP_HOURS
        elif cur_temp > target_temp + 0.2:
            overshoot_dh += (cur_temp - (target_temp + 0.2)) * MPC_STEP_HOURS

        # Advance simulated room temperature one 30-minute step using the active model
        step_obs = ModelObservation(
            now_utc=now_utc,
            room_temp=cur_temp,
            outdoor_temp=raw_obs.outdoor_temp,
            heater_active=heater_on,
            outdoor_forecast_hourly=None,
        )
        traj = model.predict_trajectory(step_obs, MPC_STEP_HOURS, 1.0 if heater_on else 0.0, MPC_STEP_MINUTES)
        if traj:
            cur_temp = float(traj[0])

    total_h = heat_hc_h + heat_hp_h
    days = max(1e-3, (samples[-1].now_utc - samples[0].now_utc).total_seconds() / 86400.0)
    hc_pct = (100.0 * heat_hc_h / total_h) if total_h > 0 else 100.0
    rel_cost = heat_hc_h + _REF_PEAK_TARIFF_RATIO * heat_hp_h

    clean_params = {
        CONF_MPC_HORIZON_HOURS: round(horizon_hours, 1),
        CONF_MPC_ENERGY_WEIGHT: round(energy_weight, 2),
        CONF_MPC_PEAK_TARIFF_RATIO: round(peak_ratio, 2),
        CONF_MPC_CYCLE_PENALTY: round(cycle_pen, 2),
    }
    return MpcProfileMetrics(
        params=clean_params,
        deficit_deg_hours=round(deficit_dh, 2),
        overshoot_deg_hours=round(overshoot_dh, 2),
        total_heating_hours=round(total_h, 2),
        off_peak_share_pct=round(hc_pct, 1),
        cycles_per_day=round(cycles / days, 2),
        rel_cost=round(rel_cost, 2),
    )


def _pick_pareto_profiles(
    results: list[MpcProfileMetrics],
    days: float,
) -> dict[str, MpcProfileMetrics]:
    """Select Comfort, Balanced, and Eco / Off-Peak profiles from replay results."""
    comfort = min(results, key=lambda r: (r.deficit_deg_hours, -r.off_peak_share_pct, r.rel_cost))

    eco_pool = [
        r for r in results if r.deficit_deg_hours <= comfort.deficit_deg_hours + _MAX_ECO_EXTRA_DEFICIT_PER_DAY * days
    ]
    if eco_pool:
        eco = max(eco_pool, key=lambda r: (r.off_peak_share_pct, -r.rel_cost, -r.deficit_deg_hours))
    else:
        eco = min(results, key=lambda r: (r.rel_cost, -r.off_peak_share_pct))

    def _norm(val: float, lo: float, hi: float) -> float:
        return 0.0 if math.isclose(hi, lo) else (val - lo) / (hi - lo)

    d_lo, d_hi = min(r.deficit_deg_hours for r in results), max(r.deficit_deg_hours for r in results)
    c_lo, c_hi = min(r.rel_cost for r in results), max(r.rel_cost for r in results)
    y_lo, y_hi = min(r.cycles_per_day for r in results), max(r.cycles_per_day for r in results)

    balanced = min(
        results,
        key=lambda r: (
            0.45 * _norm(r.deficit_deg_hours, d_lo, d_hi)
            + 0.40 * _norm(r.rel_cost, c_lo, c_hi)
            + 0.15 * _norm(r.cycles_per_day, y_lo, y_hi)
        ),
    )
    return {
        MPC_PROFILE_COMFORT: comfort,
        MPC_PROFILE_BALANCED: balanced,
        MPC_PROFILE_ECO: eco,
    }


def tune_mpc_profiles(
    model_cls: type[ThermalModelBase],
    config: dict[str, Any],
    observations: list[ModelObservation],
    min_days: int = 3,
    selected_profile: str = MPC_PROFILE_BALANCED,
    *,
    hc_start_hour: int = _DEFAULT_HC_START_HOUR,
    hc_start_minute: int = _DEFAULT_HC_START_MINUTE,
) -> MpcTuneResult:
    """Replay historical weather with candidate MPC weights and select Pareto profiles."""
    before_params = {
        CONF_MPC_HORIZON_HOURS: float(config.get(CONF_MPC_HORIZON_HOURS, DEFAULT_MPC_HORIZON_HOURS)),
        CONF_MPC_ENERGY_WEIGHT: float(config.get(CONF_MPC_ENERGY_WEIGHT, DEFAULT_MPC_ENERGY_WEIGHT)),
        CONF_MPC_PEAK_TARIFF_RATIO: float(config.get(CONF_MPC_PEAK_TARIFF_RATIO, DEFAULT_MPC_PEAK_TARIFF_RATIO)),
        CONF_MPC_CYCLE_PENALTY: float(config.get(CONF_MPC_CYCLE_PENALTY, DEFAULT_MPC_CYCLE_PENALTY)),
    }
    samples = _resample_half_hourly(observations)
    if len(samples) < 24:
        return MpcTuneResult(
            eligible=False,
            reason_key="insufficient_days",
            days_covered=0.0,
            selected_profile=selected_profile,
            before_params=before_params,
            profiles={},
        )

    days_covered = round(
        (samples[-1].now_utc - samples[0].now_utc).total_seconds() / 86400.0, 2
    )
    if days_covered < max(1.0, float(min_days)):
        return MpcTuneResult(
            eligible=False,
            reason_key="insufficient_days",
            days_covered=days_covered,
            selected_profile=selected_profile,
            before_params=before_params,
            profiles={},
        )

    current_metrics = replay_mpc_candidate(
        model_cls,
        config,
        samples,
        before_params,
        hc_start_hour=hc_start_hour,
        hc_start_minute=hc_start_minute,
    )
    grid_metrics = [
        replay_mpc_candidate(
            model_cls,
            config,
            samples,
            {**before_params, **cand},
            hc_start_hour=hc_start_hour,
            hc_start_minute=hc_start_minute,
        )
        for cand in MPC_CANDIDATE_GRID
    ]
    profiles = _pick_pareto_profiles(grid_metrics, days_covered)
    chosen = selected_profile if selected_profile in profiles else MPC_PROFILE_BALANCED
    return MpcTuneResult(
        eligible=True,
        reason_key=None,
        days_covered=days_covered,
        selected_profile=chosen,
        before_params=before_params,
        profiles=profiles,
        current_metrics=current_metrics,
    )
