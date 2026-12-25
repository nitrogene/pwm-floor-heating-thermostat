"""Weather demand curve cascade and open-window / post-airing recovery helpers."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from .const import (
    DEMAND_CURVE_TIER_KALATA_DERIVATIVE,
    DEMAND_CURVE_TIER_OUTDOOR_PERSISTENCE,
    DEMAND_CURVE_TIER_WEATHER_API,
    WINDOW_DERIVATIVE_THRESHOLD,
)

_LOGGER = logging.getLogger(__name__)


def build_hourly_demand_curve(
    target_temp: float,
    effective_heat_loss_wk: float,
    effective_capacity_kwh_k: float,
    forecast_curve: list[tuple[datetime, float]],
    outdoor_temp: float | None,
    outdoor_sensor_stale: bool,
    outdoor_history_24h: list[tuple[datetime, float]],
    derivative_smooth: float | None,
) -> tuple[list[float], str, float | None, bool]:
    """Build 24h hourly thermal demand curve (kW) using strict 3-tier fallback cascade."""
    if forecast_curve:
        temps = [val for _, val in forecast_curve]
        while len(temps) < 24:
            temps.append(temps[-1])
        temps = temps[:24]
        avg_ext = round(sum(temps) / len(temps), 2)
        curve_kw = [
            (effective_heat_loss_wk * max(0.0, target_temp - t_ext)) / 1000.0 for t_ext in temps
        ]
        return curve_kw, DEMAND_CURVE_TIER_WEATHER_API, avg_ext, False

    if outdoor_temp is not None and not outdoor_sensor_stale:
        if len(outdoor_history_24h) >= 3:
            hist_temps = [v for _, v in outdoor_history_24h]
            shift = outdoor_temp - hist_temps[-1]
            temps = [hist_temps[i % len(hist_temps)] + (shift * 0.5) for i in range(24)]
        else:
            temps = [float(outdoor_temp)] * 24
        avg_ext = round(sum(temps) / len(temps), 2)
        curve_kw = [
            (effective_heat_loss_wk * max(0.0, target_temp - t_ext)) / 1000.0 for t_ext in temps
        ]
        return curve_kw, DEMAND_CURVE_TIER_OUTDOOR_PERSISTENCE, avg_ext, True

    cooling_rate = max(0.0, -derivative_smooth) if derivative_smooth is not None else 0.0
    p_kw = effective_capacity_kwh_k * cooling_rate
    return [p_kw] * 24, DEMAND_CURVE_TIER_KALATA_DERIVATIVE, None, True


def integrate_demand_curve_kwh(curve_kw: list[float], hours: float) -> float:
    """Integrate hourly power demand curve (kW) over a fractional horizon in hours."""
    if not curve_kw or hours <= 0.0:
        return 0.0
    capped_h = min(float(len(curve_kw)), hours)
    whole = int(capped_h)
    frac = capped_h - whole
    total = sum(curve_kw[:whole])
    if frac > 0.0 and whole < len(curve_kw):
        total += curve_kw[whole] * frac
    return total


def evaluate_window_open_state(
    now_utc: datetime,
    window_detection_active: bool,
    physical_window_state: str | None,
    has_physical_sensor: bool,
    window_open: bool,
    window_open_time: datetime | None,
    last_window_open_ts: datetime | None,
    window_timeout: timedelta,
    window_drop_threshold: float,
    derivative_smooth: float,
    cur_temp: float | None,
    temp_history: list[tuple[datetime, float]],
) -> dict[str, Any]:
    """Evaluate open-window state from physical contact sensor or rapid thermal drop."""
    if not window_detection_active:
        return {
            "window_open": False,
            "window_open_time": None,
            "last_window_open_ts": last_window_open_ts,
        }

    new_open = window_open
    new_open_time = window_open_time
    new_last_ts = last_window_open_ts

    if has_physical_sensor:
        if physical_window_state is not None:
            new_open = physical_window_state == "on"
            if new_open:
                new_last_ts = now_utc
                if new_open_time is None:
                    new_open_time = now_utc
            else:
                new_open_time = None
    else:
        if new_open:
            if new_open_time and (now_utc - new_open_time) >= window_timeout:
                _LOGGER.info(
                    "Window open timeout reached (%s). Resuming heating operation.",
                    window_timeout,
                )
                new_open = False
                new_open_time = None
            elif derivative_smooth > 0.2:
                _LOGGER.info(
                    "Window closed: temperature recovery observed (+%.2f°C/h). Resuming operation.",
                    derivative_smooth,
                )
                new_open = False
                new_open_time = None
        else:
            cutoff_15m = now_utc - timedelta(minutes=15)
            recent_temps = [v for t, v in temp_history if t >= cutoff_15m]
            if recent_temps and cur_temp is not None:
                drop = max(recent_temps) - cur_temp
                if drop >= window_drop_threshold or (
                    derivative_smooth <= WINDOW_DERIVATIVE_THRESHOLD and drop >= 0.2
                ):
                    new_open = True
                    new_open_time = now_utc
                    new_last_ts = now_utc
                    _LOGGER.warning(
                        "Rapid thermal drop detected (drop %.2f°C in <= 15 min, slope %.2f°C/h). "
                        "Suspending heating.",
                        drop,
                        derivative_smooth,
                    )

    return {
        "window_open": new_open,
        "window_open_time": new_open_time,
        "last_window_open_ts": new_last_ts,
    }


def update_window_recovery_state(
    now: datetime,
    was_window_open: bool,
    window_open: bool,
    window_recovery_until: datetime | None,
    post_airing_recovery_minutes: int,
    post_airing_recovery_tolerance: float,
    cur_temp: float | None,
    filtered_temp: float | None,
    pre_airing_temp: float | None = None,
) -> dict[str, Any]:
    """Arm or clear post-airing recovery damping on window closure and early convergence."""
    reset_deriv = False
    new_recovery_until = window_recovery_until
    new_filtered = filtered_temp
    new_pre_airing = pre_airing_temp
    update_obs_ts = False

    if not was_window_open and window_open:
        if new_pre_airing is None:
            new_pre_airing = filtered_temp if filtered_temp is not None else cur_temp

    if was_window_open and not window_open:
        if post_airing_recovery_minutes > 0:
            new_recovery_until = now + timedelta(minutes=post_airing_recovery_minutes)
            if new_pre_airing is None:
                new_pre_airing = filtered_temp if filtered_temp is not None else cur_temp
        else:
            new_pre_airing = None
        reset_deriv = True
    elif new_recovery_until is not None:
        timeout_reached = now >= new_recovery_until
        ref_temp = new_pre_airing if new_pre_airing is not None else filtered_temp
        recovered_early = (
            cur_temp is not None
            and ref_temp is not None
            and cur_temp >= (ref_temp - post_airing_recovery_tolerance)
        )
        if timeout_reached or recovered_early:
            new_recovery_until = None
            new_pre_airing = None
            if cur_temp is not None:
                new_filtered = cur_temp
            reset_deriv = True
            update_obs_ts = True
    elif not window_open:
        new_pre_airing = None

    return {
        "was_window_open": window_open,
        "window_recovery_until": new_recovery_until,
        "pre_airing_temp": new_pre_airing,
        "reset_derivative": reset_deriv,
        "filtered_temp": new_filtered,
        "update_observer_ts": update_obs_ts,
    }


_WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _parse_hhmm_minutes(raw: Any) -> int | None:
    """Parse 'HH:MM', 'HH:MM:SS', or datetime.time into minutes from midnight (0..1440)."""
    if hasattr(raw, "hour") and hasattr(raw, "minute"):
        return int(raw.hour) * 60 + int(raw.minute)
    if not isinstance(raw, str):
        return None
    parts = raw.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return None
    if hour == 24 and minute == 0:
        return 1440
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def parse_schedule_blocks(
    schedule_data: dict[str, Any] | None,
) -> dict[int, list[tuple[int, int, str | None, float | None]]]:
    """Parse Home Assistant schedule.get_schedule payload into weekday blocks.

    Each block tuple is (start_min, end_min, optional_preset, optional_temp).
    """
    parsed: dict[int, list[tuple[int, int, str | None, float | None]]] = {
        idx: [] for idx in range(7)
    }
    if not isinstance(schedule_data, dict):
        return parsed

    for day_idx, day_name in enumerate(_WEEKDAY_NAMES):
        entries = schedule_data.get(day_name)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            start_min = _parse_hhmm_minutes(entry.get("from"))
            end_min = _parse_hhmm_minutes(entry.get("to"))
            if start_min is None or end_min is None:
                continue
            if (end_min == 0 and start_min > 0) or end_min == 1439:
                end_min = 1440
            if end_min <= start_min:
                continue
            data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
            raw_preset = data.get("preset")
            preset = str(raw_preset).strip().lower() if raw_preset is not None else None
            temp: float | None = None
            if data.get("temperature") is not None:
                try:
                    temp = float(data["temperature"])
                except (TypeError, ValueError):
                    temp = None
            parsed[day_idx].append((start_min, end_min, preset, temp))
        parsed[day_idx].sort(key=lambda b: b[0])
    return parsed


def resolve_schedule_temp_at(
    ts_utc: datetime,
    blocks: dict[int, list[tuple[int, int, str | None, float | None]]],
    comfort_temp: float,
    eco_temp: float,
    away_temp: float,
) -> float:
    """Resolve target temperature from parsed schedule blocks at a UTC timestamp."""
    from homeassistant.util import dt as dt_util

    ts_local = dt_util.as_local(ts_utc)
    day_idx = ts_local.weekday()
    minute_of_day = ts_local.hour * 60 + ts_local.minute

    for start_min, end_min, preset, temp in blocks.get(day_idx, ()):
        if start_min <= minute_of_day < end_min:
            if temp is not None:
                return temp
            if preset == "away":
                return away_temp
            if preset == "eco":
                return eco_temp
            return comfort_temp
    return eco_temp


def find_next_schedule_transition(
    now_utc: datetime,
    blocks: dict[int, list[tuple[int, int, str | None, float | None]]],
    comfort_temp: float,
    eco_temp: float,
    away_temp: float,
    horizon_days: int = 7,
) -> tuple[datetime | None, float | None]:
    """Find the next target temperature transition within horizon_days."""
    from homeassistant.util import dt as dt_util

    if not any(blocks.values()):
        return None, None

    current_temp = resolve_schedule_temp_at(now_utc, blocks, comfort_temp, eco_temp, away_temp)
    base_local = dt_util.as_local(now_utc).replace(second=0, microsecond=0)
    local_tz = base_local.tzinfo
    base_utc = dt_util.as_utc(base_local)

    # Candidate timestamps are only block boundaries (from / to) across the next horizon_days.
    # Build wall-clock datetimes in local_tz so DST transitions land on exact local HH:MM.
    candidates_utc: list[datetime] = []
    for day_offset in range(horizon_days + 1):
        day_date = base_local.date() + timedelta(days=day_offset)
        day_idx = day_date.weekday()
        for start_min, end_min, _preset, _temp in blocks.get(day_idx, ()):
            for m in (start_min, end_min):
                if m == 1440:
                    next_day = day_date + timedelta(days=1)
                    cand_local = datetime(
                        next_day.year, next_day.month, next_day.day, tzinfo=local_tz
                    )
                else:
                    cand_local = datetime(
                        day_date.year,
                        day_date.month,
                        day_date.day,
                        m // 60,
                        m % 60,
                        tzinfo=local_tz,
                    )
                cand_utc = dt_util.as_utc(cand_local)
                if cand_utc > base_utc:
                    candidates_utc.append(cand_utc)

    for cand_utc in sorted(set(candidates_utc)):
        next_temp = resolve_schedule_temp_at(cand_utc, blocks, comfort_temp, eco_temp, away_temp)
        if next_temp != current_temp:
            return cand_utc, next_temp
    return None, None
