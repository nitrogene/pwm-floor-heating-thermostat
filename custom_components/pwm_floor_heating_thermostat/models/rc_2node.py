"""2-node RC state-space thermal model (Slab + Room) with Luenberger observer."""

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


class Rc2NodeModel(ThermalModelBase):
    """Two-node RC thermal model (Slab + Room) with Luenberger observer and RK2 solver.

    Continuous-time state-space equations:
        dT_slab/dt = p_chauffe * u - a * (T_slab - T_room)
        dT_room/dt = b * (T_slab - T_room) - k_ext * (T_room - T_ext)

    Closed-loop Luenberger observer (with innovation e = T_obs - T_room_est):
        dT_slab/dt = p_chauffe * u - a * (T_slab - T_room_est) + l_slab * e
        dT_room/dt = b * (T_slab - T_room_est) - k_ext * (T_room_est - T_ext) + l_room * e
    """

    model_id: ClassVar[str] = "rc_2node"
    display_name: ClassVar[str] = "RC 2-Node State-Space (Slab + Room)"
    short_label: ClassVar[str] = "RC2"
    supports_slab_temp: ClassVar[bool] = True

    MIN_P_CHAUFFE: ClassVar[float] = 0.05
    MIN_A: ClassVar[float] = 0.005
    MIN_B: ClassVar[float] = 0.005
    MIN_K_EXT: ClassVar[float] = 0.001
    MIN_LOOKAHEAD_HOURS: ClassVar[float] = 0.25
    MIN_POWER_WATTS: ClassVar[float] = 100.0
    MIN_HEAT_LOSS_WK: ClassVar[float] = 1.0
    MAX_SLAB_INIT_RATIO: ClassVar[float] = 5.0
    MAX_SLAB_INIT_DELTA_C: ClassVar[float] = 15.0
    MAX_OUTAGE_RESET_SECONDS: ClassVar[float] = 6.0 * 3600.0
    PENALTY_MIN_C_SLAB_KWH_K: ClassVar[float] = 3.5
    PENALTY_MAX_C_SLAB_KWH_K: ClassVar[float] = 18.0

    def __init__(
        self,
        p_chauffe: float = 0.88685,
        a: float = 0.0642,
        b: float = 0.07704,
        k_ext: float = 0.02629,
        lookahead_hours: float = 2.25,
        power_watts: float = 6500.0,
        heat_loss_wk: float = 140.0,
        l_room: float = 0.80,
        l_slab: float = 0.25,
    ) -> None:
        """Initialize the 2-node RC model parameters and observer state."""
        self._p_chauffe = max(self.MIN_P_CHAUFFE, float(p_chauffe))
        self._a = max(self.MIN_A, float(a))
        self._b = max(self.MIN_B, float(b))
        self._k_ext = max(self.MIN_K_EXT, float(k_ext))
        self._lookahead_hours = max(self.MIN_LOOKAHEAD_HOURS, float(lookahead_hours))
        self._power_watts = max(self.MIN_POWER_WATTS, float(power_watts))
        self._heat_loss_wk = max(self.MIN_HEAT_LOSS_WK, float(heat_loss_wk))
        self._l_room = float(l_room)
        self._l_slab = float(l_slab)

        # Observer state
        self._t_slab: float | None = None
        self._t_room_est: float | None = None
        self._last_update: datetime | None = None
        self._last_window_ts: datetime | None = None
        self._derivative_smooth: float = 0.0
        self._free_gain_w: float = 0.0

        # Projection and error tracking
        self._projection_history: list[tuple[datetime, float]] = []
        self._model_error_history: list[tuple[datetime, float]] = []
        self._temp_projected: float | None = None
        self._temp_predicted_for_now: float | None = None
        self._model_error: float | None = None
        self._model_error_rms: float | None = None

    @classmethod
    def from_physical_params(
        cls,
        power_watts: float,
        heat_loss_wk: float,
        thermal_capacity_kwh_k: float,
        dead_time_hours: float,
    ) -> Rc2NodeModel:
        """Derive sensible default 2-node parameters from standard UI physical inputs."""
        c_eff = max(1.0, float(thermal_capacity_kwh_k))
        c_slab = 0.70 * c_eff
        c_room = max(0.5, 0.30 * c_eff)
        p_chauffe = (power_watts / 1000.0) / c_slab
        theta = max(0.5, float(dead_time_hours))
        r_dp = max(0.05, theta / c_slab)
        a = 1.0 / (r_dp * c_slab)
        b = 1.0 / (r_dp * c_room)
        k_ext = (heat_loss_wk / 1000.0) / c_room
        return cls(
            p_chauffe=p_chauffe,
            a=a,
            b=b,
            k_ext=k_ext,
            lookahead_hours=theta,
            power_watts=power_watts,
            heat_loss_wk=heat_loss_wk,
        )

    @property
    def lookahead_hours(self) -> float:
        """Default projection horizon (hours)."""
        return self._lookahead_hours

    @property
    def _c_room_kwh_k(self) -> float:
        """Effective room thermal capacity (kWh/K) derived from heat_loss_wk / k_ext."""
        return (self._heat_loss_wk / 1000.0) / self._k_ext if self._k_ext > 0 else 1.0

    @property
    def _c_slab_kwh_k(self) -> float:
        """Effective slab thermal capacity (kWh/K) derived from power_watts / p_chauffe."""
        return (self._power_watts / 1000.0) / self._p_chauffe if self._p_chauffe > 0 else 0.0

    def _rk2_step(
        self,
        t_slab: float,
        t_room: float,
        u: float,
        t_ext_0: float,
        t_ext_1: float,
        dt_h: float,
    ) -> tuple[float, float]:
        """Advance (t_slab, t_room) by dt_h using Heun's 2nd-order Runge-Kutta method."""
        k1_s = self._p_chauffe * u - self._a * (t_slab - t_room)
        k1_r = self._b * (t_slab - t_room) - self._k_ext * (t_room - t_ext_0)

        s_mid = t_slab + dt_h * k1_s
        r_mid = t_room + dt_h * k1_r

        k2_s = self._p_chauffe * u - self._a * (s_mid - r_mid)
        k2_r = self._b * (s_mid - r_mid) - self._k_ext * (r_mid - t_ext_1)

        return (
            t_slab + 0.5 * dt_h * (k1_s + k2_s),
            t_room + 0.5 * dt_h * (k1_r + k2_r),
        )

    def _estimate_initial_slab_temp(self, t_room: float, t_ext: float) -> float:
        """Estimate equilibrium slab temperature with bounded ratio to avoid unphysical spikes."""
        ratio = min(self._k_ext / self._b, self.MAX_SLAB_INIT_RATIO)
        delta = min(self.MAX_SLAB_INIT_DELTA_C, ratio * max(0.0, t_room - t_ext))
        return t_room + delta

    def update(self, obs: ModelObservation) -> ModelSnapshot:
        """Advance Luenberger observer with new observation and update error metrics."""
        now = obs.now_utc
        t_obs = obs.room_temp
        t_ext = obs.outdoor_temp if obs.outdoor_temp is not None else 5.0
        u = 1.0 if obs.heater_active else 0.0
        max_outage_sec = self.MAX_OUTAGE_RESET_SECONDS

        if t_obs is None:
            if (
                self._t_slab is None
                or self._t_room_est is None
                or self._last_update is None
                or obs.outdoor_temp is None
            ):
                return self._build_snapshot(obs)
            self._last_window_ts = now
            dt_sec = (now - self._last_update).total_seconds()
            if dt_sec >= 20.0:
                capped_sec = min(dt_sec, max_outage_sec)
                n_sub = max(1, math.ceil(capped_sec / 900.0))
                step_h = (capped_sec / n_sub) / 3600.0
                for _ in range(n_sub):
                    self._t_slab, self._t_room_est = self._rk2_step(
                        self._t_slab, self._t_room_est, u, t_ext, t_ext, step_h
                    )
                self._derivative_smooth = 0.0
                self._last_update = now
            traj = self.predict_trajectory(obs, self._lookahead_hours, u_profile=0.0, dt_minutes=5.0)
            if traj:
                self._temp_projected = round(traj[-1], 2)
                self._projection_history.append((now, self._temp_projected))
            return self._build_snapshot(obs)

        if self._t_slab is None or self._t_room_est is None or self._last_update is None:
            self._t_room_est = float(t_obs)
            self._t_slab = self._estimate_initial_slab_temp(float(t_obs), t_ext)
            self._last_update = now
            self._derivative_smooth = 0.0
        else:
            dt_sec = (now - self._last_update).total_seconds()
            if dt_sec > max_outage_sec:
                # Re-initialize cleanly after very long outage (> 6h)
                self._t_room_est = float(t_obs)
                self._t_slab = self._estimate_initial_slab_temp(float(t_obs), t_ext)
                self._derivative_smooth = 0.0
                self._last_update = now
            elif dt_sec >= 20.0:
                n_sub = max(1, math.ceil(dt_sec / 900.0))
                step_h = (dt_sec / n_sub) / 3600.0
                dr = self._derivative_smooth
                for _ in range(n_sub):
                    ts0 = self._t_slab
                    tr0 = self._t_room_est
                    innov = float(t_obs) - tr0
                    ds = self._p_chauffe * u - self._a * (ts0 - tr0) + self._l_slab * innov
                    dr = self._b * (ts0 - tr0) - self._k_ext * (tr0 - t_ext) + self._l_room * innov
                    self._t_slab = ts0 + step_h * ds
                    self._t_room_est = tr0 + step_h * dr
                dt_h_eff = min(dt_sec, 3600.0) / 3600.0
                alpha_v = min(1.0, dt_h_eff / 1.0)
                self._derivative_smooth = max(
                    -2.5,
                    min(2.5, self._derivative_smooth + alpha_v * (dr - self._derivative_smooth)),
                )
                c_room_wh_k = self._c_room_kwh_k * 1000.0
                slab_w_now = max(0.0, self._b * c_room_wh_k * (self._t_slab - float(t_obs)))
                loss_w_now = self._heat_loss_wk * max(0.0, float(t_obs) - t_ext)
                res_w_now = (c_room_wh_k * self._derivative_smooth) - (slab_w_now - loss_w_now)
                alpha_fg = min(0.05, dt_h_eff / 4.0)
                self._free_gain_w = max(
                    -300.0,
                    min(1500.0, self._free_gain_w + alpha_fg * (res_w_now - self._free_gain_w)),
                )
                self._last_update = now

        # Forward projection at lookahead_hours assuming compressor OFF (u = 0)
        traj = self.predict_trajectory(obs, self._lookahead_hours, u_profile=0.0, dt_minutes=5.0)
        if traj:
            self._temp_projected = round(traj[-1], 2)
            self._projection_history.append((now, self._temp_projected))

        # Prune projection history
        cutoff_proj = now - timedelta(hours=max(4.0, (self._lookahead_hours * 2.0) + 1.0))
        self._projection_history = [(t, v) for t, v in self._projection_history if t >= cutoff_proj]

        # Evaluate past prediction made lookahead_hours ago
        target_time = now - timedelta(hours=self._lookahead_hours)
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
            self._model_error = round(float(t_obs) - past_proj, 2)

            window_recently = (
                self._last_window_ts is not None
                and (now - self._last_window_ts).total_seconds() < self._lookahead_hours * 3600.0
            )
            if not obs.heater_active and not window_recently and self._derivative_smooth <= 0.05:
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
        """Build a standardized ModelSnapshot from current observer state."""
        t_room = obs.room_temp
        t_ext = obs.outdoor_temp
        slab_power_w: float | None = None
        heat_loss_w: float | None = None
        residual_w: float | None = None

        c_room_kwh_k = self._c_room_kwh_k
        c_slab_kwh_k = self._c_slab_kwh_k

        if t_room is not None and self._t_slab is not None:
            c_room_wh_k = c_room_kwh_k * 1000.0
            slab_power_w = round(max(0.0, self._b * c_room_wh_k * (self._t_slab - t_room)), 1)
            if t_ext is not None:
                heat_loss_w = round(self._heat_loss_wk * max(0.0, t_room - t_ext), 1)
                net_w = c_room_wh_k * self._derivative_smooth
                residual_w = round(net_w - (slab_power_w - heat_loss_w), 1)

        return ModelSnapshot(
            filtered_temp=round(self._t_room_est, 2) if self._t_room_est is not None else t_room,
            derivative_hourly=round(self._derivative_smooth, 3),
            projected_temp=self._temp_projected,
            predicted_for_now=self._temp_predicted_for_now,
            model_error=self._model_error,
            model_error_rms=self._model_error_rms,
            slab_temp_est=round(self._t_slab, 2) if self._t_slab is not None else None,
            slab_power_w=slab_power_w,
            heat_loss_power_w=heat_loss_w,
            residual_power_w=residual_w,
            effective_heat_loss_wk=round(self._heat_loss_wk, 1),
            effective_dead_time_hours=round(self._lookahead_hours, 2),
            effective_capacity_kwh_k=round(c_room_kwh_k + c_slab_kwh_k, 2),
            free_gain_w=round(self._free_gain_w, 1),
        )

    def predict_trajectory(
        self,
        obs: ModelObservation,
        horizon_hours: float,
        u_profile: list[float] | float = 0.0,
        dt_minutes: float = 5.0,
    ) -> list[float]:
        """Simulate future room temperatures without mutating observer state."""
        if (self._t_room_est is None and obs.room_temp is None) or horizon_hours <= 0.0:
            return []

        dt_h = max(1.0, float(dt_minutes)) / 60.0
        n_steps = max(1, int(round(horizon_hours / dt_h)))
        t_ext_series = resolve_outdoor_series(obs, n_steps + 1, dt_h)
        u_series = expand_u_profile(u_profile, n_steps)

        tr = float(self._t_room_est) if self._t_room_est is not None else float(obs.room_temp)
        ts = (
            float(self._t_slab)
            if self._t_slab is not None
            else self._estimate_initial_slab_temp(tr, t_ext_series[0])
        )

        c_room_wh_k = self._c_room_kwh_k * 1000.0
        q_int_base = (self._free_gain_w / c_room_wh_k) if c_room_wh_k > 0 else 0.0

        out: list[float] = []
        for step in range(n_steps):
            t_h = (step + 0.5) * dt_h
            q_int_step = q_int_base * math.exp(-t_h / 2.0)
            ts, tr = self._rk2_step(
                ts,
                tr,
                u_series[step],
                t_ext_series[step],
                t_ext_series[step + 1],
                dt_h,
            )
            tr += dt_h * q_int_step
            out.append(round(tr, 3))
        return out

    def predict_trajectories_batch(
        self,
        obs: ModelObservation,
        horizon_hours: float,
        u_profiles: list[list[float]],
        dt_minutes: float = 5.0,
    ) -> list[list[float]]:
        """Simulate multiple candidate profiles sharing precomputed outdoor and free-gain series."""
        if not u_profiles:
            return []
        if (self._t_room_est is None and obs.room_temp is None) or horizon_hours <= 0.0:
            return [[] for _ in u_profiles]

        dt_h = max(1.0, float(dt_minutes)) / 60.0
        n_steps = max(1, int(round(horizon_hours / dt_h)))
        t_ext_series = resolve_outdoor_series(obs, n_steps + 1, dt_h)

        tr0 = float(self._t_room_est) if self._t_room_est is not None else float(obs.room_temp)
        ts0 = (
            float(self._t_slab)
            if self._t_slab is not None
            else self._estimate_initial_slab_temp(tr0, t_ext_series[0])
        )

        c_room_wh_k = self._c_room_kwh_k * 1000.0
        q_int_base = (self._free_gain_w / c_room_wh_k) if c_room_wh_k > 0 else 0.0
        q_int_steps = [
            dt_h * q_int_base * math.exp(-((step + 0.5) * dt_h) / 2.0)
            for step in range(n_steps)
        ]

        p_chauffe = self._p_chauffe
        a = self._a
        b = self._b
        k_ext = self._k_ext
        half_dt = 0.5 * dt_h

        results: list[list[float]] = []
        for u_prof in u_profiles:
            u_series = u_prof if len(u_prof) == n_steps else expand_u_profile(u_prof, n_steps)
            ts = ts0
            tr = tr0
            out: list[float] = []
            for step in range(n_steps):
                u_val = u_series[step]
                t_ext_0 = t_ext_series[step]
                t_ext_1 = t_ext_series[step + 1]
                diff0 = ts - tr
                k1_s = p_chauffe * u_val - a * diff0
                k1_r = b * diff0 - k_ext * (tr - t_ext_0)

                s_mid = ts + dt_h * k1_s
                r_mid = tr + dt_h * k1_r
                diff_mid = s_mid - r_mid
                k2_s = p_chauffe * u_val - a * diff_mid
                k2_r = b * diff_mid - k_ext * (r_mid - t_ext_1)

                ts += half_dt * (k1_s + k2_s)
                tr += half_dt * (k1_r + k2_r) + q_int_steps[step]
                out.append(round(tr, 3))
            results.append(out)
        return results

    def dump_state(self) -> dict[str, Any]:
        """Serialize observer state to JSON-compatible dict."""
        return {
            "t_slab": self._t_slab,
            "t_room_est": self._t_room_est,
            "last_update": self._last_update.isoformat() if self._last_update else None,
            "last_window_ts": self._last_window_ts.isoformat() if self._last_window_ts else None,
            "derivative_smooth": self._derivative_smooth,
            "temp_projected": self._temp_projected,
            "temp_predicted_for_now": self._temp_predicted_for_now,
            "model_error": self._model_error,
            "model_error_rms": self._model_error_rms,
            "projection_history": [[t.isoformat(), v] for t, v in self._projection_history],
            "model_error_history": [[t.isoformat(), v] for t, v in self._model_error_history],
            "free_gain_w": self._free_gain_w,
        }

    @staticmethod
    def _safe_float(value: Any, default: float | None = None) -> float | None:
        if value is None:
            return default
        try:
            parsed = float(value)
            return parsed if math.isfinite(parsed) else default
        except (ValueError, TypeError):
            return default

    @staticmethod
    def _safe_iso(value: Any) -> datetime | None:
        if not isinstance(value, str):
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    def restore_state(self, data: dict[str, Any]) -> None:
        """Restore observer state from JSON dict defensively."""
        if not isinstance(data, dict):
            return
        self._t_slab = self._safe_float(data.get("t_slab"))
        self._t_room_est = self._safe_float(data.get("t_room_est"))
        self._derivative_smooth = self._safe_float(data.get("derivative_smooth"), 0.0) or 0.0
        self._temp_projected = self._safe_float(data.get("temp_projected"))
        self._temp_predicted_for_now = self._safe_float(data.get("temp_predicted_for_now"))
        self._model_error = self._safe_float(data.get("model_error"))
        self._model_error_rms = self._safe_float(data.get("model_error_rms"))
        fg = self._safe_float(data.get("free_gain_w"), 0.0) or 0.0
        self._free_gain_w = max(-300.0, min(1500.0, fg))

        last_upd = self._safe_iso(data.get("last_update"))
        if last_upd is not None:
            self._last_update = last_upd
        last_win = self._safe_iso(data.get("last_window_ts"))
        if last_win is not None:
            self._last_window_ts = last_win

        self._projection_history = []
        raw_proj = data.get("projection_history", [])
        if isinstance(raw_proj, list):
            for item in raw_proj:
                if isinstance(item, list) and len(item) == 2:
                    ts = self._safe_iso(item[0])
                    val = self._safe_float(item[1])
                    if ts is not None and val is not None:
                        self._projection_history.append((ts, val))

        self._model_error_history = []
        raw_err = data.get("model_error_history", [])
        if isinstance(raw_err, list):
            for item in raw_err:
                if isinstance(item, list) and len(item) == 2:
                    ts = self._safe_iso(item[0])
                    val = self._safe_float(item[1])
                    if ts is not None and val is not None:
                        self._model_error_history.append((ts, val))

    def get_diagnostics(self) -> dict[str, Any]:
        """Return anonymized RC 2-node model diagnostics."""
        return {
            "model_id": self.model_id,
            "p_chauffe": self._p_chauffe,
            "a": self._a,
            "b": self._b,
            "k_ext": self._k_ext,
            "lookahead_hours": self._lookahead_hours,
            "t_slab_est": self._t_slab,
            "model_error": self._model_error,
            "model_error_rms": self._model_error_rms,
        }

    @classmethod
    def tunable_params(cls) -> tuple[TunableParam, ...]:
        """Return auto-tunable parameter descriptors for RC 2-Node (floor heating bounds)."""
        return (
            TunableParam("rc2_p_chauffe", "p_chauffe", 0.15, 1.5, "°C/h", precision=5),
            TunableParam("rc2_a", "a", 0.01, 0.15, "h⁻¹", precision=5),
            TunableParam("rc2_b", "b", 0.02, 0.30, "h⁻¹", precision=5),
            TunableParam("rc2_k_ext", "k_ext", 0.005, 0.10, "h⁻¹", precision=5),
        )

    @classmethod
    def from_tunable_params(
        cls,
        params: dict[str, float],
        context: dict[str, Any],
    ) -> Rc2NodeModel:
        """Instantiate a clean Rc2NodeModel copy from candidate parameters."""
        return cls(
            p_chauffe=float(params.get("rc2_p_chauffe", context.get("rc2_p_chauffe", 0.88685))),
            a=float(params.get("rc2_a", context.get("rc2_a", 0.0642))),
            b=float(params.get("rc2_b", context.get("rc2_b", 0.07704))),
            k_ext=float(params.get("rc2_k_ext", context.get("rc2_k_ext", 0.02629))),
            lookahead_hours=float(context.get("dead_time_hours", 2.25)),
            power_watts=float(context.get("power_watts", 6500.0)),
            heat_loss_wk=float(context.get("heat_loss_wk", 140.0)),
        )

    @classmethod
    def tuning_penalty(
        cls,
        params: dict[str, float],
        context: dict[str, Any],
    ) -> float:
        """Penalize unphysical regimes (C_slab < C_room or unrealistic slab capacity)."""
        p_c = max(0.05, float(params.get("rc2_p_chauffe", 0.8)))
        a = max(0.001, float(params.get("rc2_a", 0.05)))
        b = max(0.001, float(params.get("rc2_b", 0.08)))
        power_kw = max(0.5, float(context.get("power_watts", 6500.0)) / 1000.0)

        penalty = 0.0
        if a > b:
            penalty += 0.5 * ((a - b) / b)

        c_slab_kwh_k = power_kw / p_c
        if c_slab_kwh_k < cls.PENALTY_MIN_C_SLAB_KWH_K:
            penalty += 0.15 * (cls.PENALTY_MIN_C_SLAB_KWH_K - c_slab_kwh_k)
        elif c_slab_kwh_k > cls.PENALTY_MAX_C_SLAB_KWH_K:
            penalty += 0.05 * (c_slab_kwh_k - cls.PENALTY_MAX_C_SLAB_KWH_K)

        return penalty

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Rc2NodeModel:
        """Instantiate Rc2NodeModel from Home Assistant entry configuration."""
        from ..const import (
            CONF_DEAD_TIME,
            CONF_HEAT_LOSS,
            CONF_POWER_WATTS,
            CONF_RC2_A,
            CONF_RC2_B,
            CONF_RC2_K_EXT,
            CONF_RC2_P_CHAUFFE,
            CONF_THERMAL_CAPACITY,
            DEFAULT_DEAD_TIME_HOURS,
            DEFAULT_HEAT_LOSS,
            DEFAULT_POWER_WATTS,
            DEFAULT_THERMAL_CAPACITY_KWH_K,
        )

        power_watts = float(config.get(CONF_POWER_WATTS, DEFAULT_POWER_WATTS))
        heat_loss_wk = float(config.get(CONF_HEAT_LOSS, DEFAULT_HEAT_LOSS))
        dead_time = float(config.get(CONF_DEAD_TIME, DEFAULT_DEAD_TIME_HOURS))
        has_explicit = all(
            config.get(k) is not None
            for k in (CONF_RC2_P_CHAUFFE, CONF_RC2_A, CONF_RC2_B, CONF_RC2_K_EXT)
        )
        if has_explicit:
            return cls(
                p_chauffe=float(config[CONF_RC2_P_CHAUFFE]),
                a=float(config[CONF_RC2_A]),
                b=float(config[CONF_RC2_B]),
                k_ext=float(config[CONF_RC2_K_EXT]),
                lookahead_hours=dead_time,
                power_watts=power_watts,
                heat_loss_wk=heat_loss_wk,
            )
        return cls.from_physical_params(
            power_watts=power_watts,
            heat_loss_wk=heat_loss_wk,
            thermal_capacity_kwh_k=float(
                config.get(CONF_THERMAL_CAPACITY, DEFAULT_THERMAL_CAPACITY_KWH_K)
            ),
            dead_time_hours=dead_time,
        )

