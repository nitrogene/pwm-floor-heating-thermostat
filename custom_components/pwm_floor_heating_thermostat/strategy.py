"""Predictive Trajectory-Driven Comfort & Tariff Decision Strategy (the Thermostat Brain)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .const import (
    DECISION_ANTICIPATED_DROP,
    DECISION_EMERGENCY_DEFICIT,
    DECISION_ENERGY_BALANCE_SATISFIED,
    DECISION_HARD_OVERSHOOT_CUTOFF,
    DECISION_IDLE,
    DECISION_MAX_RUN_CAP,
    DECISION_OFF_PEAK_DEFERRED,
    DECISION_OFF_PEAK_PRECHARGE,
    DECISION_OVERSHOOT_CUTOFF,
    DECISION_PEAK_CYCLE_CAP,
    DECISION_POST_AIRING_RECOVERY,
    DECISION_SENSOR_STALE,
    DECISION_STAGGERED_STARTUP,
    DECISION_THERMAL_RUNAWAY,
    DECISION_WINDOW_OPEN,
    DEFAULT_CONTROL_STRATEGY,
    DEFAULT_MPC_CYCLE_PENALTY,
    DEFAULT_MPC_ENERGY_WEIGHT,
    DEFAULT_MPC_HORIZON_HOURS,
    DEFAULT_MPC_PEAK_TARIFF_RATIO,
    DEFAULT_OFF_PEAK_DURATION_HOURS,
    EMERGENCY_COMFORT_DEFICIT_OVERRIDE,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    MAX_RULE_B_THRESHOLD,
    PEAK_DIFFUSION_PAUSE_MAX_MINUTES,
    STRATEGY_HEURISTIC,
    STRATEGY_MPC,
)
from .mpc import evaluate_mpc_core

# Named strategy thresholds (single source of truth for rule tuning and readability)
DEFAULT_FALLBACK_MODEL_RMS = 0.10
OFF_PEAK_CEILING_PROJECTED_MARGIN_C = 0.2
OFF_PEAK_MIN_WINDOW_HOURS = 0.25
OFF_PEAK_MAX_WINDOW_HOURS = 12.0
OFF_PEAK_FREE_COAST_DIP_MARGIN_C = 0.8
OFF_PEAK_TAIL_REBOUND_HOURS = 0.75
PEAK_MIN_HOURS_BEFORE_HC = 0.5
OVERSHOOT_REARM_HYSTERESIS_C = 0.3
OVERSHOOT_CURRENT_CUTOFF_C = 0.6
OVERSHOOT_PROJECTED_CUTOFF_C = 0.8
THERMAL_RUNAWAY_DURATION_SECONDS = 1800

STRATEGY_REGISTRY: dict[str, str] = {
    STRATEGY_HEURISTIC: "Trajectory Heuristic",
    STRATEGY_MPC: "Per-Zone Finite-Horizon MPC",
}


@dataclass(frozen=True, slots=True)
class StrategyContext:
    """All physical, tariff, and safety inputs required by the trajectory-driven brain."""

    now_utc: datetime
    cur_temp: float | None
    target_temp: float
    projected_temp: float | None
    derivative_smooth: float
    model_error_rms: float | None
    effective_dead_time: float
    outdoor_ref: float | None
    off_peak_active: bool
    t_hc_end: datetime | None
    hours_until_next_hc: float
    fsm_state: str
    cycle_start_time: datetime | None
    last_stop_time: datetime | None
    last_stop_decision_key: str | None
    min_cycle_duration: timedelta
    min_off_duration: timedelta
    peak_max_run_duration: timedelta
    max_continuous_run_minutes: int
    off_peak_comfort_margin: float
    outdoor_precharge_max_temp: float
    comfort_safety_deficit: float
    rule_b_min_threshold: float
    hard_overshoot_margin: float
    sensor_stale: bool
    cur_temp_ts: datetime | None
    sensor_stale_timeout_minutes: int
    window_open: bool
    in_recovery: bool
    stagger_remaining_sec: int
    thermal_runaway_derivative: float
    thermal_runaway_start_time: datetime | None
    slab_temp_est: float | None = None
    predict_trajectory_fn: Callable[[float, list[float] | float, float], list[float]] | None = None
    predict_trajectories_batch_fn: Callable[[float, list[list[float]], float], list[list[float]]] | None = None
    target_temp_fn: Callable[[float], float] | None = None
    window_recovery_until: datetime | None = None
    pre_airing_temp: float | None = None
    control_strategy: str = DEFAULT_CONTROL_STRATEGY
    off_peak_duration_hours: float = DEFAULT_OFF_PEAK_DURATION_HOURS
    mpc_horizon_hours: float = DEFAULT_MPC_HORIZON_HOURS
    mpc_peak_tariff_ratio: float = DEFAULT_MPC_PEAK_TARIFF_RATIO
    mpc_cycle_penalty: float = DEFAULT_MPC_CYCLE_PENALTY
    mpc_energy_weight: float = DEFAULT_MPC_ENERGY_WEIGHT


@dataclass(slots=True)
class StrategyDecision:
    """Output decision emitted by the brain before Danfoss FSM execution."""

    should_heat: bool
    decision_key: str
    decision_reason: str
    rule_b_threshold: float
    scheduled_off_peak_start_time: datetime | None
    thermal_runaway_start_time: datetime | None


def _plan_off_peak_start(
    now_utc: datetime,
    t_hc_end: datetime,
    target_temp: float,
    off_peak_comfort_margin: float,
    rule_b_threshold: float,
    effective_dead_time: float,
    min_cycle_duration: timedelta,
    predict_trajectory_fn: Callable[[float, list[float] | float, float], list[float]],
    target_temp_fn: Callable[[float], float] | None = None,
) -> tuple[bool, datetime | None, float]:
    """Find the latest off-peak start time that reaches hc_ceiling without dipping too low.

    Returns (free_coast_ok, target_start_utc, needed_run_hours).
    """
    remaining_h = (t_hc_end - now_utc).total_seconds() / 3600.0
    sim_h = max(OFF_PEAK_MIN_WINDOW_HOURS, min(OFF_PEAK_MAX_WINDOW_HOURS, remaining_h))
    dt_min = 15.0
    dt_h = dt_min / 60.0
    n_steps = max(1, int(round(sim_h / dt_h)))

    def _tgt(offset_h: float) -> float:
        return target_temp_fn(offset_h) if target_temp_fn is not None else target_temp

    hc_ceiling_end = _tgt(sim_h) + off_peak_comfort_margin

    # Check free coast over at least 1.5 * dead_time so heat already in transit in the slab is seen
    free_horizon_h = max(sim_h, min(OFF_PEAK_MAX_WINDOW_HOURS, effective_dead_time * 1.5))
    traj_free_ext = predict_trajectory_fn(free_horizon_h, 0.0, dt_min)
    traj_free = traj_free_ext[:n_steps] if traj_free_ext else []
    if (
        traj_free_ext
        and all(
            v >= (_tgt((i + 1) * dt_h) - rule_b_threshold)
            for i, v in enumerate(traj_free_ext)
        )
        and max(traj_free_ext) >= hc_ceiling_end
    ):
        return True, None, 0.0

    min_steps = max(1, int(round(min_cycle_duration.total_seconds() / (dt_min * 60.0))))
    if n_steps <= min_steps:
        return False, now_utc, sim_h

    # If free coast dips far below scheduled comfort before the end of HC, start now
    if traj_free and any(
        v < (_tgt((i + 1) * dt_h) - max(rule_b_threshold, OFF_PEAK_FREE_COAST_DIP_MARGIN_C))
        for i, v in enumerate(traj_free)
    ):
        return False, now_utc, sim_h

    # Find smallest trailing run length k (in 15-min steps) reaching hc_ceiling at HC end
    lo = min_steps
    hi = n_steps
    best_k = n_steps
    while lo <= hi:
        mid = (lo + hi) // 2
        u_prof = [0.0] * (n_steps - mid) + [1.0] * mid
        traj = predict_trajectory_fn(sim_h, u_prof, dt_min)
        if (
            traj
            and traj[-1] >= hc_ceiling_end
            and all(v >= (_tgt((i + 1) * dt_h) - rule_b_threshold) for i, v in enumerate(traj))
        ):
            best_k = mid
            hi = mid - 1
        else:
            lo = mid + 1

    needed_h = best_k * dt_h
    target_start = max(now_utc, t_hc_end - timedelta(hours=needed_h))
    return False, target_start, needed_h


def evaluate_heating_strategy(ctx: StrategyContext) -> StrategyDecision:
    """Evaluate 100% trajectory-driven HC/HP comfort strategy and safety cutoffs.

    Rule precedence (highest overrides lowest):
      1. Thermal runaway cutoff (> threshold slope for >= THERMAL_RUNAWAY_DURATION_SECONDS)
      2. Global maximum continuous run cap
      3. Peak-hour top-up run cap & post-cap diffusion pause
      4. Multi-zone stagger startup delay
      5. Open window / ventilation suspension
      6. Stale ambient sensor watchdog fail-safe
      7. Hard ambient overshoot ceiling
      8. Rule C soft overshoot cutoff + re-arm hysteresis
      9. Rule 0 emergency comfort deficit bypass
     10. Off-peak (HC) / Peak (HP) trajectory scheduling
    """
    now_utc = ctx.now_utc
    should_heat = False
    decision_key = DECISION_IDLE
    decision_reason = "Idle"
    scheduled_off_peak_start: datetime | None = None
    runaway_start = ctx.thermal_runaway_start_time

    effective_rms = ctx.model_error_rms if ctx.model_error_rms is not None else DEFAULT_FALLBACK_MODEL_RMS
    rule_b_threshold = min(
        MAX_RULE_B_THRESHOLD,
        max(ctx.rule_b_min_threshold, round(2.0 * effective_rms, 2)),
    )

    if ctx.cur_temp is not None:
        decision_set_this_tick = False
        error = ctx.target_temp - ctx.cur_temp
        proj_val = ctx.projected_temp if ctx.projected_temp is not None else ctx.cur_temp
        target_ahead = (
            ctx.target_temp_fn(ctx.effective_dead_time)
            if ctx.target_temp_fn is not None
            else ctx.target_temp
        )
        projected_error = target_ahead - proj_val
        is_running = ctx.fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]

        # Rule 0: Emergency comfort deficit bypass (suspended during post-airing passive rebound)
        if error >= EMERGENCY_COMFORT_DEFICIT_OVERRIDE and not ctx.in_recovery:
            should_heat = True
            decision_set_this_tick = True
            decision_key = DECISION_EMERGENCY_DEFICIT
            decision_reason = (
                f"Emergency comfort deficit bypass: curr {ctx.cur_temp}°C <= target {ctx.target_temp}°C - "
                f"{EMERGENCY_COMFORT_DEFICIT_OVERRIDE}°C"
            )
        elif ctx.control_strategy == STRATEGY_MPC:
            mpc_decision = evaluate_mpc_core(ctx, rule_b_threshold)
            should_heat = mpc_decision.should_heat
            decision_key = mpc_decision.decision_key
            decision_reason = mpc_decision.decision_reason
            scheduled_off_peak_start = mpc_decision.scheduled_off_peak_start_time
            decision_set_this_tick = True
        elif ctx.off_peak_active:
            decision_set_this_tick = True
            hc_ceiling = ctx.target_temp + ctx.off_peak_comfort_margin
            if ctx.cur_temp >= hc_ceiling or (
                proj_val >= (hc_ceiling + OFF_PEAK_CEILING_PROJECTED_MARGIN_C)
                and ctx.cur_temp >= ctx.target_temp
            ):
                should_heat = False
                decision_key = DECISION_OVERSHOOT_CUTOFF
                decision_reason = (
                    f"Off-peak comfort ceiling reached: curr {ctx.cur_temp}°C, "
                    f"projected {round(proj_val, 2)}°C (ceiling: {round(hc_ceiling, 2)}°C)"
                )
            elif (
                ctx.outdoor_ref is not None
                and ctx.outdoor_ref > ctx.outdoor_precharge_max_temp
                and error <= 0.0
            ):
                should_heat = False
                decision_key = DECISION_IDLE
                decision_reason = (
                    f"Idle (mild outdoor forecast {ctx.outdoor_ref}°C > {ctx.outdoor_precharge_max_temp}°C)"
                )
            elif (
                ctx.predict_trajectory_fn is not None
                and ctx.t_hc_end is not None
                and OFF_PEAK_MIN_WINDOW_HOURS
                <= (ctx.t_hc_end - now_utc).total_seconds() / 3600.0
                <= OFF_PEAK_MAX_WINDOW_HOURS
            ):
                free_ok, target_start, needed_h = _plan_off_peak_start(
                    now_utc=now_utc,
                    t_hc_end=ctx.t_hc_end,
                    target_temp=ctx.target_temp,
                    off_peak_comfort_margin=ctx.off_peak_comfort_margin,
                    rule_b_threshold=rule_b_threshold,
                    effective_dead_time=ctx.effective_dead_time,
                    min_cycle_duration=ctx.min_cycle_duration,
                    predict_trajectory_fn=ctx.predict_trajectory_fn,
                    target_temp_fn=ctx.target_temp_fn,
                )
                hc_tail_rebound = (
                    not is_running
                    and ctx.last_stop_decision_key == DECISION_ENERGY_BALANCE_SATISFIED
                    and needed_h < OFF_PEAK_TAIL_REBOUND_HOURS
                    and error <= ctx.rule_b_min_threshold
                )
                if (free_ok and error <= ctx.rule_b_min_threshold) or hc_tail_rebound:
                    should_heat = False
                    decision_key = DECISION_ENERGY_BALANCE_SATISFIED
                    decision_reason = (
                        f"Off-peak trajectory satisfied (free coast reaches >= {round(hc_ceiling, 2)}°C "
                        f"by HC end, curr {ctx.cur_temp}°C)"
                    )
                else:
                    scheduled_off_peak_start = target_start if target_start is not None else now_utc
                    if (
                        target_start is None
                        or now_utc >= target_start
                        or is_running
                        or error > ctx.rule_b_min_threshold
                    ):
                        should_heat = True
                        decision_key = DECISION_OFF_PEAK_PRECHARGE
                        decision_reason = (
                            f"Off-peak trajectory charge ({round(needed_h, 2)}h needed, "
                            f"curr {ctx.cur_temp}°C, ceiling {round(hc_ceiling, 2)}°C)"
                        )
                    else:
                        from homeassistant.util import dt as dt_util

                        should_heat = False
                        decision_key = DECISION_OFF_PEAK_DEFERRED
                        decision_reason = (
                            f"Off-peak charge deferred to end of window ({round(needed_h, 2)}h needed, "
                            f"target start {dt_util.as_local(target_start).strftime('%H:%M')})"
                        )
            else:
                # Fallback when no trajectory function or HC end timestamp is available
                if error > 0.0 or projected_error > 0.0 or is_running:
                    should_heat = True
                    decision_key = DECISION_OFF_PEAK_PRECHARGE
                    decision_reason = (
                        f"Off-peak comfort charge (curr {ctx.cur_temp}°C, "
                        f"projected {round(proj_val, 2)}°C, ceiling {round(hc_ceiling, 2)}°C)"
                    )
                else:
                    should_heat = False
                    decision_key = DECISION_ENERGY_BALANCE_SATISFIED
                    decision_reason = (
                        f"Off-peak trajectory satisfied (curr {ctx.cur_temp}°C, "
                        f"projected {round(proj_val, 2)}°C)"
                    )
        else:
            mpc_drop = False
            mpc_overshoot_risk = False
            min_traj_free: float | None = None
            max_free_deficit: float | None = None
            if (
                ctx.predict_trajectory_fn is not None
                and not ctx.in_recovery
                and (error >= 0.0 or ctx.target_temp_fn is not None)
                and ctx.hours_until_next_hc > PEAK_MIN_HOURS_BEFORE_HC
            ):
                sim_h = min(ctx.hours_until_next_hc, max(ctx.effective_dead_time * 1.5, 3.0))
                traj_free = ctx.predict_trajectory_fn(sim_h, 0.0, 15.0)
                if traj_free:
                    min_traj_free = min(traj_free)
                    deficits = [
                        (
                            (
                                ctx.target_temp_fn((i + 1) * 0.25)
                                if ctx.target_temp_fn is not None
                                else ctx.target_temp
                            )
                            - v
                        )
                        for i, v in enumerate(traj_free)
                    ]
                    max_free_deficit = max(deficits)
                    mpc_drop = max_free_deficit > rule_b_threshold
                    if projected_error > rule_b_threshold or mpc_drop or is_running:
                        min_steps = max(1, int(round(ctx.min_cycle_duration.total_seconds() / 900.0)))
                        pulse_h = min(sim_h, max(ctx.effective_dead_time + 1.5, min_steps * 0.25))
                        n_tot = max(min_steps, int(round(pulse_h / 0.25)))
                        u_prof = [1.0] * min_steps + [0.0] * max(0, n_tot - min_steps)
                        traj_pulse = ctx.predict_trajectory_fn(pulse_h, u_prof, 15.0)
                        if traj_pulse and ctx.hard_overshoot_margin > 0:
                            mpc_overshoot_risk = any(
                                v
                                >= (
                                    (
                                        ctx.target_temp_fn((i + 1) * 0.25)
                                        if ctx.target_temp_fn is not None
                                        else ctx.target_temp
                                    )
                                    + ctx.hard_overshoot_margin
                                )
                                for i, v in enumerate(traj_pulse)
                            )

            trajectory_drop = (
                (not ctx.in_recovery and projected_error > rule_b_threshold)
                or mpc_drop
                or (not ctx.in_recovery and error > ctx.rule_b_min_threshold)
            )
            if trajectory_drop:
                decision_set_this_tick = True
                comfort_override = error >= ctx.comfort_safety_deficit
                near_hc = ctx.hours_until_next_hc <= max(
                    PEAK_MIN_HOURS_BEFORE_HC, ctx.effective_dead_time * 0.5
                )
                keep_running = is_running and (
                    projected_error > 0.0
                    or (max_free_deficit is not None and max_free_deficit > 0.0)
                )
                need_start = (
                    (projected_error > rule_b_threshold)
                    or mpc_drop
                    or (ctx.predict_trajectory_fn is None and error > ctx.rule_b_min_threshold)
                )
                if comfort_override or (
                    (keep_running or need_start) and not near_hc and not mpc_overshoot_risk
                ):
                    should_heat = True
                    decision_key = DECISION_ANTICIPATED_DROP
                    min_free_str = f", min free {round(min_traj_free, 2)}°C" if min_traj_free is not None else ""
                    decision_reason = (
                        f"Peak-hour trajectory top-up: projected {round(proj_val, 2)}°C in "
                        f"{round(ctx.effective_dead_time, 2)}h (slope: {round(ctx.derivative_smooth, 3)}°C/h, "
                        f"threshold: {rule_b_threshold}°C{min_free_str})"
                    )
                else:
                    should_heat = False
                    decision_key = DECISION_ENERGY_BALANCE_SATISFIED
                    if near_hc:
                        decision_reason = (
                            f"Peak-hour cycle skipped: near off-peak window "
                            f"({round(ctx.hours_until_next_hc, 1)}h to HC)"
                        )
                    elif mpc_overshoot_risk:
                        decision_reason = (
                            f"Peak-hour cycle skipped: MPC overshoot risk for min cycle "
                            f"(projected peak >= target {ctx.target_temp}°C + {ctx.hard_overshoot_margin}°C)"
                        )
                    else:
                        min_free_str = (
                            f", min free {round(min_traj_free, 2)}°C" if min_traj_free is not None else ""
                        )
                        decision_reason = (
                            f"Peak-hour cycle skipped: predicted trajectory stays comfortable "
                            f"(projected {round(proj_val, 2)}°C{min_free_str}, "
                            f"threshold: {rule_b_threshold}°C)"
                        )

        # Rule C: Surface and ambient overshoot protection (heuristic mode; MPC penalizes warm error in J(u))
        effective_cutoff_target = max(ctx.target_temp, target_ahead)
        cutoff_error = effective_cutoff_target - ctx.cur_temp
        overshoot_rearm_hold = (
            not is_running
            and ctx.last_stop_decision_key == DECISION_OVERSHOOT_CUTOFF
            and cutoff_error < -OVERSHOOT_REARM_HYSTERESIS_C
            and not (error >= EMERGENCY_COMFORT_DEFICIT_OVERRIDE and not ctx.in_recovery)
        )
        if ctx.control_strategy != STRATEGY_MPC and (
            cutoff_error < -OVERSHOOT_CURRENT_CUTOFF_C
            or (projected_error < -OVERSHOOT_PROJECTED_CUTOFF_C and ctx.cur_temp >= effective_cutoff_target)
            or overshoot_rearm_hold
        ):
            should_heat = False
            decision_key = DECISION_OVERSHOOT_CUTOFF
            decision_reason = (
                f"Overshoot prevention cutoff: curr {ctx.cur_temp}°C, "
                f"projected {round(proj_val, 2)}°C (target: {effective_cutoff_target}°C)"
            )
        elif not should_heat and not decision_set_this_tick:
            if ctx.in_recovery:
                decision_key = DECISION_POST_AIRING_RECOVERY
                if ctx.window_recovery_until is not None:
                    rem_min = max(
                        1,
                        int((ctx.window_recovery_until - now_utc).total_seconds() + 59) // 60,
                    )
                    ref_str = (
                        f", ref {round(ctx.pre_airing_temp, 1)}°C"
                        if ctx.pre_airing_temp is not None
                        else ""
                    )
                    decision_reason = (
                        f"Post-airing recovery active ({rem_min} min remaining{ref_str})"
                    )
                else:
                    decision_reason = "Post-airing recovery active (stabilizing room air)"
            else:
                decision_key = DECISION_IDLE
                decision_reason = (
                    f"Idle (stable trajectory: curr {ctx.cur_temp}°C, "
                    f"projected {round(proj_val, 2)}°C in {round(ctx.effective_dead_time, 2)}h)"
                )

        # Hard Ambient Overshoot Ceiling cutoff
        if ctx.hard_overshoot_margin > 0 and ctx.cur_temp >= (ctx.target_temp + ctx.hard_overshoot_margin):
            should_heat = False
            decision_key = DECISION_HARD_OVERSHOOT_CUTOFF
            decision_reason = (
                f"Hard overshoot ceiling cutoff: curr {ctx.cur_temp}°C >= "
                f"target {ctx.target_temp}°C + {ctx.hard_overshoot_margin}°C"
            )

    # Stale Sensor Watchdog Fail-Safe cutoff
    if ctx.sensor_stale:
        should_heat = False
        decision_key = DECISION_SENSOR_STALE
        stale_min = (
            int((now_utc - ctx.cur_temp_ts).total_seconds() // 60)
            if ctx.cur_temp_ts
            else ctx.sensor_stale_timeout_minutes
        )
        decision_reason = (
            f"Fail-safe shutdown: ambient sensor stale for {stale_min} min "
            f"(timeout: {ctx.sensor_stale_timeout_minutes} min)"
        )

    # Rule E: Open window / ventilation detection
    if ctx.window_open:
        should_heat = False
        decision_key = DECISION_WINDOW_OPEN
        decision_reason = "Open window / ventilation detected. Heating suspended."

    # Rule F: Multi-Zone inter-compressor anti-inrush startup cooldown
    if should_heat and ctx.fsm_state == FSM_IDLE and ctx.stagger_remaining_sec > 0:
        should_heat = False
        decision_key = DECISION_STAGGERED_STARTUP
        decision_reason = (
            f"Staggered startup delay ({ctx.stagger_remaining_sec}s remaining, anti inrush peak protection)"
        )

    # Automatic post-peak-cap slab thermal diffusion pause
    if (
        should_heat
        and not ctx.off_peak_active
        and ctx.fsm_state == FSM_IDLE
        and ctx.last_stop_decision_key == DECISION_PEAK_CYCLE_CAP
        and ctx.last_stop_time is not None
    ):
        is_comfort_emergency = (
            ctx.cur_temp is not None and (ctx.target_temp - ctx.cur_temp) >= ctx.comfort_safety_deficit
        )
        if not is_comfort_emergency:
            diffusion_pause_sec = max(
                ctx.min_off_duration.total_seconds(),
                min(
                    PEAK_DIFFUSION_PAUSE_MAX_MINUTES * 60.0,
                    0.5 * ctx.effective_dead_time * 3600.0,
                ),
            )
            elapsed_since_stop = (now_utc - ctx.last_stop_time).total_seconds()
            if elapsed_since_stop < diffusion_pause_sec:
                should_heat = False
                remaining_min = int((diffusion_pause_sec - elapsed_since_stop + 59) // 60)
                decision_key = DECISION_PEAK_CYCLE_CAP
                decision_reason = (
                    f"Slab thermal diffusion pause after peak cycle cap ({remaining_min} min remaining)"
                )

    # Rule G: Peak-hour top-up run duration cap
    if (
        should_heat
        and not ctx.off_peak_active
        and ctx.peak_max_run_duration.total_seconds() > 0
        and ctx.fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
        and ctx.cycle_start_time
    ):
        active_run_sec = (now_utc - ctx.cycle_start_time).total_seconds()
        is_comfort_emergency = (
            ctx.cur_temp is not None and (ctx.target_temp - ctx.cur_temp) >= ctx.comfort_safety_deficit
        )
        if active_run_sec >= ctx.peak_max_run_duration.total_seconds() and not is_comfort_emergency:
            should_heat = False
            decision_key = DECISION_PEAK_CYCLE_CAP
            decision_reason = (
                f"Peak-hour top-up cycle completed ({int(active_run_sec // 60)} min run cap reached, "
                f"allowing slab thermal diffusion)"
            )

    # Global Maximum Continuous Run Cap
    if (
        should_heat
        and ctx.max_continuous_run_minutes > 0
        and ctx.fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
        and ctx.cycle_start_time
    ):
        active_run_sec = (now_utc - ctx.cycle_start_time).total_seconds()
        if active_run_sec >= (ctx.max_continuous_run_minutes * 60):
            should_heat = False
            decision_key = DECISION_MAX_RUN_CAP
            decision_reason = (
                f"Maximum continuous run duration reached ({int(active_run_sec // 60)} min >= "
                f"{ctx.max_continuous_run_minutes} min): enforcing thermal diffusion pause"
            )

    # Thermal Runaway Cutoff
    if (
        should_heat
        and ctx.thermal_runaway_derivative > 0
        and ctx.fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
    ):
        if ctx.derivative_smooth > ctx.thermal_runaway_derivative:
            if runaway_start is None:
                runaway_start = now_utc
            elif (now_utc - runaway_start).total_seconds() >= THERMAL_RUNAWAY_DURATION_SECONDS:
                should_heat = False
                decision_key = DECISION_THERMAL_RUNAWAY
                decision_reason = (
                    f"Emergency cutoff: thermal runaway detected (dT/dt = "
                    f"{round(ctx.derivative_smooth, 2)}°C/h > {ctx.thermal_runaway_derivative}°C/h for >30m)"
                )
        else:
            runaway_start = None
    else:
        runaway_start = None

    return StrategyDecision(
        should_heat=should_heat,
        decision_key=decision_key,
        decision_reason=decision_reason,
        rule_b_threshold=rule_b_threshold,
        scheduled_off_peak_start_time=scheduled_off_peak_start,
        thermal_runaway_start_time=runaway_start,
    )


def get_shadow_strategy_id(active_strategy: str) -> str:
    """Return the complementary control strategy to evaluate passively in shadow mode."""
    return STRATEGY_HEURISTIC if active_strategy == STRATEGY_MPC else STRATEGY_MPC
