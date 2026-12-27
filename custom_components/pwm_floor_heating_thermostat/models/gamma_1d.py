"""Gamma 1D + Kalata alpha-beta thermal model (legacy v0.6.2 engine)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, ClassVar

from .base import (
    ModelObservation,
    ModelSnapshot,
    ThermalModelBase,
    TunableParam,
    expand_u_profile,
    resolve_outdoor_series,
)


class Gamma1DModel(ThermalModelBase):
    """Decoupled 1D Kalata observer paired with 2nd-order gamma slab diffusion kernel."""

    model_id: ClassVar[str] = "gamma_1d"
    display_name: ClassVar[str] = "Gamma 1D + Kalata (Legacy v0.6.2)"
    supports_online_calibration: ClassVar[bool] = True
    short_label: ClassVar[str] = "Gamma 1D"
    supports_slab_temp: ClassVar[bool] = False

    def __init__(
        self,
        power_watts: float = 6500.0,
        heat_loss_wk: float = 60.0,
        thermal_capacity_kwh_k: float = 4.0,
        dead_time_hours: float = 2.25,
        kalata_process_noise: float = 0.001,
        eval_horizon_hours: float | None = None,
    ) -> None:
        """Initialize the Gamma 1D model parameters and internal state."""
        self._power_watts = max(100.0, float(power_watts))
        self._effective_heat_loss = max(0.5, float(heat_loss_wk))
        self._thermal_capacity_kwh_k = max(0.5, float(thermal_capacity_kwh_k))
        self._effective_dead_time = max(0.5, float(dead_time_hours))
        self._kalata_process_noise = max(0.0001, float(kalata_process_noise))
        self._eval_horizon_hours = (
            max(0.5, float(eval_horizon_hours)) if eval_horizon_hours is not None else None
        )

        # Kalata 1D observer state
        self._filtered_temp: float | None = None
        self._temp_derivative: float = 0.0
        self._derivative_smooth: float = 0.0
        self._observer_last_update: datetime | None = None
        self._was_frozen: bool = False

        # Gamma slab pulse history
        self._slab_energy_pulses: list[tuple[datetime, float]] = []
        self._last_energy_tick_ts: datetime | None = None
        self._slab_energy_in_transit_kwh: float = 0.0
        self._slab_power_w: float = 0.0
        self._heat_loss_power_w: float | None = None
        self._residual_power_w: float | None = None

        # Projection and error tracking
        self._projection_history: list[tuple[datetime, float]] = []
        self._model_error_history: list[tuple[datetime, float]] = []
        self._temp_projected: float | None = None
        self._temp_predicted_for_now: float | None = None
        self._model_error: float | None = None
        self._model_error_rms: float | None = None

    @property
    def lookahead_hours(self) -> float:
        """Default projection horizon equals effective slab dead time (or fixed eval horizon)."""
        return (
            self._eval_horizon_hours
            if self._eval_horizon_hours is not None
            else self._effective_dead_time
        )

    def _slab_pulse_window_hours(self) -> tuple[float, float, float]:
        """Return (delay_h, tau_diff_h, prune_horizon_h) for the 2nd-order gamma kernel."""
        theta = max(0.5, self._effective_dead_time)
        delay_h = 0.3 * theta
        tau_diff_h = 0.7 * theta
        prune_horizon_h = delay_h + 7.0 * tau_diff_h
        return delay_h, tau_diff_h, prune_horizon_h

    @staticmethod
    def _slab_gamma_cdf(age_h: float, delay_h: float, tau_diff_h: float) -> float:
        """Cumulative fraction of pulse energy released up to age_h."""
        u = age_h - delay_h
        if u <= 0.0:
            return 0.0
        x = u / tau_diff_h
        return 1.0 - (1.0 + x) * math.exp(-x)

    def _update_slab_pulses(self, now: datetime, heater_active: bool) -> None:
        """Record active compressor energy pulses and prune expired ones."""
        _, _, prune_horizon_h = self._slab_pulse_window_hours()
        cutoff = now - timedelta(hours=prune_horizon_h)
        self._slab_energy_pulses = [(ts, kwh) for ts, kwh in self._slab_energy_pulses if ts >= cutoff]

        if heater_active:
            if self._last_energy_tick_ts is not None:
                dt_h = (now - self._last_energy_tick_ts).total_seconds() / 3600.0
                if 0.0 < dt_h <= 4.0:
                    kwh = (self._power_watts / 1000.0) * dt_h
                    if kwh > 0.0:
                        self._slab_energy_pulses.append((now, kwh))
            self._last_energy_tick_ts = now
        else:
            self._last_energy_tick_ts = None

        self._slab_energy_in_transit_kwh = self._compute_slab_energy_in_transit(now)
        self._slab_power_w = self._compute_slab_power_w(now)

    def _compute_slab_energy_in_transit(self, now: datetime) -> float:
        """Compute thermal energy (kWh) still propagating through the slab."""
        delay_h, tau_diff_h, prune_horizon_h = self._slab_pulse_window_hours()
        total_kwh = 0.0
        for ts, pulse_kwh in self._slab_energy_pulses:
            age_h = (now - ts).total_seconds() / 3600.0
            if age_h < delay_h:
                total_kwh += pulse_kwh
            elif age_h < prune_horizon_h:
                total_kwh += pulse_kwh * (1.0 - self._slab_gamma_cdf(age_h, delay_h, tau_diff_h))
        return round(max(0.0, total_kwh), 3)

    def _compute_slab_energy_over_horizon(
        self,
        now: datetime,
        horizon_h: float,
        extra_pulses: list[tuple[datetime, float]] | None = None,
    ) -> float:
        """Compute slab thermal energy (kWh) released between now and now + horizon_h."""
        if horizon_h <= 0.0:
            return 0.0
        delay_h, tau_diff_h, prune_horizon_h = self._slab_pulse_window_hours()
        pulses = self._slab_energy_pulses if not extra_pulses else (self._slab_energy_pulses + extra_pulses)
        total_kwh = 0.0
        for ts, pulse_kwh in pulses:
            age_h = (now - ts).total_seconds() / 3600.0
            if age_h >= prune_horizon_h:
                continue
            base_age = max(0.0, age_h)
            cdf_start = self._slab_gamma_cdf(base_age, delay_h, tau_diff_h)
            cdf_end = self._slab_gamma_cdf(base_age + horizon_h, delay_h, tau_diff_h)
            if cdf_end > cdf_start:
                total_kwh += pulse_kwh * (cdf_end - cdf_start)
        return round(max(0.0, total_kwh), 3)

    def _compute_slab_power_w(self, now: datetime) -> float:
        """Compute instantaneous thermal power (W) currently released by active pulses."""
        delay_h, tau_diff_h, prune_horizon_h = self._slab_pulse_window_hours()
        total_kw = 0.0
        for ts, pulse_kwh in self._slab_energy_pulses:
            age_h = (now - ts).total_seconds() / 3600.0
            if delay_h < age_h < prune_horizon_h:
                u = age_h - delay_h
                kernel_per_h = (u / (tau_diff_h ** 2)) * math.exp(-u / tau_diff_h)
                total_kw += pulse_kwh * kernel_per_h
        return round(max(0.0, total_kw * 1000.0), 1)

    def update(self, obs: ModelObservation) -> ModelSnapshot:
        """Advance Kalata 1D observer and gamma slab kernel with new observation."""
        now = obs.now_utc
        self._update_slab_pulses(now, obs.heater_active)

        if obs.room_temp is None:
            cutoff_proj = now - timedelta(hours=max(4.0, (self.lookahead_hours * 2.0) + 1.0))
            self._projection_history = [(t, v) for t, v in self._projection_history if t >= cutoff_proj]
            cutoff_rms = now - timedelta(hours=24)
            self._model_error_history = [(t, e) for t, e in self._model_error_history if t >= cutoff_rms]
            if self._model_error_history:
                sq_sum = sum(err * err for _, err in self._model_error_history)
                self._model_error_rms = round(math.sqrt(sq_sum / len(self._model_error_history)), 2)
            if self._filtered_temp is None or obs.outdoor_temp is None:
                return self._build_snapshot(obs)
            self._was_frozen = True
            self._temp_derivative = 0.0
            self._derivative_smooth = 0.0
            self._observer_last_update = now
            self._temp_projected = round(self._filtered_temp, 2)
            self._heat_loss_power_w = round(
                self._effective_heat_loss * max(0.0, self._filtered_temp - obs.outdoor_temp), 1
            )
            self._residual_power_w = None
            self._projection_history.append((now, self._temp_projected))
            self._projection_history = [(t, v) for t, v in self._projection_history if t >= cutoff_proj]
            return self._build_snapshot(obs)

        cur_temp = float(obs.room_temp)

        if self._filtered_temp is None or self._observer_last_update is None:
            self._filtered_temp = cur_temp
            self._temp_derivative = 0.0
            self._derivative_smooth = 0.0
            self._observer_last_update = now
            self._temp_projected = cur_temp
            self._projection_history.append((now, self._temp_projected))
            return self._build_snapshot(obs)

        if self._was_frozen:
            self._was_frozen = False
            self._filtered_temp = cur_temp
            self._temp_derivative = 0.0
            self._derivative_smooth = 0.0
            self._observer_last_update = now

        dt = (now - self._observer_last_update).total_seconds() / 3600.0
        if dt > 0:
            if dt > 2.0:
                self._filtered_temp = cur_temp
                self._temp_derivative = 0.0
                self._derivative_smooth = 0.0
            else:
                t_pred = self._filtered_temp + (dt * self._temp_derivative)
                v_pred = self._temp_derivative
                innov = cur_temp - t_pred

                var_r = 0.0008333
                omega_0 = (self._kalata_process_noise / var_r) ** 0.25
                k_p = math.sqrt(2.0) * omega_0
                k_v = omega_0 ** 2

                alpha = min(0.5, k_p * dt)
                beta_over_dt = k_v * dt

                self._filtered_temp = t_pred + (alpha * innov)
                self._temp_derivative = max(-2.5, min(2.5, v_pred + (beta_over_dt * innov)))

                alpha_v = min(1.0, dt / 1.0)
                self._derivative_smooth += alpha_v * (self._temp_derivative - self._derivative_smooth)
                self._derivative_smooth = max(-2.5, min(2.5, self._derivative_smooth))
            self._observer_last_update = now

        c_eff = self._thermal_capacity_kwh_k
        eval_h = self.lookahead_hours
        e_slab_kwh = self._compute_slab_energy_over_horizon(now, eval_h)
        if obs.outdoor_temp is not None:
            p_ext_w = self._effective_heat_loss * max(0.0, self._filtered_temp - obs.outdoor_temp)
            self._heat_loss_power_w = round(p_ext_w, 1)
            e_ext_kwh = (p_ext_w / 1000.0) * eval_h
            p_net_obs_w = c_eff * self._derivative_smooth * 1000.0
            self._residual_power_w = round(p_net_obs_w - (self._slab_power_w - p_ext_w), 1)
        else:
            self._heat_loss_power_w = None
            e_ext_kwh = 0.0
            self._residual_power_w = None

        self._temp_projected = round(self._filtered_temp + ((e_slab_kwh - e_ext_kwh) / c_eff), 2)
        self._projection_history.append((now, self._temp_projected))

        cutoff_proj = now - timedelta(hours=max(4.0, (eval_h * 2.0) + 1.0))
        self._projection_history = [(t, v) for t, v in self._projection_history if t >= cutoff_proj]

        target_time = now - timedelta(hours=eval_h)
        past_proj: float | None = None
        for i in range(len(self._projection_history) - 1):
            t1, p1 = self._projection_history[i]
            t2, p2 = self._projection_history[i + 1]
            if t1 <= target_time <= t2:
                span = (t2 - t1).total_seconds()
                if span > 0:
                    frac = (target_time - t1).total_seconds() / span
                    past_proj = p1 + frac * (p2 - p1)
                else:
                    past_proj = p1
                break

        if past_proj is not None:
            self._temp_predicted_for_now = round(past_proj, 2)
            self._model_error = round(cur_temp - past_proj, 2)
            if not obs.heater_active and self._derivative_smooth <= 0.05:
                self._model_error_history.append((now, self._model_error))

            cutoff_rms = now - timedelta(hours=24)
            self._model_error_history = [
                (t, err) for t, err in self._model_error_history if t >= cutoff_rms
            ]
            if self._model_error_history:
                sq_sum = sum(err * err for _, err in self._model_error_history)
                self._model_error_rms = round(math.sqrt(sq_sum / len(self._model_error_history)), 2)

        return self._build_snapshot(obs)

    def _build_snapshot(self, obs: ModelObservation) -> ModelSnapshot:
        """Build a standardized ModelSnapshot from current Kalata + gamma state."""
        return ModelSnapshot(
            filtered_temp=round(self._filtered_temp, 2) if self._filtered_temp is not None else obs.room_temp,
            derivative_hourly=round(self._derivative_smooth, 3),
            projected_temp=self._temp_projected,
            predicted_for_now=self._temp_predicted_for_now,
            model_error=self._model_error,
            model_error_rms=self._model_error_rms,
            slab_temp_est=None,
            slab_power_w=self._slab_power_w,
            heat_loss_power_w=self._heat_loss_power_w,
            residual_power_w=self._residual_power_w,
            effective_heat_loss_wk=round(self._effective_heat_loss, 1),
            effective_dead_time_hours=round(self._effective_dead_time, 2),
            effective_capacity_kwh_k=round(self._thermal_capacity_kwh_k, 2),
        )

    def predict_trajectory(
        self,
        obs: ModelObservation,
        horizon_hours: float,
        u_profile: list[float] | float = 0.0,
        dt_minutes: float = 5.0,
    ) -> list[float]:
        """Simulate future room temperatures under gamma kernel without mutating state."""
        if (self._filtered_temp is None and obs.room_temp is None) or horizon_hours <= 0.0:
            return []

        dt_h = max(1.0, float(dt_minutes)) / 60.0
        n_steps = max(1, int(round(horizon_hours / dt_h)))
        t_ext_series = resolve_outdoor_series(obs, n_steps + 1, dt_h)
        u_series = expand_u_profile(u_profile, n_steps)

        tr = float(self._filtered_temp) if self._filtered_temp is not None else float(obs.room_temp)
        c_eff = self._thermal_capacity_kwh_k
        future_pulses: list[tuple[datetime, float]] = []
        out: list[float] = []

        for step in range(n_steps):
            t_cur = obs.now_utc + timedelta(hours=step * dt_h)
            if u_series[step] > 0.0:
                kwh = (self._power_watts / 1000.0) * dt_h * u_series[step]
                future_pulses.append((t_cur, kwh))
            e_slab = self._compute_slab_energy_over_horizon(t_cur, dt_h, extra_pulses=future_pulses)
            e_ext = (self._effective_heat_loss * max(0.0, tr - t_ext_series[step]) / 1000.0) * dt_h
            tr = tr + (e_slab - e_ext) / c_eff
            out.append(round(tr, 3))
        return out

    def predict_trajectories_batch(
        self,
        obs: ModelObservation,
        horizon_hours: float,
        u_profiles: list[list[float]],
        dt_minutes: float = 5.0,
    ) -> list[list[float]]:
        """Simulate multiple candidate profiles sharing precomputed outdoor series and gamma kernel."""
        if not u_profiles:
            return []
        if (self._filtered_temp is None and obs.room_temp is None) or horizon_hours <= 0.0:
            return [[] for _ in u_profiles]

        dt_h = max(1.0, float(dt_minutes)) / 60.0
        n_steps = max(1, int(round(horizon_hours / dt_h)))
        t_ext_series = resolve_outdoor_series(obs, n_steps + 1, dt_h)
        tr0 = float(self._filtered_temp) if self._filtered_temp is not None else float(obs.room_temp)
        c_eff = self._thermal_capacity_kwh_k
        step_kwh_full = (self._power_watts / 1000.0) * dt_h
        loss_factor = (self._effective_heat_loss / 1000.0) * dt_h

        delay_h, tau_diff_h, prune_horizon_h = self._slab_pulse_window_hours()
        # Precompute baseline energy released from existing past pulses at each future step
        base_slab_e: list[float] = []
        for step in range(n_steps):
            t_cur = obs.now_utc + timedelta(hours=step * dt_h)
            e_base = 0.0
            for ts, pulse_kwh in self._slab_energy_pulses:
                age_h = (t_cur - ts).total_seconds() / 3600.0
                if age_h >= prune_horizon_h:
                    continue
                base_age = max(0.0, age_h)
                cdf_start = self._slab_gamma_cdf(base_age, delay_h, tau_diff_h)
                cdf_end = self._slab_gamma_cdf(base_age + dt_h, delay_h, tau_diff_h)
                if cdf_end > cdf_start:
                    e_base += pulse_kwh * (cdf_end - cdf_start)
            base_slab_e.append(e_base)

        # Precompute gamma kernel release fractions for future pulses by step lag
        kernel_weights: list[float] = []
        for lag in range(n_steps):
            age_h = lag * dt_h
            if age_h >= prune_horizon_h:
                kernel_weights.append(0.0)
            else:
                cdf_start = self._slab_gamma_cdf(age_h, delay_h, tau_diff_h)
                cdf_end = self._slab_gamma_cdf(age_h + dt_h, delay_h, tau_diff_h)
                kernel_weights.append(max(0.0, cdf_end - cdf_start))

        results: list[list[float]] = []
        for u_prof in u_profiles:
            u_series = u_prof if len(u_prof) == n_steps else expand_u_profile(u_prof, n_steps)
            tr = tr0
            active_pulses: list[tuple[int, float]] = []
            out: list[float] = []
            for step in range(n_steps):
                u_val = u_series[step]
                if u_val > 0.0:
                    active_pulses.append((step, step_kwh_full * u_val))
                e_slab = base_slab_e[step]
                for p_step, p_kwh in active_pulses:
                    w = kernel_weights[step - p_step]
                    if w > 0.0:
                        e_slab += p_kwh * w
                e_slab_r = round(max(0.0, e_slab), 3)
                e_ext = loss_factor * max(0.0, tr - t_ext_series[step])
                tr = tr + (e_slab_r - e_ext) / c_eff
                out.append(round(tr, 3))
            results.append(out)
        return results

    def dump_state(self) -> dict[str, Any]:
        """Serialize Gamma 1D + Kalata state to JSON-compatible dict."""
        return {
            "filtered_temp": self._filtered_temp,
            "temp_derivative": self._temp_derivative,
            "derivative_smooth": self._derivative_smooth,
            "observer_last_update": self._observer_last_update.isoformat() if self._observer_last_update else None,
            "last_energy_tick_ts": self._last_energy_tick_ts.isoformat() if self._last_energy_tick_ts else None,
            "slab_energy_pulses": [[t.isoformat(), v] for t, v in self._slab_energy_pulses],
            "temp_projected": self._temp_projected,
            "temp_predicted_for_now": self._temp_predicted_for_now,
            "model_error": self._model_error,
            "model_error_rms": self._model_error_rms,
            "projection_history": [[t.isoformat(), v] for t, v in self._projection_history],
            "model_error_history": [[t.isoformat(), v] for t, v in self._model_error_history],
        }

    def restore_state(self, data: dict[str, Any]) -> None:
        """Restore Gamma 1D + Kalata state from JSON dict."""
        if not isinstance(data, dict):
            return
        self._filtered_temp = float(data["filtered_temp"]) if data.get("filtered_temp") is not None else None
        self._temp_derivative = float(data.get("temp_derivative", 0.0) or 0.0)
        self._derivative_smooth = float(data.get("derivative_smooth", 0.0) or 0.0)
        self._temp_projected = float(data["temp_projected"]) if data.get("temp_projected") is not None else None
        self._temp_predicted_for_now = (
            float(data["temp_predicted_for_now"]) if data.get("temp_predicted_for_now") is not None else None
        )
        self._model_error = float(data["model_error"]) if data.get("model_error") is not None else None
        self._model_error_rms = float(data["model_error_rms"]) if data.get("model_error_rms") is not None else None

        if isinstance(data.get("observer_last_update"), str):
            self._observer_last_update = datetime.fromisoformat(data["observer_last_update"])
        if isinstance(data.get("last_energy_tick_ts"), str):
            self._last_energy_tick_ts = datetime.fromisoformat(data["last_energy_tick_ts"])

        self._slab_energy_pulses = []
        for item in data.get("slab_energy_pulses", []):
            if isinstance(item, list) and len(item) == 2:
                self._slab_energy_pulses.append((datetime.fromisoformat(item[0]), float(item[1])))

        self._projection_history = []
        for item in data.get("projection_history", []):
            if isinstance(item, list) and len(item) == 2:
                self._projection_history.append((datetime.fromisoformat(item[0]), float(item[1])))

        self._model_error_history = []
        for item in data.get("model_error_history", []):
            if isinstance(item, list) and len(item) == 2:
                self._model_error_history.append((datetime.fromisoformat(item[0]), float(item[1])))

    def get_diagnostics(self) -> dict[str, Any]:
        """Return anonymized Gamma 1D diagnostics."""
        return {
            "model_id": self.model_id,
            "power_watts": self._power_watts,
            "effective_heat_loss_wk": self._effective_heat_loss,
            "thermal_capacity_kwh_k": self._thermal_capacity_kwh_k,
            "effective_dead_time_hours": self._effective_dead_time,
            "slab_energy_in_transit_kwh": self._slab_energy_in_transit_kwh,
            "model_error": self._model_error,
            "model_error_rms": self._model_error_rms,
        }

    @classmethod
    def tunable_params(cls) -> tuple[TunableParam, ...]:
        """Return auto-tunable parameter descriptors for Gamma 1D."""
        return (
            TunableParam("heat_loss_wk", "H (W/K)", 5.0, 300.0, "W/K", precision=1),
            TunableParam("thermal_capacity_kwh_k", "C_eff (kWh/K)", 1.5, 25.0, "kWh/K", precision=2),
            TunableParam("dead_time_hours", "Dead Time (h)", 0.75, 4.5, "h", precision=2),
        )

    @classmethod
    def from_tunable_params(
        cls,
        params: dict[str, float],
        context: dict[str, Any],
    ) -> Gamma1DModel:
        """Instantiate a clean Gamma1DModel copy from candidate parameters."""
        fixed_eval_h = float(context.get("dead_time_hours", 2.25))
        return cls(
            power_watts=float(context.get("power_watts", 6500.0)),
            heat_loss_wk=float(params.get("heat_loss_wk", context.get("heat_loss_wk", 60.0))),
            thermal_capacity_kwh_k=float(
                params.get("thermal_capacity_kwh_k", context.get("thermal_capacity_kwh_k", 4.0))
            ),
            dead_time_hours=float(params.get("dead_time_hours", fixed_eval_h)),
            kalata_process_noise=float(context.get("kalata_process_noise", 0.003)),
            eval_horizon_hours=fixed_eval_h,
        )

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Gamma1DModel:
        """Instantiate Gamma1DModel from Home Assistant entry configuration."""
        from ..const import (
            CONF_DEAD_TIME,
            CONF_HEAT_LOSS,
            CONF_KALATA_PROCESS_NOISE,
            CONF_POWER_WATTS,
            CONF_THERMAL_CAPACITY,
            DEFAULT_DEAD_TIME_HOURS,
            DEFAULT_HEAT_LOSS,
            DEFAULT_KALATA_PROCESS_NOISE,
            DEFAULT_POWER_WATTS,
            DEFAULT_THERMAL_CAPACITY_KWH_K,
        )

        return cls(
            power_watts=float(config.get(CONF_POWER_WATTS, DEFAULT_POWER_WATTS)),
            heat_loss_wk=float(config.get(CONF_HEAT_LOSS, DEFAULT_HEAT_LOSS)),
            thermal_capacity_kwh_k=float(
                config.get(CONF_THERMAL_CAPACITY, DEFAULT_THERMAL_CAPACITY_KWH_K)
            ),
            dead_time_hours=float(config.get(CONF_DEAD_TIME, DEFAULT_DEAD_TIME_HOURS)),
            kalata_process_noise=float(
                config.get(CONF_KALATA_PROCESS_NOISE, DEFAULT_KALATA_PROCESS_NOISE)
            ),
        )

    def sync_calibration(
        self,
        effective_heat_loss_wk: float | None = None,
        effective_dead_time_hours: float | None = None,
    ) -> None:
        """Synchronize Mode A/B calibrated heat loss and dead time into Gamma1DModel."""
        if effective_heat_loss_wk is not None:
            self._effective_heat_loss = max(0.5, float(effective_heat_loss_wk))
        if effective_dead_time_hours is not None:
            self._effective_dead_time = max(0.5, float(effective_dead_time_hours))

