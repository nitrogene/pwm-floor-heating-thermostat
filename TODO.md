# Development Roadmap & Technical Specifications (TODO.md)

This document tracks all **pending tasks, bug fixes, algorithmic improvements, and technical milestones** for the **PWM Floor Heating Thermostat** (`pwm_floor_heating_thermostat`) integration.
All items are strictly ordered from **most critical to least critical**.

---

## Pending Tasks (Prioritized)

### Reliability & Testing
- [ ] **Real Home Assistant integration tests (`pytest-homeassistant-custom-component`):** Add a dedicated `tests_integration/` suite (using a real `hass` instance without `MagicMock`) and a separate CI job in `.github/workflows/validate.yaml` covering physical relay events, `OFF` concurrency, `reload` vs `unload`, `Store` restart persistence, and `Europe/Paris` DST transitions.
- [ ] **Dry-run dead-time calibration via `observed_heater`:** Track observed heating start/stop timestamps on `observed_heater` `off → on` / `on → off` transitions in `_async_observed_heater_changed` so dead-time (`theta`) identification in `dry_run` mode uses the real heater cycle rather than the simulated `_cycle_start_time`.
- [ ] **`Rc2NodeModel` edge-case tests & constants cleanup:** Add unit tests for persistent `outdoor_temp=None`, extreme `room_temp` spikes (`-50 °C` / `+100 °C`), and `<= 0` parameter clamping; extract minimum bounds and `tuning_penalty` thresholds into class constants and document the state-space + Luenberger equations in the class docstring.

### Maintainability & Refactoring (P2)
- [ ] **Remove legacy demand-curve remnants:** Remove or repurpose `_hourly_curve_kw` (computed and discarded in `_async_control_heating_locked`) and `_last_hourly_outdoor_temps` (written but never read).
- [ ] **Single-source state restoration:** Consolidate state restore onto `Store` as the single source of truth, with a one-time fallback migration from `RestoreEntity` attributes.
- [ ] **Split `climate.py` & centralize FSM transitions:** Extract persistence, calibration, and actuator control helpers out of `climate.py`, and centralize all FSM state transitions inside `compressor_fsm.py`.
- [ ] **Explicit rule priorities & named thresholds in `strategy.py`:** Replace hard-coded magic thresholds (`0.2`, `0.8`, `0.75`, `1800`, etc.) with named constants and document rule precedence explicitly.

### Long-Term Roadmap (Adaptive & Multi-Zone Control)
- [ ] **Out-of-sample Auto-Tune validation:** Add chronological train/validation splits to `models/tuner.py` and report out-of-sample RMSE and model confidence.
- [ ] **Bounded adaptive residual learning:** Explore a lightweight bounded residual model (e.g. scikit-learn / LightGBM) on top of the physical RC model, automatically disabled when sensor inputs degrade.
- [ ] **Global multi-zone coordination & finite-horizon MPC:** Coordinate demand estimation, start staggering, and shared equipment constraints across zones, rolled out via *offline replay → shadow mode → supervised activation*.

---

## Completed Archive

- [x] **[Hardware Safety & Hardening PR]** P0 hardware protections (`WAITING_MIN_OFF` + cycle preservation + 3-strike `actuator_fault` latch on early external cutoffs; `asyncio.Lock` control loop serialization; safe relay turn-off on permanent unload while preserving reloads/reboots; persistent `thermal_runaway` fault latch cleared via `OFF → HEAT`), P1 fixes (`dry_run` energy calibration & stagger isolation, `dt_util.as_local` + DST-safe schedule/HC resolution, post-midnight run-hour clamping), dead-code removal, `pyproject.toml` version alignment, `Rc2NodeModel` hardening (bounded `t_slab` init, multi-step large-`dt` integration, defensive `restore_state`), and `README.md` safety/watchdog + roadmap updates.
- [x] **[v0.10.0 | M-13 .. M-16]** Trajectory-based MPC in `strategy.py` (`predict_trajectory_fn`), `supports_online_calibration` ownership on `ThermalModelBase`, active model `effective_capacity_kwh_k` in `StrategyContext`, and `Rc2NodeModel` slow free-gain observer (`_free_gain_w`).
- [x] **[v0.9.1]** Unified `_c_slab_kwh_k` and `_c_room_kwh_k` in `Rc2NodeModel` across `_build_snapshot()` and `estimate_energy_need_kwh()`, plus `outdoor_forecast_hourly` fallback and `_slab_power_w = None` startup fix.
- [x] **[v0.9.0]** Strict separation of responsibilities across `ThermalModelBase`, `climate.py`, and `sensor.py` (polymorphic `self._active_model` + `slab_temp_est` exposure).
- [x] **[v0.7.0 – v0.8.5]** Pluggable `Rc2NodeModel` (2-node Slab + Room Luenberger observer), parallel `shadow_models` sensors, and `OptionsFlow` Auto-Tuner (`models/tuner.py`) with physical regularization (`tuning_penalty`).
- [x] **[v0.4.3 – v0.6.x | M-07 .. M-11]** Peak-hour cycle latch, non-circular 24h Mode A energy balance, pure heat-balance projection + `P_slab`/`P_ext`/`P_residual` sensors, and `room_tau_hours` (`1–120 h`).
