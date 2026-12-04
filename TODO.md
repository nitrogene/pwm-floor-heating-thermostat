# Development Roadmap & Technical Specifications (TODO.md)

This document tracks all **pending tasks, bug fixes, algorithmic improvements, and technical milestones** for the **PWM Floor Heating Thermostat** (`pwm_floor_heating_thermostat`) integration.
All items are strictly ordered from **most critical to least critical**.

---

## Next — Residual-Based Mode A Guard, Delayed Slab Release & v0.5.x Monitoring

- [ ] **[CORE - M-12] Residual-Based Solar / Free-Gain Guard for Mode A & Slab Release Curve (`climate.py`, `tests/`):**
  - **Mode A Free-Gain Contamination Guard:** Reject (or down-weight) 24h Mode A heat-loss calibration windows when accumulated positive `residual_power_w` indicates significant unmodeled free gains (solar irradiance, oven, fireplace, occupancy) — e.g. positive residual energy $> 10\text{–}15\,\%$ of `e_injected_kwh` or mean positive residual $> 100\text{–}150\text{ W}$ — preventing systematic underestimation of $H$ now that `solar_sensor` has been removed. (Prerequisite: `room_tau_hours` / $C_{\text{eff}}$ must be properly calibrated first so `residual_power_w` is unbiased.)
  - **Delayed Slab Power Release (`P_slab`):** Investigate shifting or shaping the `pulse_kwh` release curve in `_compute_slab_power_w()` to account for slab transport dead time $\theta_{\text{eff}}$, avoiding artificially negative `residual_power_w` at the start of heating cycles.
  - **Field Monitoring (`model_error_rms`):** Verify over several days of v0.5.x operation that the pure heat-balance `temp_projected_ahead` keeps `rule_b_threshold = 2 * RMS` well calibrated.

---

## Completed — Rename `slab_tau_hours` & Widen Global Thermal Time Constant Range

- [x] **[CONFIG - M-11] Clarify & Rename `slab_tau_hours` to Global Zone Thermal Time Constant (`const.py`, `config_flow.py`, `climate.py`, `translations/`):**
  - Renamed the UI label/key to `room_tau_hours` (*Global Zone Thermal Time Constant (slab + building)*) while keeping `slab_tau_hours` as a backward-compatible config alias so existing entries migrate seamlessly.
  - Widened the allowed range in `config_flow.py` to `1.0–120.0 h` (instead of `60.0 h`) to accurately model heavy-inertia / well-insulated buildings when computing $C_{\text{eff}} = \frac{H_{\text{eff}} \cdot \tau}{1000}$.

---

## Next — Heat-Balance Projected Temperature, Config Cleanup & Energy Balance Telemetry

- [x] **[CORE - M-10] Pure Heat-Balance Projection & Telemetry Cleanup (`climate.py`, `const.py`, `config_flow.py`, `sensor.py`, `tests/`) :**
  1. **Remove unused configuration options:** Drop `solar_sensor` (`solar_credit_kwh`), `wind_sensor` (`wind_factor` / `wind_speed`), and `floor_temp_sensor` (`max_floor_temp` / `min_floor_temp` water temperature protection) from `config_flow.py`, `climate.py`, `const.py`, `diagnostics.py`, and translations (silently ignore legacy keys on existing config entries).
  2. **Compute `temp_projected_ahead` via pure heat balance $H(t) = \text{Slab}(t) - \text{Ext}(t)$:** Replace the `theta_eff * dT/dt + transit_boost` (and `0.05–0.15 °C/h` fade) logic in `_update_trajectory_projection()` with $T_{\text{proj}} = T_{\text{filtered}} + \frac{E_{\text{slab}} - E_{\text{ext}}}{C_{\text{eff}}}$, eliminating artificial plateaus and double-counting.
  3. **Expose all heat-balance quantities as diagnostic sensors in Home Assistant:** Add dedicated power sensors (in W) for `P_slab` (heat currently released by the slab), `P_ext` (envelope heat loss), and `P_residual` (unexplained residual gain/loss between observed/real and modeled/projected behavior) so the full thermal balance can be graphed directly in Lovelace.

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
