# Development Roadmap & Technical Specifications (TODO.md)

This document tracks all **pending tasks, bug fixes, algorithmic improvements, and technical milestones** for the **PWM Floor Heating Thermostat** (`pwm_floor_heating_thermostat`) integration.
All items are strictly ordered from **most critical to least critical**.

---

## Next — Brain & Model-Ownership Refactoring (`v0.10.0`)

- [ ] **[BRAIN - M-13] Trajectory-Based MPC Decision Engine (`strategy.py`, `climate.py`, `models/`):**
  - Replace scalar `+theta` (`projected_temp`) and static `net_energy_needed_kwh / power_kw` heuristics in `evaluate_heating_strategy()` with direct multi-step `predict_trajectory()` simulations from the active `ThermalModelBase`:
    - **Peak Hours (Rule B):** Simulate free trajectory up to `t_next_hc` using hourly weather forecasts to check if/when `T_room(t)` breaches `target - threshold`, and evaluate candidate cycle durations (e.g. 30–90 min) to pick the shortest top-up without overshoot.
    - **Off-Peak Precharge:** Target `target + off_peak_comfort_margin` at `t_hc_end` using forward trajectory simulation rather than a static kWh quota.
    - **Slab Comfort/Safety Guard:** Optionally leverage `slab_temp_est` (when `supports_slab_temp` is `True`) to cap slab overheating before ambient overshoot occurs.

- [ ] **[MODELS - M-14] Move Online Calibration (Mode A/B & Dead-Time) into `ThermalModelBase` (`climate.py`, `models/`):**
  - Remove Mode A/B heat-loss estimation and dead-time inflection detection from `climate.py` (and drop `sync_calibration()`).
  - Delegate online adaptation to each model's `update(obs)` so `Gamma1DModel` preserves Mode A/B while `Rc2NodeModel` ignores Mode B (preventing `H` updates from distorting `C_room = H / k_ext` without re-identifying `k_ext`) and relies on `tuner.py`.
  - Expose `effective_heat_loss_wk` and `effective_dead_time_hours` solely via `ModelSnapshot`.

- [ ] **[BRAIN - M-15] Pass Active Model `effective_capacity_kwh_k` to `StrategyContext` (`climate.py`):**
  - Replace `self._effective_thermal_capacity_kwh_k()` in `StrategyContext` with `snap.effective_capacity_kwh_k` (e.g. `12.65 kWh/K` for `rc_2node` vs static `11.0 kWh/K` config) and unify the `hourly_ext` / fallback energy-need branches.

- [ ] **[MODELS - M-16] Free-Gain / Solar & Internal Heat Observer (`q_int` from `residual_power_w`) (`models/rc_2node.py`, `strategy.py`):**
  - Model slow unmodeled gains (solar irradiance, PC/occupancy heat) via a 3rd disturbance state or a rolling 7-day hourly profile of `residual_power_w` so overnight precharge avoids morning overheating on sunny or office days.

---

## Legacy `Gamma1DModel` — Mode A Guard & Delayed Slab Release

- [ ] **[CORE - M-12] Residual-Based Solar / Free-Gain Guard for Mode A (`models/gamma_1d.py`, `tests/`):**
  - Reject (or down-weight) 24h Mode A heat-loss calibration windows when accumulated positive `residual_power_w` indicates significant unmodeled free gains (solar irradiance, oven, occupancy), preventing systematic underestimation of $H$ under `gamma_1d`.

---

## Completed Archive

- [x] **[v0.9.1]** Unified `_c_slab_kwh_k` and `_c_room_kwh_k` in `Rc2NodeModel` across `_build_snapshot()` and `estimate_energy_need_kwh()`, plus `outdoor_forecast_hourly` fallback and `_slab_power_w = None` startup fix.
- [x] **[v0.9.0]** Strict separation of responsibilities across `ThermalModelBase`, `climate.py`, and `sensor.py` (polymorphic `self._active_model` + `slab_temp_est` exposure).
- [x] **[v0.7.0 – v0.8.5]** Pluggable `Rc2NodeModel` (2-node Slab + Room Luenberger observer), parallel `shadow_models` sensors, and `OptionsFlow` Auto-Tuner (`models/tuner.py`) with physical regularization (`tuning_penalty`).
- [x] **[v0.4.3 – v0.6.x | M-07 .. M-11]** Peak-hour cycle latch, non-circular 24h Mode A energy balance, pure heat-balance projection + `P_slab`/`P_ext`/`P_residual` sensors, and `room_tau_hours` (`1–120 h`).
