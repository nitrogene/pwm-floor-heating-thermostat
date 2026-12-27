"""Abstract base contract for pluggable thermal models."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar


@dataclass(frozen=True, slots=True)
class TunableParam:
    """Descriptor for an auto-tunable thermal model parameter."""

    key: str
    label: str
    min_val: float
    max_val: float
    unit: str = ""
    precision: int = 4


@dataclass(frozen=True, slots=True)
class ModelObservation:
    """Single-step physical observation passed to a thermal model."""

    now_utc: datetime
    room_temp: float | None
    outdoor_temp: float | None
    heater_active: bool
    outdoor_forecast_hourly: list[tuple[datetime, float]] | None = None


@dataclass(slots=True)
class ModelSnapshot:
    """Standardized telemetry and state summary returned by a thermal model."""

    filtered_temp: float | None = None
    derivative_hourly: float | None = None
    projected_temp: float | None = None
    predicted_for_now: float | None = None
    model_error: float | None = None
    model_error_rms: float | None = None
    slab_temp_est: float | None = None
    slab_power_w: float | None = None
    heat_loss_power_w: float | None = None
    residual_power_w: float | None = None
    effective_heat_loss_wk: float | None = None
    effective_dead_time_hours: float | None = None
    effective_capacity_kwh_k: float | None = None
    free_gain_w: float | None = None


def resolve_outdoor_series(
    obs: ModelObservation,
    n_steps: int,
    dt_hours: float,
) -> list[float]:
    """Build a per-step outdoor temperature series over the prediction horizon."""
    fallback = obs.outdoor_temp if obs.outdoor_temp is not None else 5.0
    forecast = obs.outdoor_forecast_hourly
    if not forecast:
        return [fallback] * n_steps

    # Anchor at t=0 with current local outdoor measurement when available
    points: list[tuple[float, float]] = []
    if obs.outdoor_temp is not None:
        points.append((0.0, float(obs.outdoor_temp)))
    for ts, temp in forecast:
        offset_h = (ts - obs.now_utc).total_seconds() / 3600.0
        if offset_h > 0.05:
            points.append((offset_h, float(temp)))

    if not points:
        return [fallback] * n_steps
    points.sort(key=lambda item: item[0])

    out: list[float] = []
    idx = 0
    n_pts = len(points)
    for step in range(n_steps):
        t_h = step * dt_hours
        while idx + 1 < n_pts and points[idx + 1][0] <= t_h:
            idx += 1
        if idx + 1 < n_pts and points[idx][0] <= t_h <= points[idx + 1][0]:
            t0, v0 = points[idx]
            t1, v1 = points[idx + 1]
            alpha = (t_h - t0) / (t1 - t0) if t1 > t0 else 0.0
            out.append(v0 + alpha * (v1 - v0))
        else:
            out.append(points[idx][1])
    return out


def expand_u_profile(
    u_profile: list[float] | float,
    n_steps: int,
) -> list[float]:
    """Normalize a scalar or sequence compressor profile to n_steps in [0.0, 1.0]."""
    if isinstance(u_profile, int | float):
        val = max(0.0, min(1.0, float(u_profile)))
        return [val] * n_steps
    if not u_profile:
        return [0.0] * n_steps
    out = [max(0.0, min(1.0, float(v))) for v in u_profile[:n_steps]]
    if len(out) < n_steps:
        out.extend([out[-1]] * (n_steps - len(out)))
    return out


class ThermalModelBase(ABC):
    """Base interface implemented by all thermal models (active or shadow)."""

    model_id: ClassVar[str]
    display_name: ClassVar[str]
    short_label: ClassVar[str] = ""
    supports_slab_temp: ClassVar[bool] = False
    supports_online_calibration: ClassVar[bool] = False

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> ThermalModelBase:
        """Instantiate this thermal model from Home Assistant entry configuration."""
        raise NotImplementedError(f"{cls.__name__} must implement from_config()")

    def sync_calibration(
        self,
        effective_heat_loss_wk: float | None = None,
        effective_dead_time_hours: float | None = None,
    ) -> None:
        """Optionally synchronize external Mode A/B calibration values into the model."""
        return None

    @property
    @abstractmethod
    def lookahead_hours(self) -> float:
        """Default projection horizon (hours) used for projected_temp and error tracking."""

    @abstractmethod
    def update(self, obs: ModelObservation) -> ModelSnapshot:
        """Advance observer state with a new observation and update error metrics."""

    @abstractmethod
    def predict_trajectory(
        self,
        obs: ModelObservation,
        horizon_hours: float,
        u_profile: list[float] | float = 0.0,
        dt_minutes: float = 5.0,
    ) -> list[float]:
        """Simulate future room temperatures over horizon_hours without mutating state."""

    def predict_trajectories_batch(
        self,
        obs: ModelObservation,
        horizon_hours: float,
        u_profiles: list[list[float]],
        dt_minutes: float = 5.0,
    ) -> list[list[float]]:
        """Simulate multiple candidate control profiles over horizon_hours without mutating state."""
        return [
            self.predict_trajectory(obs, horizon_hours, u_profile=u_prof, dt_minutes=dt_minutes)
            for u_prof in u_profiles
        ]

    @abstractmethod
    def dump_state(self) -> dict[str, Any]:
        """Serialize internal model state to a JSON-compatible dictionary."""

    @abstractmethod
    def restore_state(self, data: dict[str, Any]) -> None:
        """Restore internal model state from a previously dumped dictionary."""

    def get_diagnostics(self) -> dict[str, Any]:
        """Return anonymized model-specific diagnostics."""
        return {"model_id": self.model_id}

    @classmethod
    def tunable_params(cls) -> tuple[TunableParam, ...]:
        """Return auto-tunable parameter descriptors for this model."""
        return ()

    @classmethod
    def from_tunable_params(
        cls,
        params: dict[str, float],
        context: dict[str, Any],
    ) -> ThermalModelBase:
        """Instantiate a clean model copy from candidate tunable parameters."""
        raise NotImplementedError(f"{cls.__name__} does not support auto-tuning")

    @classmethod
    def tuning_penalty(
        cls,
        params: dict[str, float],
        context: dict[str, Any],
    ) -> float:
        """Return optional non-negative physical regularization penalty (°C) for auto-tuning."""
        return 0.0
