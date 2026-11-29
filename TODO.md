# Development Roadmap & Technical Specifications (TODO.md)

This document tracks all **pending tasks, bug fixes, algorithmic improvements, and technical milestones** for the **PWM Floor Heating Thermostat** (`pwm_floor_heating_thermostat`) integration.
All items are strictly ordered from **most critical to least critical**.

---

## v0.4.4 — Solar-Corrected Mode A, Window Contamination Guard, Smooth Transit Fade & Auto Diffusion Pause

- [x] **[CORE - M-09] Review & Field Fixes for v0.4.3 Regulation (`climate.py`, `const.py`, `tests/`) :**
  - Add accumulated solar credit to the 24h energy balance (fixes `H` underestimation on sunny days).
  - Reject Mode A sampling windows contaminated by a ventilation event (with `_last_window_open_ts` persisted in `Store`).
  - Lower Mode A sample EMA weight to `0.05` (`HEAT_LOSS_SAMPLE_EMA_WEIGHT`).
  - Fade the `E_transit` projection boost linearly over `dT/dt ∈ [0.05, 0.15] °C/h` (no discontinuity).
  - Use `2 * effective_dead_time` for the relaxed-slab rest guard and move `500.0` to `MAX_HEAT_LOSS_WK`.
  - Add automatic post-`peak_cycle_cap` slab diffusion pause (`0.5 * effective_dead_time`, clamped `[min_off, 60 min]`, bypassed on comfort/freeze emergency or off-peak).

## v0.4.3 — Non-Circular Heat-Loss Calibration, Unified `C_eff`, `E_transit` Projection & Dead-Time Rest Guard

- [x] **[CORE - M-08] Non-Circular 24h Rolling Energy-Balance Calibration for `H` (`climate.py`, `Store`, `tests/`) :**
  - Replace circular passive-cooling Mode A with rolling 24h energy balance using persisted `_cumulative_injected_kwh` and `_energy_balance_history`.
  - Unify `C_eff` across all calculations via `_effective_thermal_capacity_kwh_k()`.
  - Enrich `temp_projected_ahead` with bounded net `slab_energy_in_transit_kwh / C_eff` (`<= +0.5°C`) when `dT/dt <= 0.05°C/h`.
  - Require relaxed slab rest (`>= 2 * dead_time`) and zero solar credit before accepting `dead_time_measured_hours` inflection samples.
  - Remove dead `_async_quota_sensor_changed` callback.

## Next — Peak-Hour Cycle Latch & Unified °C Entry Gate (Eliminate `energy_balance_satisfied` vs `anticipated_drop` Micro-Cycling)

- [x] **[CORE - M-07] Peak-Hour Cycle Latch & Equivalent-°C Entry Gate (`climate.py`, `tests/`) :**
  - Latch active Peak-hour `anticipated_drop` cycles via `_cycle_start_decision_key` (persisted in `Store`) so rising `E_transit` during the run never aborts the cycle at `t + 1 min` (forcing 30-min micro-cycles instead of completing up to `peak_max_run_duration`).
  - Keep HC-to-HP handoff clean: cycles started by `off_peak_precharge` are not latched into Peak hours when off-peak ends and balance is already met.
  - Gate Peak-hour entry in °C (`delta_t_equiv = net_energy_needed_kwh / c_eff >= rule_b_threshold`, unless `comfort_override`) so negligible residual kWh noise never triggers spurious compressor startups.
  - Added regression tests in `tests/test_v040_predictive_engine.py`.
