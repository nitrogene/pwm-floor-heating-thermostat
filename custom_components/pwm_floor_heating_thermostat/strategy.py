"""Predictive Comfort & Tariff Decision Strategy (the Thermostat Brain)."""

from __future__ import annotations

import math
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
    EMERGENCY_COMFORT_DEFICIT_OVERRIDE,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    MAX_RULE_B_THRESHOLD,
    PEAK_DIFFUSION_PAUSE_MAX_MINUTES,
)


@dataclass(frozen=True, slots=True)
class StrategyContext:
    """All physical, tariff, and safety inputs required by the decision brain."""

    now_utc: datetime
    cur_temp: float | None
    target_temp: float
    projected_temp: float | None
    derivative_smooth: float
    model_error_rms: float | None
    effective_dead_time: float
    effective_capacity_kwh_k: float
    outdoor_ref: float | None
    off_peak_active: bool
    t_hc_end: datetime | None
    hours_until_next_hc: float
    forecast_energy_need_24h_kwh: float
    net_energy_needed_kwh: float
    planned_heating_hours: float
    e_transit_kwh: float
    fsm_state: str
    cycle_start_time: datetime | None
    cycle_start_decision_key: str | None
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
    window_recovery_until: datetime | None = None
    pre_airing_temp: float | None = None


@dataclass(slots=True)
class StrategyDecision:
    """Output decision emitted by the brain before Danfoss FSM execution."""

    should_heat: bool
    decision_key: str
    decision_reason: str
    rule_b_threshold: float
    scheduled_off_peak_start_time: datetime | None
    thermal_runaway_start_time: datetime | None


