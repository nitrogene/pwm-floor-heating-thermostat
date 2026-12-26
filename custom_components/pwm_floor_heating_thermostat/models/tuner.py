"""Common history extraction, eligibility checks, and Nelder-Mead auto-tuner."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .base import ModelObservation, ThermalModelBase, TunableParam


@dataclass(frozen=True, slots=True)
class EligibilityReport:
    """Assessment of whether historical data is rich enough for identification."""

    eligible: bool
    reason_key: str | None
    days_covered: float
    cycle_count: int
    heating_hours: float
    mean_delta_t: float
    sample_count: int


@dataclass(frozen=True, slots=True)
class TuneResult:
    """Outcome of a model auto-tuning run."""

    model_id: str
    before_params: dict[str, float]
    after_params: dict[str, float]
    rms_before: float | None
    rms_after: float | None
    improved: bool
    eligibility: EligibilityReport
    validation_rms_before: float | None = None
    validation_rms_after: float | None = None
    confidence: str = "low"


def nelder_mead(
    objective: Callable[[list[float]], float],
    x0: list[float],
    bounds: Sequence[tuple[float, float]],
    max_iter: int = 100,
    tol: float = 1e-4,
) -> tuple[list[float], float]:
    """Minimize objective(x) subject to box bounds using pure-Python Nelder-Mead."""
    n = len(x0)
    if n == 0:
        return [], objective([])

    def _clamp(vec: list[float]) -> list[float]:
        return [max(lo, min(hi, float(v))) for v, (lo, hi) in zip(vec, bounds, strict=True)]

    start = _clamp(x0)
    simplex: list[tuple[list[float], float]] = [(start, objective(start))]

    for i in range(n):
        lo, hi = bounds[i]
        span = hi - lo
        step = max(abs(start[i]) * 0.15, span * 0.08, 1e-4)
        cand = list(start)
        cand[i] = start[i] + step if start[i] + step <= hi else start[i] - step
        cand = _clamp(cand)
        simplex.append((cand, objective(cand)))

    alpha = 1.0
    gamma = 2.0
    rho = 0.5
    sigma = 0.5

    for _ in range(max_iter):
        simplex.sort(key=lambda item: item[1])
        best_x, best_f = simplex[0]
        worst_x, worst_f = simplex[-1]
        second_worst_f = simplex[-2][1]

        if max(abs(x[i] - best_x[i]) for x, _ in simplex[1:] for i in range(n)) < tol and (
            abs(worst_f - best_f) < tol
        ):
            break

        centroid = [
            sum(simplex[k][0][i] for k in range(n)) / n for i in range(n)
        ]

        # Reflection
        xr = _clamp([centroid[i] + alpha * (centroid[i] - worst_x[i]) for i in range(n)])
        fr = objective(xr)

        if best_f <= fr < second_worst_f:
            simplex[-1] = (xr, fr)
            continue

        # Expansion
        if fr < best_f:
            xe = _clamp([centroid[i] + gamma * (xr[i] - centroid[i]) for i in range(n)])
            fe = objective(xe)
            simplex[-1] = (xe, fe) if fe < fr else (xr, fr)
            continue

        # Contraction
        if fr < worst_f:
            xc = _clamp([centroid[i] + rho * (xr[i] - centroid[i]) for i in range(n)])
            fc = objective(xc)
            if fc <= fr:
                simplex[-1] = (xc, fc)
                continue
        else:
            xc = _clamp([centroid[i] + rho * (worst_x[i] - centroid[i]) for i in range(n)])
            fc = objective(xc)
            if fc < worst_f:
                simplex[-1] = (xc, fc)
                continue

        # Shrink
        new_simplex = [simplex[0]]
        for x, _ in simplex[1:]:
            xs = _clamp([best_x[i] + sigma * (x[i] - best_x[i]) for i in range(n)])
            new_simplex.append((xs, objective(xs)))
        simplex = new_simplex

    simplex.sort(key=lambda item: item[1])
    return simplex[0]


def check_eligibility(
    observations: Sequence[ModelObservation],
    min_days: int = 7,
) -> EligibilityReport:
    """Verify whether observations satisfy duration, cycle, heating, and delta-T thresholds."""
    valid_obs = [o for o in observations if o.room_temp is not None]
    if len(valid_obs) < 24:
        return EligibilityReport(
            eligible=False,
            reason_key="insufficient_days",
            days_covered=0.0,
            cycle_count=0,
            heating_hours=0.0,
            mean_delta_t=0.0,
            sample_count=len(valid_obs),
        )

    span_hours = (valid_obs[-1].now_utc - valid_obs[0].now_utc).total_seconds() / 3600.0
    days_covered = round(span_hours / 24.0, 1)

    cycles = 0
    heating_sec = 0.0
    prev_heat = False
    delta_ts: list[float] = []

    for idx, obs in enumerate(valid_obs):
        if obs.heater_active and not prev_heat:
            cycles += 1
        if idx > 0 and obs.heater_active:
            dt_sec = (obs.now_utc - valid_obs[idx - 1].now_utc).total_seconds()
            if 0.0 < dt_sec <= 1800.0:
                heating_sec += dt_sec
        prev_heat = obs.heater_active
        if obs.room_temp is not None and obs.outdoor_temp is not None:
            delta_ts.append(obs.room_temp - obs.outdoor_temp)

    heating_hours = round(heating_sec / 3600.0, 2)
    mean_delta_t = round(sum(delta_ts) / len(delta_ts), 1) if delta_ts else 0.0

    required_hours = max(24.0, float(min_days) * 24.0 * 0.9)
    reason_key: str | None = None
    if span_hours < required_hours:
        reason_key = "insufficient_days"
    elif cycles < 3:
        reason_key = "insufficient_cycles"
    elif heating_hours < 2.0:
        reason_key = "insufficient_heating"
    elif mean_delta_t < 4.0:
        reason_key = "insufficient_delta_t"

    return EligibilityReport(
        eligible=reason_key is None,
        reason_key=reason_key,
        days_covered=days_covered,
        cycle_count=cycles,
        heating_hours=heating_hours,
        mean_delta_t=mean_delta_t,
        sample_count=len(valid_obs),
    )


def evaluate_model_train_val_rms(
    model_cls: type[ThermalModelBase],
    params: dict[str, float],
    context: dict[str, Any],
    observations: Sequence[ModelObservation],
    split_ts: datetime | None = None,
) -> tuple[float | None, float | None]:
    """Replay observations continuously and return (train_rms, validation_rms) split at split_ts.

    Continuous replay preserves physical slab state across the train/validation boundary
    while keeping out-of-sample validation errors strictly separate from training errors.
    """
    if not observations:
        return None, None

    model = model_cls.from_tunable_params(params, context)
    warmup_cutoff = observations[0].now_utc + timedelta(hours=model.lookahead_hours + 1.0)
    train_sq: list[float] = []
    val_sq: list[float] = []

    for obs in observations:
        snap = model.update(obs)
        if (
            obs.now_utc >= warmup_cutoff
            and obs.room_temp is not None
            and snap.predicted_for_now is not None
        ):
            err = float(obs.room_temp) - float(snap.predicted_for_now)
            sq = err * err
            if split_ts is not None and obs.now_utc >= split_ts:
                val_sq.append(sq)
            else:
                train_sq.append(sq)

    train_rms = round(math.sqrt(sum(train_sq) / len(train_sq)), 4) if len(train_sq) >= 12 else None
    val_rms = round(math.sqrt(sum(val_sq) / len(val_sq)), 4) if len(val_sq) >= 12 else None
    return train_rms, val_rms


def evaluate_model_rms(
    model_cls: type[ThermalModelBase],
    params: dict[str, float],
    context: dict[str, Any],
    observations: Sequence[ModelObservation],
) -> float | None:
    """Replay observations on a fresh model copy and return prediction RMS (°C)."""
    train_rms, _ = evaluate_model_train_val_rms(model_cls, params, context, observations, split_ts=None)
    return train_rms


def compute_tuning_confidence(
    rms_train: float | None,
    rms_val: float | None,
    improved: bool,
    eligibility: EligibilityReport,
) -> str:
    """Classify auto-tune generalization confidence as 'high', 'medium', or 'low'."""
    if not improved or rms_train is None or rms_val is None:
        return "low"
    val_gap = rms_val - rms_train
    if rms_val > 0.35 or val_gap > 0.15:
        return "low"
    if (
        rms_val <= 0.20
        and val_gap <= 0.08
        and eligibility.days_covered >= 7.0
        and eligibility.cycle_count >= 5
    ):
        return "high"
    return "medium"


def tune_model(
    model_cls: type[ThermalModelBase],
    current_params: dict[str, float],
    context: dict[str, Any],
    observations: Sequence[ModelObservation],
    min_days: int = 7,
    max_iter: int = 90,
    validation_ratio: float = 0.25,
) -> TuneResult:
    """Optimize tunable model parameters on chronological train split and validate out-of-sample."""
    specs: tuple[TunableParam, ...] = model_cls.tunable_params()
    eligibility = check_eligibility(observations, min_days=min_days)
    before_clean = {
        spec.key: round(
            max(spec.min_val, min(spec.max_val, float(current_params.get(spec.key, spec.min_val)))),
            spec.precision,
        )
        for spec in specs
    }

    if not eligibility.eligible or not specs:
        return TuneResult(
            model_id=model_cls.model_id,
            before_params=before_clean,
            after_params=dict(before_clean),
            rms_before=None,
            rms_after=None,
            improved=False,
            eligibility=eligibility,
            validation_rms_before=None,
            validation_rms_after=None,
            confidence="low",
        )

    sorted_obs = sorted(observations, key=lambda o: o.now_utc)
    split_ts: datetime | None = None
    train_obs: Sequence[ModelObservation] = sorted_obs
    if 0.05 <= validation_ratio <= 0.45 and len(sorted_obs) >= 48:
        split_idx = int(len(sorted_obs) * (1.0 - validation_ratio))
        if 24 <= split_idx <= len(sorted_obs) - 24:
            split_ts = sorted_obs[split_idx].now_utc
            train_obs = sorted_obs[:split_idx]

    rms_before, val_rms_before = evaluate_model_train_val_rms(
        model_cls, before_clean, context, sorted_obs, split_ts=split_ts
    )
    bounds = [(spec.min_val, spec.max_val) for spec in specs]
    x0 = [before_clean[spec.key] for spec in specs]

    def _objective(vec: list[float]) -> float:
        cand = {spec.key: val for spec, val in zip(specs, vec, strict=True)}
        rms = evaluate_model_rms(model_cls, cand, context, train_obs)
        if rms is None:
            return 99.0
        return rms + model_cls.tuning_penalty(cand, context)

    best_vec, best_obj = nelder_mead(_objective, x0, bounds, max_iter=max_iter, tol=1e-4)
    after_clean = {
        spec.key: round(val, spec.precision)
        for spec, val in zip(specs, best_vec, strict=True)
    }
    rms_after, val_rms_after = evaluate_model_train_val_rms(
        model_cls, after_clean, context, sorted_obs, split_ts=split_ts
    )
    if rms_after is None:
        rms_after = round(best_obj, 4)

    train_improved = (
        rms_before is not None
        and rms_after is not None
        and rms_after < (rms_before - 0.005)
    )
    if val_rms_before is not None and val_rms_after is not None:
        improved = train_improved and val_rms_after < (val_rms_before - 0.005)
    else:
        improved = train_improved

    confidence = compute_tuning_confidence(rms_after, val_rms_after, improved, eligibility)

    return TuneResult(
        model_id=model_cls.model_id,
        before_params=before_clean,
        after_params=after_clean,
        rms_before=round(rms_before, 3) if rms_before is not None else None,
        rms_after=round(rms_after, 3) if rms_after is not None else None,
        improved=improved,
        eligibility=eligibility,
        validation_rms_before=round(val_rms_before, 3) if val_rms_before is not None else None,
        validation_rms_after=round(val_rms_after, 3) if val_rms_after is not None else None,
        confidence=confidence,
    )


def resample_series_to_observations(
    room_series: Sequence[tuple[datetime, float]],
    outdoor_series: Sequence[tuple[datetime, float]],
    heater_series: Sequence[tuple[datetime, bool]],
    window_series: Sequence[tuple[datetime, bool]],
    start_utc: datetime,
    end_utc: datetime,
    step_minutes: int = 5,
) -> list[ModelObservation]:
    """Resample sparse timestamped series into uniform ModelObservation steps."""
    if not room_series or end_utc <= start_utc:
        return []

    def _advance_float(
        series: Sequence[tuple[datetime, float]], idx: int, t: datetime, cur: float | None
    ) -> tuple[int, float | None]:
        while idx < len(series) and series[idx][0] <= t:
            cur = series[idx][1]
            idx += 1
        return idx, cur

    def _advance_bool(
        series: Sequence[tuple[datetime, bool]], idx: int, t: datetime, cur: bool
    ) -> tuple[int, bool]:
        while idx < len(series) and series[idx][0] <= t:
            cur = series[idx][1]
            idx += 1
        return idx, cur

    r_idx = o_idx = h_idx = w_idx = 0
    cur_room: float | None = None
    cur_out: float | None = None
    cur_heat = False
    cur_win = False

    step = timedelta(minutes=step_minutes)
    t = start_utc
    out: list[ModelObservation] = []
    while t <= end_utc:
        r_idx, cur_room = _advance_float(room_series, r_idx, t, cur_room)
        o_idx, cur_out = _advance_float(outdoor_series, o_idx, t, cur_out)
        h_idx, cur_heat = _advance_bool(heater_series, h_idx, t, cur_heat)
        w_idx, cur_win = _advance_bool(window_series, w_idx, t, cur_win)
        if cur_room is not None:
            out.append(
                ModelObservation(
                    now_utc=t,
                    room_temp=None if cur_win else cur_room,
                    outdoor_temp=cur_out,
                    heater_active=cur_heat,
                )
            )
        t += step
    return out


async def async_load_history_observations(
    hass: Any,
    config: dict[str, Any],
    days: int,
) -> list[ModelObservation]:
    """Load and resample Home Assistant recorder history into ModelObservation list."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.history import get_significant_states
    from homeassistant.util import dt as dt_util

    target_sensor = config.get("target_sensor")
    outdoor_sensor = config.get("outdoor_sensor")
    heater_entity = (
        config.get("observed_heater")
        if config.get("dry_run") and config.get("observed_heater")
        else config.get("heater")
    )
    window_sensor = config.get("window_sensor")

    entity_ids = [eid for eid in (target_sensor, outdoor_sensor, heater_entity, window_sensor) if eid]
    if not target_sensor or not entity_ids:
        return []

    end_utc = dt_util.utcnow()
    start_utc = end_utc - timedelta(days=max(1, int(days)))

    def _fetch() -> dict[str, list[Any]]:
        return get_significant_states(
            hass,
            start_utc,
            end_utc,
            entity_ids=entity_ids,
            include_start_time_state=True,
            significant_changes_only=False,
            minimal_response=False,
        )

    states_by_id = await get_instance(hass).async_add_executor_job(_fetch)

    def _parse_float_series(eid: str | None) -> list[tuple[datetime, float]]:
        if not eid:
            return []
        res: list[tuple[datetime, float]] = []
        for st in states_by_id.get(eid, []):
            try:
                val = float(st.state)
            except (ValueError, TypeError):
                continue
            ts = st.last_changed or st.last_updated
            if ts is not None:
                res.append((ts, val))
        return res

    def _parse_bool_series(eid: str | None) -> list[tuple[datetime, bool]]:
        if not eid:
            return []
        res: list[tuple[datetime, bool]] = []
        for st in states_by_id.get(eid, []):
            ts = st.last_changed or st.last_updated
            if ts is not None:
                res.append((ts, str(st.state).lower() in ("on", "true", "heat", "heating")))
        return res

    return resample_series_to_observations(
        room_series=_parse_float_series(target_sensor),
        outdoor_series=_parse_float_series(outdoor_sensor),
        heater_series=_parse_bool_series(heater_entity),
        window_series=_parse_bool_series(window_sensor),
        start_utc=start_utc,
        end_utc=end_utc,
        step_minutes=5,
    )
