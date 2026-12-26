# Development Roadmap & Technical Specifications (TODO.md)

This document tracks all **pending tasks, bug fixes, algorithmic improvements, and technical milestones** for the **PWM Floor Heating Thermostat** (`pwm_floor_heating_thermostat`) integration.
All items are strictly ordered from **most critical to least critical**.

---

## Pending Tasks (Long-Term Roadmap)

- [ ] **Per-zone finite-horizon MPC (`strategy.py` / opt-in):** Receding-horizon optimizer per zone (12–18 h horizon, 15–30 min steps, 0/1/2 compressor blocks in pure Python) minimizing a transparent cost combining cold/warm comfort deviation, dynamic tariff (`HP`/`HC`), and start/stop wear under hard FSM & safety constraints — validated via *offline replay → shadow comparison → opt-in activation*.
- [ ] **Bounded adaptive residual learning:** Explore a lightweight bounded residual model (e.g. pure-Python hourly/weather residual profile or scikit-learn / LightGBM) on top of the physical RC model, automatically disabled when sensor inputs degrade.
- [ ] **Global multi-zone coordination (optional / shared-equipment setups):** Coordinate demand estimation, start staggering, and shared equipment constraints (single shared heat pump with manifold valves, or strict electrical load shedding) across zones when installations require inter-zone coupling.
- [ ] **Documentation screenshots update (`README.md` / `images/`):** Update documentation and replace outdated UI screenshots to reflect the latest 5-category `OptionsFlow` menu (thermal models selection/auto-tune, control strategies & MPC parameters, presets & regulation, safeties, wiring) and new diagnostic sensors.

---

## Completed Archive

- [x] **[Out-of-Sample Auto-Tune Validation]** Chronological train/validation split in `models/tuner.py` (`evaluate_model_train_val_rms`, `validation_rms_before/after`, out-of-sample `improved` guard, and `confidence` classification), surfaced in `OptionsFlow` preview (`config_flow.py` + EN/FR translations).
- [x] **[Reliability, Integration Tests & P2 Refactoring PR #6]** Real Home Assistant integration test suite (`tests_integration/` with `pytest-homeassistant-custom-component` + dedicated CI job in `.github/workflows/validate.yaml`), dry-run `observed_heater` dead-time edge tracking, `Rc2NodeModel` class constants/equations docstring/edge-case tests, legacy demand-curve cleanup, single-source `Store` persistence (`persistence.py` with one-time `RestoreEntity` migration), extracted `calibration.py`, centralized FSM transitions in `compressor_fsm.py`, and named rule thresholds + explicit precedence in `strategy.py`.
- [x] **[Hardware Safety & Hardening PR #5]** P0 hardware protections (`WAITING_MIN_OFF` + cycle preservation + 3-strike `actuator_fault` latch on early external cutoffs; `asyncio.Lock` control loop serialization; safe relay turn-off on permanent unload while preserving reloads/reboots; persistent `thermal_runaway` fault latch cleared via `OFF → HEAT`), P1 fixes (`dry_run` energy calibration & stagger isolation, `dt_util.as_local` + DST-safe schedule/HC resolution, post-midnight run-hour clamping), dead-code removal, `pyproject.toml` version alignment, `Rc2NodeModel` hardening (bounded `t_slab` init, multi-step large-`dt` integration, defensive `restore_state`), and `README.md` safety/watchdog + roadmap updates.
- [x] **[v0.10.0 | M-13 .. M-16]** Trajectory-based MPC in `strategy.py` (`predict_trajectory_fn`), `supports_online_calibration` ownership on `ThermalModelBase`, active model `effective_capacity_kwh_k` in `StrategyContext`, and `Rc2NodeModel` slow free-gain observer (`_free_gain_w`).
- [x] **[v0.9.1]** Unified `_c_slab_kwh_k` and `_c_room_kwh_k` in `Rc2NodeModel` across `_build_snapshot()` and `estimate_energy_need_kwh()`, plus `outdoor_forecast_hourly` fallback and `_slab_power_w = None` startup fix.
- [x] **[v0.9.0]** Strict separation of responsibilities across `ThermalModelBase`, `climate.py`, and `sensor.py` (polymorphic `self._active_model` + `slab_temp_est` exposure).
- [x] **[v0.7.0 – v0.8.5]** Pluggable `Rc2NodeModel` (2-node Slab + Room Luenberger observer), parallel `shadow_models` sensors, and `OptionsFlow` Auto-Tuner (`models/tuner.py`) with physical regularization (`tuning_penalty`).
- [x] **[v0.4.3 – v0.6.x | M-07 .. M-11]** Peak-hour cycle latch, non-circular 24h Mode A energy balance, pure heat-balance projection + `P_slab`/`P_ext`/`P_residual` sensors, and `room_tau_hours` (`1–120 h`).
