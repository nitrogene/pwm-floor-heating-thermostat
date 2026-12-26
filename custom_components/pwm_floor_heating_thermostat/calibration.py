"""Online thermal calibration helpers (Mode A heat loss, Mode B adaptation, dead-time identification)."""

from __future__ import annotations

from datetime import datetime, timedelta

from .const import (
    AUTO_CALIBRATE_MAX_DEVIATION,
    AUTO_CALIBRATE_MIN_SAMPLES,
    DEAD_TIME_MAX_DEVIATION,
    DEAD_TIME_MIN_SAMPLES,
    HEAT_LOSS_SAMPLE_EMA_WEIGHT,
    MAX_HEAT_LOSS_WK,
    MIN_HEAT_LOSS_RATIO,
    MIN_HEAT_LOSS_WK,
)


def compute_effective_dead_time(
    base_dead_time: float,
    supports_online_calibration: bool,
    auto_calibrate_dead_time: bool,
    measured_hours: float | None,
    samples_count: int,
) -> float:
    """Return effective slab transport dead time theta (hours) with +/-25% safety clamp."""
    if (
        supports_online_calibration
        and auto_calibrate_dead_time
        and measured_hours is not None
        and samples_count >= DEAD_TIME_MIN_SAMPLES
    ):
        min_d = round((1.0 - DEAD_TIME_MAX_DEVIATION) * base_dead_time, 2)
        max_d = round((1.0 + DEAD_TIME_MAX_DEVIATION) * base_dead_time, 2)
        return round(max(min_d, min(max_d, measured_hours)), 2)
    return base_dead_time


def compute_effective_heat_loss(
    base_heat_loss: float,
    auto_calibrate_heat_loss: bool,
    measured_wk: float | None,
    samples_count: int,
    confidence_samples: int,
) -> float:
    """Compute Mode B two-stage adapted envelope heat loss H_eff (W/K)."""
    if (
        auto_calibrate_heat_loss
        and measured_wk is not None
        and samples_count >= AUTO_CALIBRATE_MIN_SAMPLES
    ):
        if samples_count >= confidence_samples:
            min_h_floor = max(MIN_HEAT_LOSS_WK, round(MIN_HEAT_LOSS_RATIO * base_heat_loss, 1))
            return round(max(min_h_floor, measured_wk), 1)
        min_h = round((1.0 - AUTO_CALIBRATE_MAX_DEVIATION) * base_heat_loss, 1)
        max_h = round((1.0 + AUTO_CALIBRATE_MAX_DEVIATION) * base_heat_loss, 1)
        return round(max(min_h, min(max_h, measured_wk)), 1)
    return base_heat_loss


def evaluate_mode_a_heat_loss_sample(
    now_utc: datetime,
    energy_balance_history: list[tuple[datetime, float, float, float]],
    cumulative_injected_kwh: float,
    cur_temp: float,
    outdoor_temp: float,
    effective_capacity_kwh_k: float,
    window_open: bool,
    last_window_open_ts: datetime | None,
    last_sample_ts: datetime | None,
    measured_wk: float | None,
    samples_count: int,
) -> tuple[list[tuple[datetime, float, float, float]], float | None, int, datetime | None, bool]:
    """Update 24h rolling energy balance history and emit a Mode A H (W/K) EMA sample when eligible.

    Returns (updated_history, measured_wk, samples_count, last_sample_ts, updated_flag).
    """
    eb_cutoff = now_utc - timedelta(hours=26)
    history = [entry for entry in energy_balance_history if entry[0] >= eb_cutoff]
    if not history or (now_utc - history[-1][0]).total_seconds() >= 3600.0:
        history.append(
            (
                now_utc,
                round(cumulative_injected_kwh, 4),
                float(cur_temp),
                float(outdoor_temp),
            )
        )

    sample_throttled = last_sample_ts is not None and (now_utc - last_sample_ts).total_seconds() < 3600.0
    if sample_throttled or len(history) < 20:
        return history, measured_wk, samples_count, last_sample_ts, False

    oldest_ts, oldest_kwh, oldest_tin, _ = history[0]
    newest_ts, newest_kwh, newest_tin, _ = history[-1]
    dt_span_h = (newest_ts - oldest_ts).total_seconds() / 3600.0
    window_contaminated = window_open or (
        last_window_open_ts is not None and last_window_open_ts >= oldest_ts
    )
    if dt_span_h < 20.0 or window_contaminated:
        return history, measured_wk, samples_count, last_sample_ts, False

    e_total_kwh = max(0.0, newest_kwh - oldest_kwh)
    avg_delta_t = sum(ti - to for _, _, ti, to in history) / len(history)
    if e_total_kwh <= 0.0 or avg_delta_t < 5.0:
        return history, measured_wk, samples_count, last_sample_ts, False

    delta_t_room = newest_tin - oldest_tin
    net_loss_kwh = e_total_kwh - (effective_capacity_kwh_k * delta_t_room)
    if net_loss_kwh <= 0.0:
        return history, measured_wk, samples_count, last_sample_ts, False

    sample_ua = (net_loss_kwh * 1000.0) / (dt_span_h * avg_delta_t)
    if not (MIN_HEAT_LOSS_WK <= sample_ua <= MAX_HEAT_LOSS_WK):
        return history, measured_wk, samples_count, last_sample_ts, False

    if measured_wk is None:
        new_measured = round(sample_ua, 1)
    else:
        new_measured = round(
            (1.0 - HEAT_LOSS_SAMPLE_EMA_WEIGHT) * measured_wk
            + HEAT_LOSS_SAMPLE_EMA_WEIGHT * sample_ua,
            1,
        )
    return history, new_measured, samples_count + 1, now_utc, True


def evaluate_dead_time_inflection(
    now_utc: datetime,
    cycle_start_time: datetime | None,
    cycle_started_from_rest: bool,
    heating_start_derivative: float | None,
    derivative_smooth: float,
    measured_hours: float | None,
    samples_count: int,
) -> tuple[float | None, int, bool]:
    """Identify slab transport dead time theta when slope inflects past +0.05 C/h.

    Returns (new_measured_hours, new_samples_count, inflection_consumed).
    """
    if (
        cycle_start_time is None
        or not cycle_started_from_rest
        or heating_start_derivative is None
        or heating_start_derivative > 0.0
        or derivative_smooth < 0.05
    ):
        return measured_hours, samples_count, False

    measured_theta = (now_utc - cycle_start_time).total_seconds() / 3600.0
    if 0.5 <= measured_theta <= 5.0:
        if measured_hours is None:
            new_measured = round(measured_theta, 2)
        else:
            new_measured = round(0.90 * measured_hours + 0.10 * measured_theta, 2)
        return new_measured, samples_count + 1, True
    return measured_hours, samples_count, True