def evaluate_heating_strategy(ctx: StrategyContext) -> StrategyDecision:
    """Evaluate unified HC/HP predictive comfort strategy and safety cutoffs."""
    now_utc = ctx.now_utc
    should_heat = False
    decision_key = DECISION_IDLE
    decision_reason = "Idle"
    scheduled_off_peak_start: datetime | None = None
    runaway_start = ctx.thermal_runaway_start_time

    effective_rms = ctx.model_error_rms if ctx.model_error_rms is not None else 0.10
    rule_b_threshold = min(
        MAX_RULE_B_THRESHOLD,
        max(ctx.rule_b_min_threshold, round(2.0 * effective_rms, 2)),
    )

    if ctx.cur_temp is not None:
        decision_set_this_tick = False
        error = ctx.target_temp - ctx.cur_temp
        proj_val = ctx.projected_temp if ctx.projected_temp is not None else ctx.cur_temp
        projected_error = ctx.target_temp - proj_val

        # Rule 0: Emergency comfort deficit bypass (suspended during post-airing passive rebound)
        if error >= EMERGENCY_COMFORT_DEFICIT_OVERRIDE and not ctx.in_recovery:
            should_heat = True
            decision_set_this_tick = True
            decision_key = DECISION_EMERGENCY_DEFICIT
            decision_reason = (
                f"Emergency comfort deficit bypass: curr {ctx.cur_temp}°C <= target {ctx.target_temp}°C - "
                f"{EMERGENCY_COMFORT_DEFICIT_OVERRIDE}°C"
            )
        elif ctx.off_peak_active:
            decision_set_this_tick = True
            hc_ceiling = ctx.target_temp + ctx.off_peak_comfort_margin
            if ctx.cur_temp >= hc_ceiling or (
                proj_val >= (hc_ceiling + 0.2) and ctx.cur_temp >= ctx.target_temp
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
            elif ctx.net_energy_needed_kwh <= 0.0 and error <= ctx.rule_b_min_threshold:
                should_heat = False
                decision_key = DECISION_ENERGY_BALANCE_SATISFIED
                decision_reason = (
                    f"Off-peak energy balance met (24h need {ctx.forecast_energy_need_24h_kwh} kWh, "
                    f"in-transit {round(ctx.e_transit_kwh, 2)} kWh, curr {ctx.cur_temp}°C)"
                )
            elif (
                ctx.predict_trajectory_fn is not None
                and ctx.t_hc_end is not None
                and ctx.fsm_state not in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
                and error <= ctx.rule_b_min_threshold
                and 0.25 <= (ctx.t_hc_end - now_utc).total_seconds() / 3600.0 <= 10.0
                and (
                    lambda traj: bool(traj)
                    and min(traj) >= ctx.target_temp
                    and traj[-1] >= hc_ceiling
                )(
                    ctx.predict_trajectory_fn(
                        (ctx.t_hc_end - now_utc).total_seconds() / 3600.0, 0.0, 15.0
                    )
                )
            ):
                should_heat = False
                decision_key = DECISION_ENERGY_BALANCE_SATISFIED
                decision_reason = (
                    f"Off-peak MPC trajectory satisfied (free coast reaches >= {round(hc_ceiling, 2)}°C "
                    f"by HC end, curr {ctx.cur_temp}°C)"
                )
            else:
                min_run_h = ctx.min_cycle_duration.total_seconds() / 3600.0
                needed_run_h = max(min_run_h, ctx.planned_heating_hours)
                if ctx.max_continuous_run_minutes > 0:
                    max_seg_h = ctx.max_continuous_run_minutes / 60.0
                    if needed_run_h > max_seg_h:
                        pauses = math.ceil(needed_run_h / max_seg_h) - 1
                        needed_run_h += pauses * (ctx.min_off_duration.total_seconds() / 3600.0)
                target_start = (
                    ctx.t_hc_end - timedelta(hours=needed_run_h)
                    if ctx.t_hc_end is not None
                    else now_utc
                )
                scheduled_off_peak_start = max(now_utc, target_start)
                is_running = ctx.fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
                if now_utc >= target_start or is_running or error > ctx.rule_b_min_threshold:
                    should_heat = True
                    decision_key = DECISION_OFF_PEAK_PRECHARGE
                    decision_reason = (
                        f"Off-peak predictive charge ({ctx.planned_heating_hours}h planned, "
                        f"in-transit {round(ctx.e_transit_kwh, 2)} kWh, curr {ctx.cur_temp}°C, "
                        f"ceiling {round(hc_ceiling, 2)}°C)"
                    )
                else:
                    should_heat = False
                    decision_key = DECISION_OFF_PEAK_DEFERRED
                    decision_reason = (
                        f"Off-peak charge deferred to end of window ({ctx.planned_heating_hours}h needed, "
                        f"target start {target_start.astimezone().strftime('%H:%M')})"
                    )
        else:
            c_eff = ctx.effective_capacity_kwh_k
            delta_t_equiv = (ctx.net_energy_needed_kwh / c_eff) if c_eff > 0.0 else 0.0
            mpc_drop = False
            mpc_overshoot_risk = False
            if (
                ctx.predict_trajectory_fn is not None
                and not ctx.in_recovery
                and error >= 0.0
                and ctx.hours_until_next_hc > 0.5
                and delta_t_equiv >= rule_b_threshold
            ):
                sim_h = min(ctx.hours_until_next_hc, max(ctx.effective_dead_time * 1.5, 3.0))
                traj_free = ctx.predict_trajectory_fn(sim_h, 0.0, 15.0)
                if traj_free:
                    mpc_drop = (ctx.target_temp - min(traj_free)) > rule_b_threshold
                    is_running_now = ctx.fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
                    if not is_running_now and (projected_error > rule_b_threshold or mpc_drop):
                        min_steps = max(1, int(round(ctx.min_cycle_duration.total_seconds() / 900.0)))
                        pulse_h = min(sim_h, max(ctx.effective_dead_time + 1.5, min_steps * 0.25))
                        n_tot = max(min_steps, int(round(pulse_h / 0.25)))
                        u_prof = [1.0] * min_steps + [0.0] * max(0, n_tot - min_steps)
                        traj_pulse = ctx.predict_trajectory_fn(pulse_h, u_prof, 15.0)
                        if traj_pulse and ctx.hard_overshoot_margin > 0:
                            mpc_overshoot_risk = max(traj_pulse) >= (
                                ctx.target_temp + ctx.hard_overshoot_margin
                            )

            trajectory_drop = (
                (not ctx.in_recovery and projected_error > rule_b_threshold)
                or mpc_drop
                or (not ctx.in_recovery and error > ctx.rule_b_min_threshold)
            )
            if trajectory_drop:
                decision_set_this_tick = True
                comfort_override = error >= ctx.comfort_safety_deficit
                near_hc = ctx.hours_until_next_hc <= max(0.5, ctx.effective_dead_time * 0.5)
                is_running = ctx.fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
                has_meaningful_deficit = delta_t_equiv >= rule_b_threshold
                peak_cycle_latched = (
                    is_running and ctx.cycle_start_decision_key == DECISION_ANTICIPATED_DROP
                )
                if comfort_override or peak_cycle_latched or (
                    has_meaningful_deficit and not near_hc and not mpc_overshoot_risk
                ):
                    should_heat = True
                    decision_key = DECISION_ANTICIPATED_DROP
                    decision_reason = (
                        f"Peak-hour strict top-up: projected {round(proj_val, 2)}°C in "
                        f"{round(ctx.effective_dead_time, 2)}h (slope: {round(ctx.derivative_smooth, 3)}°C/h, "
                        f"threshold: {rule_b_threshold}°C, deficit before HC: "
                        f"{round(ctx.net_energy_needed_kwh, 2)} kWh / {round(delta_t_equiv, 2)}°C)"
                    )
                else:
                    should_heat = False
                    decision_key = DECISION_ENERGY_BALANCE_SATISFIED
                    if not has_meaningful_deficit:
                        decision_reason = (
                            f"Peak-hour cycle skipped: energy balance met before next HC "
                            f"(in-transit {round(ctx.e_transit_kwh, 2)} kWh, deficit {round(delta_t_equiv, 2)}°C < "
                            f"{rule_b_threshold}°C, {round(ctx.hours_until_next_hc, 1)}h to HC)"
                        )
                    elif near_hc:
                        decision_reason = (
                            f"Peak-hour cycle skipped: near off-peak window "
                            f"({round(ctx.hours_until_next_hc, 1)}h to HC, deficit {round(delta_t_equiv, 2)}°C)"
                        )
                    else:
                        decision_reason = (
                            f"Peak-hour cycle skipped: MPC overshoot risk for min cycle "
                            f"(projected peak >= target {ctx.target_temp}°C + {ctx.hard_overshoot_margin}°C, "
                            f"deficit {round(delta_t_equiv, 2)}°C)"
                        )

        # Rule C: Surface and ambient overshoot protection
        if error < -0.6 or (projected_error < -0.8 and ctx.cur_temp >= ctx.target_temp):
            should_heat = False
            decision_key = DECISION_OVERSHOOT_CUTOFF
            decision_reason = (
                f"Overshoot prevention cutoff: curr {ctx.cur_temp}°C, "
                f"projected {round(proj_val, 2)}°C (target: {ctx.target_temp}°C)"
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
            elif (now_utc - runaway_start).total_seconds() >= 1800:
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
