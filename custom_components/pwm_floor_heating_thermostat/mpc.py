"""Pure-Python per-zone finite-horizon Model Predictive Control (MPC) optimizer."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .const import (
    DECISION_ANTICIPATED_DROP,
    DECISION_ENERGY_BALANCE_SATISFIED,
    DECISION_IDLE,
    DECISION_OFF_PEAK_DEFERRED,
    DECISION_OFF_PEAK_PRECHARGE,
    DECISION_POST_AIRING_RECOVERY,
    DEFAULT_MPC_ENERGY_WEIGHT,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
)

if TYPE_CHECKING:
    from .strategy import StrategyContext, StrategyDecision

MPC_STEP_MINUTES = 30.0
MPC_STEP_HOURS = MPC_STEP_MINUTES / 60.0

# Cost weights calibrated for heavy-inertia floor heating slabs
MPC_W_COLD = 18.0
MPC_W_WARM = 12.0
MPC_W_ENERGY = DEFAULT_MPC_ENERGY_WEIGHT
MPC_HARD_CEILING_BARRIER = 100.0
MPC_PEAK_DEADBAND_C = 0.20
MPC_TAIL_WEIGHT = 0.5


def _max_block_duration(
    start: int,
    off_peak_flags: list[bool],
    max_steps: int,
    peak_max_steps: int,
    n_steps: int,
    initial_peak_steps: int = 0,
) -> int:
    """Return max valid continuous run length starting at `start` under global and HP caps."""
    limit = min(max_steps, n_steps - start)
    consec_hp = initial_peak_steps
    dur = 0
    for offset in range(limit):
        if off_peak_flags[start + offset]:
            consec_hp = 0
        else:
            consec_hp += 1
            if consec_hp > peak_max_steps:
                break
        dur += 1
    return dur


def build_off_peak_horizon_flags(
    now_utc: datetime,
    n_steps: int,
    step_hours: float,
    off_peak_active: bool,
    t_hc_end: datetime | None,
    hours_until_next_hc: float,
    off_peak_duration_hours: float,
) -> list[bool]:
    """Reconstruct boolean off-peak tariff flags across the MPC prediction horizon."""
    hc_dur = max(1.0, min(16.0, float(off_peak_duration_hours)))
    flags: list[bool] = []

    if off_peak_active:
        rem_hc = (
            max(0.0, (t_hc_end - now_utc).total_seconds() / 3600.0)
            if t_hc_end is not None
            else hc_dur
        )
        next_hc_start = rem_hc + max(0.0, 24.0 - hc_dur)
        for i in range(n_steps):
            t_mid = (i + 0.5) * step_hours
            flags.append(t_mid < rem_hc or (next_hc_start <= t_mid < next_hc_start + hc_dur))
    else:
        for i in range(n_steps):
            t_mid = (i + 0.5) * step_hours
            flags.append(hours_until_next_hc <= t_mid < hours_until_next_hc + hc_dur)
    return flags


def _generate_candidate_profiles(
    n_steps: int,
    min_steps: int,
    max_steps: int,
    is_running: bool,
    lock_steps: int,
    min_off_wait_steps: int,
    off_peak_flags: list[bool],
    peak_max_steps: int | None = None,
    elapsed_run_steps: int = 0,
) -> list[list[float]]:
    """Generate physically valid 0-, 1-, and 2-block compressor control sequences."""
    eff_peak_max = max_steps if peak_max_steps is None else max(min_steps, min(max_steps, peak_max_steps))
    profiles: list[list[float]] = []
    seen: set[tuple[int, ...]] = set()

    def _add(bits: list[int]) -> None:
        key = tuple(bits)
        if key not in seen:
            seen.add(key)
            profiles.append([float(b) for b in bits])

    # Baseline: stop as soon as allowed (or stay off)
    if is_running:
        base = [1 if i < lock_steps else 0 for i in range(n_steps)]
        _add(base)
        rem_global_max = max(lock_steps, max_steps - max(0, elapsed_run_steps))
        init_hp = max(0, elapsed_run_steps) if not off_peak_flags[0] else 0
        rem_run_max = max(
            lock_steps,
            _max_block_duration(0, off_peak_flags, rem_global_max, eff_peak_max, n_steps, init_hp),
        )
        # Continue current run for various durations up to remaining allowed run cap
        for dur in range(max(1, lock_steps), min(rem_run_max, n_steps) + 1):
            _add([1 if i < dur else 0 for i in range(n_steps)])

        # Continue briefly (stop at lock_steps) + schedule a future off-peak block if one starts later
        first_hc_after = next(
            (i for i in range(lock_steps + 1, n_steps) if off_peak_flags[i] and not off_peak_flags[i - 1]),
            None,
        )
        if first_hc_after is not None:
            hc_max_d = _max_block_duration(first_hc_after, off_peak_flags, max_steps, eff_peak_max, n_steps)
            for d2 in sorted({min_steps, min(hc_max_d, min_steps + 2), min(hc_max_d, min_steps + 4)}):
                if min_steps <= d2 <= hc_max_d and first_hc_after + d2 <= n_steps:
                    vec = [1 if i < lock_steps else 0 for i in range(n_steps)]
                    for j in range(first_hc_after, first_hc_after + d2):
                        vec[j] = 1
                    _add(vec)

        # Stop at lock_steps + future HP top-up block (useful on 12-24h horizons far from HC)
        gap_steps = max(2, min_steps)
        hp_search_start = lock_steps + gap_steps
        for s2 in range(hp_search_start, max(hp_search_start, n_steps - min_steps + 1), 4):
            if off_peak_flags[s2]:
                continue
            max_d2 = _max_block_duration(s2, off_peak_flags, max_steps, eff_peak_max, n_steps)
            for d2 in sorted({min_steps, min(max_d2, min_steps + 1)}):
                if min_steps <= d2 <= max_d2 and s2 + d2 <= n_steps:
                    vec = [1 if i < lock_steps else 0 for i in range(n_steps)]
                    for j in range(s2, s2 + d2):
                        vec[j] = 1
                    _add(vec)
        return profiles

    # Currently OFF (IDLE or WAITING_MIN_OFF)
    _add([0] * n_steps)
    start_min = min(n_steps, max(0, min_off_wait_steps))

    # 1-block candidates: scan start steps and durations
    # Fine grid near now (first 6 steps), 2-step grid further out
    start_candidates = [s for s in range(start_min, max(start_min, n_steps - min_steps + 1)) if s < 6 or s % 2 == 0]
    for s in start_candidates:
        max_d = _max_block_duration(s, off_peak_flags, max_steps, eff_peak_max, n_steps)
        if max_d < min_steps:
            continue
        dur_candidates = sorted(
            {
                d
                for d in (
                    min_steps,
                    min_steps + 1,
                    min_steps + 2,
                    min_steps + 3,
                    min_steps + 4,
                    min_steps + 6,
                    max_d,
                )
                if min_steps <= d <= max_d
            }
        )
        for d in dur_candidates:
            _add([1 if s <= i < s + d else 0 for i in range(n_steps)])

    # 2-block candidates when starting in HP: short immediate peak top-up + upcoming off-peak charge
    if not off_peak_flags[0]:
        hc_start = next((i for i in range(start_min + min_steps + 1, n_steps) if off_peak_flags[i]), None)
        if hc_start is not None:
            hc_end = next((i for i in range(hc_start, n_steps) if not off_peak_flags[i]), n_steps)
            hc_len = hc_end - hc_start
            max_d1 = _max_block_duration(start_min, off_peak_flags, max_steps, eff_peak_max, n_steps)
            for d1 in sorted({min_steps, min(max_d1, min_steps + 1)}):
                if min_steps <= d1 <= max_d1 and start_min + d1 + 1 <= hc_start:
                    for d2 in sorted({min_steps, min(max_steps, max(min_steps, hc_len // 2)), min(max_steps, hc_len)}):
                        if min_steps <= d2 <= hc_len and hc_start + d2 <= n_steps:
                            s2 = max(hc_start, hc_end - d2)
                            vec = [0] * n_steps
                            for j in range(start_min, start_min + d1):
                                vec[j] = 1
                            for j in range(s2, s2 + d2):
                                vec[j] = 1
                            _add(vec)
    else:
        # 2-block candidates when starting in HC on longer horizons:
        # trailing HC precharge + later HP top-up or next HC window
        hc_end = next((i for i in range(start_min, n_steps) if not off_peak_flags[i]), n_steps)
        hc_avail = hc_end - start_min
        if hc_avail >= min_steps and hc_end + min_steps + 2 <= n_steps:
            hc_durs = sorted(
                {
                    d
                    for d in (min_steps, min(max_steps, max(min_steps, hc_avail // 2)), min(max_steps, hc_avail))
                    if min_steps <= d <= min(max_steps, hc_avail)
                }
            )
            # Candidate second-block starts: midpoint & late HP, plus next HC start if in horizon
            next_hc_start = next((i for i in range(hc_end + 1, n_steps) if off_peak_flags[i]), None)
            hp_span = (next_hc_start if next_hc_start is not None else n_steps) - hc_end
            second_starts: set[int] = set()
            if hp_span >= min_steps + 4:
                second_starts.add(hc_end + hp_span // 2)
                second_starts.add(min(n_steps - min_steps, hc_end + (3 * hp_span) // 4))
            if next_hc_start is not None and next_hc_start + min_steps <= n_steps:
                second_starts.add(next_hc_start)

            for d1 in hc_durs:
                s1 = max(start_min, hc_end - d1)
                for s2 in sorted(second_starts):
                    if s2 <= s1 + d1:
                        continue
                    max_d2 = _max_block_duration(s2, off_peak_flags, max_steps, eff_peak_max, n_steps)
                    for d2 in sorted({min_steps, min(max_d2, min_steps + 1)}):
                        if min_steps <= d2 <= max_d2 and s2 + d2 <= n_steps:
                            vec = [0] * n_steps
                            for j in range(s1, s1 + d1):
                                vec[j] = 1
                            for j in range(s2, s2 + d2):
                                vec[j] = 1
                            _add(vec)

    return profiles


def evaluate_mpc_core(ctx: StrategyContext, rule_b_threshold: float) -> StrategyDecision:
    """Evaluate receding-horizon per-zone MPC over candidate compressor schedules."""
    from homeassistant.util import dt as dt_util

    from .strategy import StrategyDecision

    now_utc = ctx.now_utc
    is_running = ctx.fsm_state in (FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL)

    if ctx.cur_temp is None or (ctx.predict_trajectory_fn is None and ctx.predict_trajectories_batch_fn is None):
        return StrategyDecision(
            should_heat=False,
            decision_key=DECISION_IDLE,
            decision_reason="[MPC] Idle (waiting for temperature sensor / thermal model)",
            rule_b_threshold=rule_b_threshold,
            scheduled_off_peak_start_time=None,
            thermal_runaway_start_time=ctx.thermal_runaway_start_time,
        )

    if ctx.in_recovery:
        return StrategyDecision(
            should_heat=False,
            decision_key=DECISION_POST_AIRING_RECOVERY,
            decision_reason="[MPC] Post-airing recovery active (holding heating off while room stabilizes)",
            rule_b_threshold=rule_b_threshold,
            scheduled_off_peak_start_time=None,
            thermal_runaway_start_time=ctx.thermal_runaway_start_time,
        )

    horizon_h = max(6.0, min(24.0, float(ctx.mpc_horizon_hours)))
    n_steps = max(4, int(round(horizon_h / MPC_STEP_HOURS)))
    horizon_h = n_steps * MPC_STEP_HOURS

    # Free-coast diffusion tail captures heat still stored in the slab at end of control horizon
    tail_steps = max(2, int(math.ceil(max(0.5, float(ctx.effective_dead_time)) / MPC_STEP_HOURS)))
    sim_steps = n_steps + tail_steps
    sim_horizon_h = sim_steps * MPC_STEP_HOURS

    min_steps = max(1, int(math.ceil(ctx.min_cycle_duration.total_seconds() / (MPC_STEP_MINUTES * 60.0))))
    max_run_min = ctx.max_continuous_run_minutes if ctx.max_continuous_run_minutes > 0 else int(horizon_h * 60)
    max_steps = max(min_steps, min(n_steps, int(max_run_min // MPC_STEP_MINUTES)))

    is_comfort_emergency = (ctx.target_temp - ctx.cur_temp) >= ctx.comfort_safety_deficit
    if ctx.peak_max_run_duration.total_seconds() > 0 and not is_comfort_emergency:
        peak_max_steps = max(
            min_steps,
            min(max_steps, int(ctx.peak_max_run_duration.total_seconds() // (MPC_STEP_MINUTES * 60.0))),
        )
    else:
        peak_max_steps = max_steps

    elapsed_run_steps = 0
    if is_running and ctx.cycle_start_time is not None:
        elapsed_run_sec = max(0.0, (now_utc - ctx.cycle_start_time).total_seconds())
        elapsed_run_steps = int(elapsed_run_sec // (MPC_STEP_MINUTES * 60.0))

    lock_steps = 0
    if ctx.fsm_state == FSM_RUNNING_MIN_LOCK and ctx.cycle_start_time is not None:
        rem_on_sec = max(
            0.0,
            ctx.min_cycle_duration.total_seconds() - (now_utc - ctx.cycle_start_time).total_seconds(),
        )
        lock_steps = int(math.ceil(rem_on_sec / (MPC_STEP_MINUTES * 60.0)))

    min_off_wait_steps = 0
    if ctx.fsm_state == FSM_WAITING_MIN_OFF and ctx.last_stop_time is not None:
        rem_off_sec = max(
            0.0,
            ctx.min_off_duration.total_seconds() - (now_utc - ctx.last_stop_time).total_seconds(),
        )
        min_off_wait_steps = int(math.ceil(rem_off_sec / (MPC_STEP_MINUTES * 60.0)))

    off_peak_flags_sim = build_off_peak_horizon_flags(
        now_utc=now_utc,
        n_steps=sim_steps,
        step_hours=MPC_STEP_HOURS,
        off_peak_active=ctx.off_peak_active,
        t_hc_end=ctx.t_hc_end,
        hours_until_next_hc=ctx.hours_until_next_hc,
        off_peak_duration_hours=ctx.off_peak_duration_hours,
    )
    off_peak_flags = off_peak_flags_sim[:n_steps]
    peak_ratio = max(1.0, float(ctx.mpc_peak_tariff_ratio))
    cycle_pen = max(0.0, float(ctx.mpc_cycle_penalty))
    energy_weight = max(0.0, float(ctx.mpc_energy_weight))
    targets = [
        ctx.target_temp_fn((i + 1) * MPC_STEP_HOURS) if ctx.target_temp_fn is not None else ctx.target_temp
        for i in range(sim_steps)
    ]

    candidates = _generate_candidate_profiles(
        n_steps=n_steps,
        min_steps=min_steps,
        max_steps=max_steps,
        is_running=is_running,
        lock_steps=lock_steps,
        min_off_wait_steps=min_off_wait_steps,
        off_peak_flags=off_peak_flags,
        peak_max_steps=peak_max_steps,
        elapsed_run_steps=elapsed_run_steps,
    )

    post_hc_steps = max(2, int(math.ceil((2.0 * ctx.effective_dead_time) / MPC_STEP_HOURS)))
    hc_deadband_flags: list[bool] = []
    steps_since_hc = post_hc_steps + 1
    for is_hc in off_peak_flags_sim:
        if is_hc:
            steps_since_hc = 0
            hc_deadband_flags.append(True)
        else:
            steps_since_hc += 1
            hc_deadband_flags.append(steps_since_hc <= post_hc_steps)

    tail_zeros = [0.0] * tail_steps
    u_sim_profiles = [u_prof + tail_zeros for u_prof in candidates]
    if ctx.predict_trajectories_batch_fn is not None:
        trajectories = ctx.predict_trajectories_batch_fn(sim_horizon_h, u_sim_profiles, MPC_STEP_MINUTES)
    else:
        assert ctx.predict_trajectory_fn is not None
        trajectories = [
            ctx.predict_trajectory_fn(sim_horizon_h, u_sim, MPC_STEP_MINUTES)
            for u_sim in u_sim_profiles
        ]

    best_cost = float("inf")
    best_profile: list[float] = candidates[0]
    for u_prof, traj in zip(candidates, trajectories, strict=False):
        if not traj or len(traj) < sim_steps:
            continue

        cost = 0.0
        prev_u = 1.0 if is_running else 0.0
        for i in range(n_steps):
            t_pred = traj[i]
            tgt = targets[i]
            u_i = u_prof[i]

            if t_pred < tgt:
                cold_err = tgt - t_pred
                cost += MPC_W_COLD * (cold_err * cold_err)
            else:
                # Allow off_peak_comfort_margin during HC and post-HC slab discharge
                deadband = ctx.off_peak_comfort_margin if hc_deadband_flags[i] else MPC_PEAK_DEADBAND_C
                if t_pred > tgt + deadband:
                    warm_err = t_pred - (tgt + deadband)
                    cost += MPC_W_WARM * (warm_err * warm_err)

            if ctx.hard_overshoot_margin > 0 and t_pred >= tgt + ctx.hard_overshoot_margin:
                cost += MPC_HARD_CEILING_BARRIER

            if u_i >= 0.5:
                tariff = 1.0 if off_peak_flags[i] else peak_ratio
                cost += energy_weight * tariff * MPC_STEP_HOURS
                if prev_u < 0.5:
                    cost += cycle_pen
            prev_u = u_i

        # Discounted terminal rollout over free-coast diffusion tail (u = 0)
        for i in range(n_steps, sim_steps):
            t_pred = traj[i]
            tgt = targets[i]
            if t_pred < tgt:
                cold_err = tgt - t_pred
                cost += MPC_TAIL_WEIGHT * MPC_W_COLD * (cold_err * cold_err)
            else:
                deadband = ctx.off_peak_comfort_margin if hc_deadband_flags[i] else MPC_PEAK_DEADBAND_C
                if t_pred > tgt + deadband:
                    warm_err = t_pred - (tgt + deadband)
                    cost += MPC_TAIL_WEIGHT * MPC_W_WARM * (warm_err * warm_err)
            if ctx.hard_overshoot_margin > 0 and t_pred >= tgt + ctx.hard_overshoot_margin:
                cost += MPC_TAIL_WEIGHT * MPC_HARD_CEILING_BARRIER

        if cost < best_cost:
            best_cost = cost
            best_profile = u_prof

    should_heat = best_profile[0] >= 0.5
    planned_hours = round(sum(best_profile) * MPC_STEP_HOURS, 2)
    next_start_idx = next((i for i, u_val in enumerate(best_profile) if u_val >= 0.5), None)
    scheduled_start = (
        now_utc + timedelta(hours=next_start_idx * MPC_STEP_HOURS)
        if (not should_heat and next_start_idx is not None)
        else None
    )

    if should_heat:
        if ctx.off_peak_active:
            decision_key = DECISION_OFF_PEAK_PRECHARGE
            decision_reason = (
                f"[MPC] Off-peak optimal charge ({planned_hours}h planned over {horizon_h:.0f}h, "
                f"cost={best_cost:.2f})"
            )
        else:
            decision_key = DECISION_ANTICIPATED_DROP
            decision_reason = (
                f"[MPC] Peak optimal top-up ({planned_hours}h planned over {horizon_h:.0f}h, "
                f"cost={best_cost:.2f})"
            )
    else:
        if scheduled_start is not None and ctx.off_peak_active:
            decision_key = DECISION_OFF_PEAK_DEFERRED
            decision_reason = (
                f"[MPC] Off-peak charge deferred to {dt_util.as_local(scheduled_start).strftime('%H:%M')} "
                f"({planned_hours}h planned, cost={best_cost:.2f})"
            )
        elif scheduled_start is not None:
            decision_key = DECISION_ENERGY_BALANCE_SATISFIED
            decision_reason = (
                f"[MPC] Waiting for optimal slot at {dt_util.as_local(scheduled_start).strftime('%H:%M')} "
                f"({planned_hours}h planned, cost={best_cost:.2f})"
            )
        else:
            decision_key = DECISION_IDLE
            decision_reason = (
                f"[MPC] Idle (no heating needed over {horizon_h:.0f}h horizon, cost={best_cost:.2f})"
            )

    return StrategyDecision(
        should_heat=should_heat,
        decision_key=decision_key,
        decision_reason=decision_reason,
        rule_b_threshold=rule_b_threshold,
        scheduled_off_peak_start_time=scheduled_start if ctx.off_peak_active else None,
        thermal_runaway_start_time=ctx.thermal_runaway_start_time,
    )
