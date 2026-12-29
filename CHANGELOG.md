# Changelog

All notable changes to the **PWM Floor Heating Thermostat** integration will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [0.15.0] - 2026-12-29

### Added
- **Configurable MPC Energy vs Comfort Weight (`const.py`, `mpc.py`, `strategy.py`, `climate.py`, `config_flow.py`, `translations/`)**:
  - Exposed `mpc_energy_weight` in both `OptionsFlow` (*MPC parameters*) and YAML (`PLATFORM_SCHEMA`), and recalibrated its default from `0.75` to `3.0` (relative to `MPC_W_COLD = 18.0`) so `mpc_peak_tariff_ratio` meaningfully arbitrates peak top-ups vs deferring heating to off-peak slots.
- **Replay-Based MPC Pareto Auto-Tuner (`mpc_tuner.py`, `config_flow.py`, `translations/`)**:
  - Added pure-Python closed-loop replay optimizer (`tune_mpc_profiles`) evaluating candidate MPC weights on Home Assistant history with the active thermal model and Danfoss FSM locks to select **Comfort**, **Balanced**, and **Eco / Off-Peak** Pareto profiles (`off_peak_share_pct`, `deficit_deg_hours`, `cycles_per_day`, normalized `rel_cost`).
  - Added `strategy_action` submenu in `OptionsFlow` (mirroring `model_action`) with `strategy_params_tuned` side-by-side preview requiring explicit submission before saving.
- **Tests (`tests/test_mpc.py`)**:
  - Added unit tests for `mpc_energy_weight` peak deferral leverage, `tune_mpc_profiles` Pareto selection and short-history guard, and `OptionsFlow` Auto-Tune preview without mutating options.

---

## [0.14.2] - 2026-12-27

### Performance
- **Batch Trajectory Simulation (`models/base.py`, `models/rc_2node.py`, `models/gamma_1d.py`, `strategy.py`, `climate.py`, `mpc.py`)**:
  - Added `predict_trajectories_batch()` on `ThermalModelBase` with optimized overrides in `Rc2NodeModel` (precomputed outdoor forecast series, free-gain steps, and inlined RK2) and `Gamma1DModel` (precomputed outdoor series, baseline past-pulse energy, and gamma kernel weights), wired via `StrategyContext.predict_trajectories_batch_fn`.
  - Delivers **2.4×–3.5× faster** MPC evaluation (`2.6 ms` at 12h / `7.6 ms` at 24h for RC2; `4.3 ms` / `12.8 ms` for Gamma 1D) with identical decisions.

### Improved
- **Peak Run Cap & Elapsed Time Parity in MPC (`mpc.py`)**:
  - Candidate generation now enforces `peak_max_run_duration` (Rule G) on peak-hour segments (unless in comfort emergency) and deducts already-elapsed run time (`elapsed_run_steps`) when continuing an active cycle, while keeping full `max_continuous_run_minutes` available during off-peak windows.
- **End-of-Horizon Free-Coast Diffusion Tail (`mpc.py`)**:
  - Extended MPC rollouts by a zero-control tail (`tail_steps = max(2, ceil(effective_dead_time / 0.5h))`, weighted by `MPC_TAIL_WEIGHT = 0.5`) so heat stored in the slab near the end of short horizons is properly valued as it diffuses into the room.
- **Expanded 2-Block Candidate Coverage (`mpc.py`)**:
  - Added 2-block candidate profiles for long horizons starting in off-peak (trailing HC precharge + later HP top-up or next HC window) and when already running in peak hours (stop at `lock_steps` + future HP top-up).

### Tests
- Added unit tests in `tests/test_mpc.py` verifying batch-vs-sequential equivalence for both `Rc2NodeModel` and `Gamma1DModel`, `peak_max_run_duration` and `elapsed_run_steps` enforcement, 2-block candidate coverage, and free-coast tail rollout.

---

## [0.14.1] - 2026-12-26

### Changed
- **OptionsFlow Control Strategy UI (`config_flow.py`, `strings.json`, `translations/`)**:
  - Split control strategy selection (`strategy_select`) and MPC tuning parameters (`strategy_params`) out of *Strategy & Presets* into a dedicated 2-step flow mirroring *Thermal Models Selection* (active dropdown + passive shadow checklist).
  - Updated the options menu to 5 categories, keeping *Presets & Regulation* (`strategy`) focused on off-peak scheduling, target presets, comfort margins, and airing detection.
  - Gated the MPC parameter section (`mpc_horizon_hours`, `mpc_peak_tariff_ratio`, `mpc_cycle_penalty`) so it is only shown when MPC is selected as active or shadow; otherwise saving completes directly from `strategy_select`.
  - Kept full backward compatibility by mapping the UI `shadow_strategies` checklist to the existing `shadow_strategy_enabled` boolean option.

### Tests
- Updated `tests/test_config_flow.py` and `tests/test_mpc.py` to cover the 5-category menu and the `strategy_select` → `strategy_params` flow.

---

## [0.14.0] - 2026-12-26

### Added
- **Per-Zone Finite-Horizon MPC (`mpc.py`, `strategy.py`, `const.py`)**:
  - Added selectable control strategy (`control_strategy: "heuristic" | "mpc"`) via a lightweight `STRATEGY_REGISTRY` running inside the shared non-bypassable safety envelope (stale sensor, open window, post-airing recovery, hard overshoot ceiling, thermal runaway, FSM min-ON/min-OFF locks).
  - Pure-Python receding-horizon optimizer over a configurable horizon (`mpc_horizon_hours`, default `12.0 h`, 30-minute steps) balancing thermal comfort, Peak/Off-Peak tariff ratio (`mpc_peak_tariff_ratio`, default `1.5`), and compressor startup penalty (`mpc_cycle_penalty`, default `0.25`) using the active thermal model's `predict_trajectory()` and upcoming schedule targets.
- **Shadow Strategy Mode (`climate.py`, `sensor.py`, `config_flow.py`, `diagnostics.py`, `translations/`)**:
  - Added `shadow_strategy_enabled` toggle in both **OptionsFlow UI** (*Strategy & Presets*) and **YAML** (`PLATFORM_SCHEMA`), evaluating the alternative strategy passively in parallel with zero relay impact.
  - Added conditional diagnostic sensor `sensor.<zone>_shadow_strategy_decision` exposing `shadow_strategy`, `shadow_should_heat`, `shadow_decision_reason`, and `agrees_with_active`.
- **Tests (`tests/test_mpc.py`, `tests_integration/test_ha_integration.py`)**:
  - Added unit tests for off-peak horizon flags, MPC precharge/deferral/schedule anticipation, safety envelope precedence, conditional shadow sensor, and `OptionsFlow`, plus a real Home Assistant integration test for passive MPC evaluation.

---

## [0.13.0] - 2026-12-26

### Added
- **Out-of-Sample Auto-Tune Validation & Confidence (`models/tuner.py`, `config_flow.py`, `translations/`)**:
  - Added chronological 75 % / 25 % train/validation splitting (`evaluate_model_train_val_rms`, `validation_rms_before`, `validation_rms_after`) with continuous slab warmup across the split boundary.
  - Enforced an out-of-sample `improved` guard requiring improvement on both train and unseen validation periods to prevent overfitting.
  - Added model generalization confidence classification (`high`, `medium`, `low`) surfaced in the `OptionsFlow` Auto-Tune preview.
- **Persistent Safety Fault Latch (`climate.py`, `const.py`, `diagnostics.py`, `translations/`)**:
  - Latched `thermal_runaway` and `actuator_fault` (after 3 consecutive early external relay cutoffs) in Home Assistant `Store`, exposed via `fault_latched`, blocking restarts until manually acknowledged via **`OFF` → `HEAT`**.
- **Real Home Assistant Integration Tests (`tests_integration/`, `.github/workflows/validate.yaml`)**:
  - Added a dedicated `pytest-homeassistant-custom-component` suite (no `MagicMock` HA) and CI job covering physical relay events, concurrent `OFF`, `reload` vs `unload`, `Store` persistence, and `Europe/Paris` DST.

### Fixed
- **Anti-Short-Cycle Guard on Early External Cutoff (`compressor_fsm.py`, `climate.py`)**: `reconcile_external_heater_off` now always enforces `FSM_WAITING_MIN_OFF` and preserves `cycles_today` even when a relay drops off before 300 s.
- **Control Loop Concurrency (`climate.py`)**: Serialized `_async_control_heating`, `async_set_hvac_mode`, and unexpected-ON reconciliation with `asyncio.Lock` and pre-start mode re-checks to prevent `turn_on` after an `OFF` request during slow weather/schedule awaits.
- **Relay Cutoff on Permanent Unload (`__init__.py`, `climate.py`)**: Turning off an active physical relay when the integration is disabled or removed, while preserving running cycles across options reloads and Home Assistant shutdowns.
- **Home Assistant Timezone & DST (`environment.py`, `climate.py`, `strategy.py`)**: Replaced OS `.astimezone()` calls with `dt_util.as_local` / `dt_util.as_utc` and DST-safe wall-clock datetimes for schedules and off-peak windows.
- **Dry-Run Calibration & Stagger Isolation (`climate.py`)**: Tracked `observed_heater` state and `off → on` edges for Mode A energy pulses and dead-time identification in `dry_run`; prevented simulated zones from writing shared inter-zone stagger timestamps.
- **Midnight Cycle Accounting (`climate.py`)**: Clamped `_total_heating_hours_today` and stop run-hour increments to local midnight (`_today_start_utc`).
- **`Rc2NodeModel` Hardening (`models/rc_2node.py`)**: Bounded initial `t_slab` equilibrium ratio, added sub-stepped integration for medium outages (up to 6 h) with clean reset beyond 6 h, and made `restore_state` defensive against corrupted storage payloads.

### Changed
- **Modular Core Refactoring (`persistence.py`, `calibration.py`, `compressor_fsm.py`, `strategy.py`, `climate.py`)**:
  - Consolidated state restoration onto `Store` as the single source of truth (with one-time fallback migration from `RestoreEntity`), extracted `persistence.py` and `calibration.py`, centralized start/stop/timer FSM transitions in `compressor_fsm.py`, removed dead `_update_trajectory_projection` and legacy demand-curve remnants, and named all strategy thresholds with explicit rule precedence.
- **Documentation (`README.md`, `TODO.md`)**: Added *Safety Notes & Hardware Watchdog*, *Development & Testing*, and *Roadmap* sections to `README.md`, and updated `TODO.md`.

---

## [0.12.2] - 2026-12-24

### Fixed
- **Schedule End-of-Day Boundary (`environment.py`)**: Normalized `23:59[:59]` block ends (`1439` min) to `1440` min in `parse_schedule_blocks`, eliminating the phantom 1-minute drop to `eco_temp` at `23:59` on schedules that stay active across midnight.
- **Overshoot Cutoff Alignment & Hysteresis (`strategy.py`)**:
  - Aligned Rule C (`overshoot_cutoff`) with `max(target_temp, target_ahead)` so preheating cycles anticipating a higher scheduled setpoint are not prematurely cut against the lower current Eco setpoint.
  - Added a `0.3°C` re-arm hysteresis band on Rule C (`-0.6°C` cutoff, held off while `cutoff_error < -0.3°C`, bypassed on emergency deficit).
- **Off-Peak End-of-Charge Rebound Guard (`strategy.py`)**: Prevented short off-peak restarts (`needed_h < 0.75h`) right after `energy_balance_satisfied` while room temperature remains above `target - rule_b_min_threshold`.

---

## [0.12.1] - 2026-12-20

### Fixed
- **Schedule Parsing & Service Target (`environment.py`, `climate.py`)**: Passed `target={"entity_id": schedule_entity}` to `schedule.get_schedule`, added support for `datetime.time` objects in addition to `HH:MM[:SS]` strings, and treated `to: 00:00:00` as end-of-day (`1440` min) so weekly schedules load reliably and populate `next_schedule_change` / `next_schedule_temp`.

---

## [0.12.0] - 2026-12-20

### Added
- **Optional Weekly Schedule & Predictive `auto` Preset (`config_flow.py`, `environment.py`, `climate.py`, `strategy.py`, `translations/`)**:
  - Added optional `schedule_entity` (Home Assistant `schedule` domain) in *OptionsFlow → Strategy & Consignes* and YAML schema.
  - Parses `schedule.get_schedule` blocks (`on` = `comfort_temp`, `off` = `eco_temp`, plus optional YAML `data.preset` / `data.temperature`) with a 15-minute cache and exposes `schedule_entity`, `next_schedule_change`, and `next_schedule_temp` attributes.
  - Dynamically exposes preset `auto` only when `schedule_entity` is configured (`["auto", "comfort", "eco", "away"]`); falls back to `comfort` if removed.
  - Selecting `comfort`, `eco`, `away`, or adjusting the dial manually overrides the schedule without overwriting `comfort_temp`; selecting `auto` resumes immediately.
  - Added `target_temp_fn(offset_h)` to `StrategyContext` so both Off-Peak and Peak trajectory decisions anticipate upcoming Eco ↔ Comfort transitions.
- **Unit Tests (`tests/test_schedule.py`)**: Added coverage for schedule parsing, next-transition lookup, dynamic `auto` preset behavior, overrides, and predictive transitions.

### Fixed
- **Preserve `derivative_smooth` on State Restore (`models/rc_2node.py`)**: Avoided running open-loop reset during startup state restoration (`room_temp=None, outdoor_temp=None`), preventing transient `residual_power_w` jumps on reload.

---

## [0.11.0] - 2026-12-20

### Added
- **Dedicated `post_airing_recovery` Decision State (`const.py`, `strategy.py`, `translations/`)**: Emitted with remaining recovery duration and frozen `pre_airing_temp` reference instead of falling back to `idle` (`en`: *Post-airing recovery*, `fr`: *Récupération post-aération*).

### Changed
- **100% Trajectory-Driven Control (`strategy.py`)**: Removed `net_energy_needed_kwh`, `e_transit_kwh`, `forecast_energy_need_24h_kwh`, `planned_heating_hours`, `effective_capacity_kwh_k`, and the blind `[M-07]` `peak_cycle_latched` lock from `StrategyContext`.
  - Off-Peak scheduling now uses a binary search over `predict_trajectory()` with a minimum free-coast horizon of `max(remaining_HC, 1.5 * effective_dead_time)` so heat already in transit in the slab is always accounted for, and stops cleanly when free coast stays comfortable and reaches `hc_ceiling`.
  - Peak-hour control compares free-coast (`u = 0`) vs minimum-cycle pulse (`u = pulse`) directly, stopping running cycles once free coast recovers above `target_temp` (subject to the Danfoss 30-min lock), with distinct `decision_reason` strings for near-HC and MPC overshoot skips.
- **Pure Thermal Models & Upstream Sensor Conditioning (`models/`, `climate.py`)**: Removed `window_open` and `in_post_airing_recovery` from `ModelObservation`. `climate.py` masks `room_temp = None` during window open and post-airing recovery so models run open-loop without assimilating cold drafts, and `predict_trajectory()` always starts from the internal estimated state.

### Removed
- **`estimate_energy_need_kwh()`** from `ThermalModelBase`, `Gamma1DModel`, and `Rc2NodeModel`.
- **Energy-balance diagnostic sensors & attributes**: `forecast_energy_need_24h_kwh`, `slab_energy_in_transit_kwh`, and `planned_heating_hours` (diagnostic sensor count: `15 → 12`).

### Fixed
- **Post-Airing Recovery Self-Cancellation (`environment.py`, `climate.py`, `strategy.py`)**: Froze `_pre_airing_temp` on window opening, changed the expiration/early-exit check to `elif` so recovery never cancels on the same tick it arms, evaluated early rebound against `pre_airing_temp - tolerance`, and blocked `projected_error > rule_b_threshold` while recovery is active.
- **`Rc2NodeModel.predict_trajectory()` Airing Fallback (`models/rc_2node.py`)**: Fixed inverted guard that fell back to raw cold `obs.room_temp` during window open/recovery instead of using the estimated internal state `_t_room_est`.
- **State Restore Derivative Preservation (`models/gamma_1d.py`)**: Avoided resetting `_temp_derivative` and `_projection_history` during startup state restoration (`room_temp=None, outdoor_temp=None`).

---

## [0.10.0] - 2026-12-17

### Added
- **Trajectory-Based MPC in `strategy.py` (`[BRAIN - M-13]`)**: Added model-agnostic `predict_trajectory_fn` and `slab_temp_est` to `StrategyContext`. Off-Peak precharge now skips when free-coast simulation satisfies `target_temp` and `hc_ceiling` at `t_hc_end`, and Peak-hour Rule B uses multi-step forward simulation to detect upcoming drops and block startups that would overshoot `target + hard_overshoot_margin`.
- **Free-Gain Observer `q_int` in `Rc2NodeModel` (`[MODELS - M-16]`)**: Added slow 4h EMA tracking of `_free_gain_w` (`[-300, +1500] W`) from `residual_power_w`, persisted in `Store`, exposed via `ModelSnapshot.free_gain_w` and climate attributes, and exponentially decayed (`exp(-t / 2h)`) in `predict_trajectory()`.

### Changed
- **Model Ownership of Online Calibration (`[MODELS - M-14]`)**: Added `supports_online_calibration` on `ThermalModelBase` (`True` on `Gamma1DModel`, `False` on `Rc2NodeModel`) so `climate.py` no longer applies Mode B `heat_loss`/`dead_time` overrides or `sync_calibration()` to `Rc2NodeModel`, protecting `C_room = H / k_ext`.
- **Active Model Effective Capacity in `StrategyContext` (`[BRAIN - M-15]`)**: Passed `ModelSnapshot.effective_capacity_kwh_k` (via `_active_model_capacity_kwh_k`) to `evaluate_heating_strategy()` instead of the static config value.

### Fixed
- **Zero-Watt Startup Spike (`climate.py`)**: Initialized `self._slab_power_w: float | None = None` (matching `_heat_loss_power_w` and `_residual_power_w`) to prevent a `0.0 W` spike during the first 5 seconds of Home Assistant startup.
- **Hassfest Brand Cleanup (`brand/`)**: Removed duplicate `dark_icon*`, `dark_logo*`, and `logo*` files identical to `icon.png` / `icon@2x.png`.

---

## [0.9.1] - 2026-12-17

### Fixed
- **Consistent `C_slab` & `C_room` Factorization in `Rc2NodeModel` (`models/rc_2node.py`)**: Extracted `_c_slab_kwh_k` (`power_watts / 1000 / p_chauffe`) and `_c_room_kwh_k` (`heat_loss_wk / 1000 / k_ext`, with `> 0` guards) as single-source properties shared by `_build_snapshot()` and `estimate_energy_need_kwh()`, eliminating divergence between `slab_energy_in_transit_kwh`, `effective_capacity_kwh_k`, and `planned_heating_hours`.
- **Hourly Forecast Fallback for `slab_energy_in_transit_kwh` (`models/rc_2node.py`)**: Used `obs.outdoor_forecast_hourly[0][1]` in `_build_snapshot()` when `outdoor_temp` is unavailable so equilibrium slab offset stays accurate without hardcoding a static fallback.

---

## [0.9.0] - 2026-12-17

### Changed
- **Strict Separation of Responsibilities (`models/`, `climate.py`, `sensor.py`)**:
  - Enriched `ThermalModelBase` (`short_label`, `supports_slab_temp`, `from_config()`, `sync_calibration()`) and `ModelSnapshot` (`effective_capacity_kwh_k`), and added polymorphic registry helpers `create_thermal_model()` / `get_model_class()` in `models/__init__.py`.
  - Removed the `gamma_1d` special case (`_active_model = None`) and all duplicated Kalata/Gamma slab kernel logic from `climate.py`; `climate.py` now always delegates state estimation, trajectory projection, persistence, and `estimate_energy_need_kwh()` polymorphically to `self._active_model` (with seamless migration of legacy top-level `gamma_1d` store data).
  - Removed hardcoded `MODEL_RC_2NODE` branches in `climate.py` and `sensor.py`, and exposed `slab_temp_est` in climate `extra_state_attributes` when provided by the active model.

### Fixed
- **Post-Airing Realignment in `Gamma1DModel`**: `Gamma1DModel.update()` now tracks freeze state (`_was_frozen`) and realigns `_filtered_temp` cleanly to `room_temp` on recovery exit, matching legacy behavior.
- **History Pruning on Restore**: `Gamma1DModel.update()` prunes expired `projection_history` / `model_error_history` and recomputes `_model_error_rms` when called after state restoration.

---

## [0.8.5] - 2026-12-17

### Changed
- **Decouple `slab_power_w` & Active Model State (`climate.py`)**: Removed `self._slab_power_w` assignment from `_record_slab_energy_pulse()`, generalized `self._active_model: ThermalModelBase | None`, and updated `INTEGRATION_VERSION` in `const.py` to match `manifest.json`.
- **Expose `slab_energy_in_transit_kwh` in `Rc2NodeModel` (`models/rc_2node.py`)**: Computed excess slab thermal energy above steady-state cooling (`c_slab * max(0, T_slab - T_slab_eq)`) directly from the 2-node observer state instead of relying on Gamma 1D pulses.

---

## [0.8.4] - 2026-12-17

### Fixed
- **Prevent Gamma 1D Slab Power Overwrite Under `rc_2node` (`climate.py`)**: Guarded `_record_slab_energy_pulse()` so it no longer overwrites `self._slab_power_w` with `_compute_slab_power_w()` (Gamma 1D kernel) when `active_model` is `rc_2node`, eliminating periodic vertical spikes on `slab_power_w` and `residual_power_w`.
- **Smooth `Rc2NodeModel` Trajectory & Derivative (`models/rc_2node.py`)**: Anchored `predict_trajectory()` on the Luenberger-filtered `self._t_room_est` (instead of raw 0.1 °C quantized `room_temp`, except during open window / post-airing recovery) and replaced the fixed `0.7 / 0.3` EMA on `_derivative_smooth` with a time-step-invariant 1-hour low-pass filter (`alpha_v = min(1.0, dt_h / 1.0)`), removing Zigbee stair-step noise on `temp_projected_ahead`, `temp_predicted_for_now`, and `residual_power_w`.

---

## [0.8.3] - 2026-12-14

### Added
- **Physical Regularization Hook for Auto-Tuning (`tuning_penalty`)**: Added `ThermalModelBase.tuning_penalty(params, context)` to the shared `tuner.py` objective and implemented it in `Rc2NodeModel` to penalize unphysical regimes ($a > b$ or implied slab capacity outside `[3.5, 18.0] kWh/K`) without altering displayed historical RMS.

---

## [0.8.2] - 2026-12-13

### Fixed
- **Fixed Evaluation Horizon for `Gamma1DModel` Auto-Tune**: Added an optional `eval_horizon_hours` to `Gamma1DModel` (pinned to the room's baseline `dead_time_hours` during `tune_model`), allowing `(heat_loss_wk, thermal_capacity_kwh_k, dead_time_hours)` to be jointly optimized on an honest fixed horizon without collapsing `dead_time_hours` to its lower bound.

---

## [0.8.1] - 2026-12-13

### Changed
- **Localized Auto-Tune Preview (`OptionsFlow`)**: Replaced hardcoded English preview text with native Home Assistant translation steps (`model_params_tuned`, `model_params_no_gain`) and localized eligibility error keys (`options.error.*`) in EN/FR.
- **Physical Floor-Heating Bounds for `Rc2NodeModel`**: Tightened Auto-Tune box constraints (`rc2_p_chauffe` in `[0.15, 1.5]`, `rc2_a` in `[0.01, 0.15]`, `rc2_b` in `[0.02, 0.30]`, `rc2_k_ext` in `[0.005, 0.10]`) to prevent unphysical light-radiator local optima.

---

## [0.8.0] - 2026-12-13

### Added
- **Shared Model Auto-Tuner (`models/tuner.py`)**: Added a model-agnostic, pure-Python bounded Nelder-Mead optimizer and Home Assistant `recorder` history resampler (`async_load_history_observations`) with window-open masking and `observed_heater` support in Simulation Mode.
- **Per-Model Tunable Specs**: Declared tunable parameter descriptors (`TunableParam`) on `Gamma1DModel` (`heat_loss_wk`, `thermal_capacity_kwh_k`, `dead_time_hours`) and `Rc2NodeModel` (`rc2_p_chauffe`, `rc2_a`, `rc2_b`, `rc2_k_ext`).
- **Auto-Tune Preview in `OptionsFlow`**: Added `model_action` step to run Auto-Tune on selected models and preview a Markdown before/after comparison (`RMS` and parameter values) inside `model_params` — nothing is saved until explicit user confirmation.
- **Auto-Tune Data Threshold (`auto_tune_min_days`)**: Added configurable minimum history window (default `7` days) in `4. Hardware Wiring & Simulation`, paired with automatic cycle count, cumulative heating, and ΔT eligibility checks.

### Changed
- **Removed Mode B UI Options**: Removed `auto_calibrate_heat_loss`, `heat_loss_confidence_samples`, and `auto_calibrate_dead_time` from `ConfigFlow` and `OptionsFlow` forms (passive Mode A diagnostic sensor and backward compatibility preserved).

### Fixed
- **Gamma Slab Pulse Persistence Across Restart**: Updated `_async_restore_persisted_store()` in `climate.py` to use `_slab_pulse_window_hours()` (`5.2 × θ`) instead of the legacy `max(4.0, 1.5 × θ)` cutoff, preventing sudden `P_dalle` drops after Home Assistant restarts.

---

## [0.7.2] - 2026-12-12

### Changed
- **Collapsible Model Sections in `OptionsFlow`**: Wrapped `Gamma 1D` and `RC 2-Node` fields in Home Assistant `section()` blocks inside `model_params`, showing only sections for the selected active/shadow models while keeping flat option storage.
- **Hardware Power Moved to Wiring Menu**: Moved `power_watts` (*Thermal Power (W)*) from `model_params` to `wiring` (`4. Hardware Wiring & Simulation`) alongside the physical heater relay.

---

## [0.7.1] - 2026-12-12

### Fixed
- **RC 2-Node `NumberSelector` Step Validation (`400: Bad Request`)**: Changed `step=0.0001` to `step="any"` on `rc2_p_chauffe`, `rc2_a`, `rc2_b`, and `rc2_k_ext` in `_build_rc2_schema()` (`config_flow.py`), fixing Home Assistant's `NumberSelector` schema rejection (`step < 1e-3`) when opening `model_params` or `rc2_params`.

---

## [0.7.0] - 2026-12-12

### Added
- **Pluggable Thermal Model Architecture (`models/`)**: Introduced `ThermalModelBase` (`models/base.py`), `MODEL_REGISTRY`, `Gamma1DModel` (`gamma_1d`), and `Rc2NodeModel` (`rc_2node`) with counterfactual trajectory projection (`predict(horizon_hours, assumed_heater_on)`).
- **Per-Model Shadow Mode**: Added `active_model` and `shadow_models` configuration options with dedicated `Store` persistence and dynamic diagnostic sensors (`temp_projected_ahead`, `temp_predicted_for_now`, `model_error`, `model_error_rms`, etc.) for passive side-by-side model comparison.

### Changed
- **Modular Regulation Split**: Extracted `CompressorFSM` (`compressor_fsm.py`), weather/window helpers (`environment.py`), and `StrategyBrain` (`strategy.py`) from `climate.py` for clean separation between physical modeling, compressor hardware safeties, and tariff/comfort strategy.
- **4-Category Options Menu (`OptionsFlow`)**: Migrated `PwmFloorHeatingOptionsFlowHandler` to a structured 4-entry menu (`model_select` → `model_params`, `strategy`, `safeties`, `wiring`) with dynamic model parameter filtering, and clarified `dry_run` labels as *Simulation Mode (no physical switching)*.
- **Zero-Regression Defaults**: Existing installations continue defaulting to `active_model: "gamma_1d"` and `shadow_models: []`.

### Removed
- **Redundant `rc2_lookahead_hours` Option**: Removed the redundant lookahead parameter from `RC 2-Node` configuration forms (prediction horizons remain driven by the room's dead time / `strategy`).

---

## [0.6.2] - 2026-12-05

### Fixed
- **Horizon-Consistent `E_slab` Fallback**: Removed the stale `_slab_energy_in_transit_kwh` fallback in `_update_trajectory_projection()` so `e_slab_kwh` always uses `_compute_slab_energy_over_horizon(now, effective_dead_time)` (returning `0.0` when no pulses are active).
- **Thermal Capacity Traceability**: Exposed `thermal_capacity_kwh_k` in `climate` `extra_state_attributes` and `diagnostics.py`.

---

## [0.6.1] - 2026-12-05

### Changed
- **Documentation & PyPI Metadata Sync**: Synchronized `pyproject.toml` to `0.6.1`, added Python 3.13 classifier, added the complete Thermodynamic Model Parameters & Calculated Quantities table to `README.md`, and removed obsolete `floor_temp_sensor` / `wind_factor` / `room_tau_hours` references.

---

## [0.6.0] - 2026-12-05

### Changed
- **Decoupled Thermal Capacity (`thermal_capacity_kwh_k`)**: Replaced `room_tau_hours` / `slab_tau_hours` with a direct, decoupled `thermal_capacity_kwh_k` ($C_{\text{eff}}$ in kWh/K, range `0.5–30.0`, default `4.0`) independent of $H_{\text{eff}}$, preventing small well-insulated rooms from collapsing to tiny $C_{\text{eff}}$ values.
- **2nd-Order Gamma Diffusive Slab Kernel (`P_slab` & `E_slab`)**: Replaced the rectangular `[0.5*theta, 1.5*theta]` slab pulse boxcar with a smooth 2nd-order gamma impulse response ($t_0 = 0.3\,\theta_{\text{eff}}$, $\tau_{\text{diff}} = 0.7\,\theta_{\text{eff}}$, $k(u) = \frac{u}{\tau_{\text{diff}}^2} e^{-u/\tau_{\text{diff}}}$), eliminating trapezoidal steps on `P_slab` while conserving 100% of pulse energy.

---

## [0.5.2] - 2026-12-04

### Added
- **Lagged Prediction Sensor (`temp_predicted_for_now`)**: Exposed the already-computed `T_projected(t - effective_dead_time)` value as a diagnostic temperature sensor and climate attribute, allowing direct superposition with real room temperature in native Home Assistant `history-graph` cards without custom frontend dependencies.

---

## [0.5.1] - 2026-12-04

### Added
- **Global Zone Time Constant (`room_tau_hours`, `M-11`)**: Renamed `slab_tau_hours` to `room_tau_hours` (*Global Zone Thermal Time Constant (slab + building, hours)*) in `ConfigFlow`, `OptionsFlow`, and EN/FR translations, widened its allowed range from `60.0 h` to `120.0 h` for high-inertia / well-insulated buildings, and preserved `slab_tau_hours` as a backward-compatible configuration alias.

### Fixed
- **Delayed Slab Power Release (`[0.5 * theta, 1.5 * theta]`)**: `_compute_slab_power_w()`, `_compute_slab_energy_in_transit()`, and `_compute_slab_energy_over_horizon()` now share `_slab_pulse_window_hours()` so slab pulses wait `0.5 * effective_dead_time` before releasing heat into the room, eliminating negative `residual_power_w` spikes at compressor startup while conserving 100% of pulse energy.
- **Horizon-Aligned `E_slab` in `temp_projected_ahead`**: Added `_compute_slab_energy_over_horizon()` so `_update_trajectory_projection()` only integrates the fraction of active slab pulses released between `t` and `t + effective_dead_time`, matching `E_ext` on the same horizon.
- **Physical `window_sensor` Mode A Guard**: `_check_window_open_state()` now updates `_last_window_open_ts` when a physical `window_sensor` reports `"on"`, ensuring Mode A rejects 24h calibration windows contaminated by manual airing.
- **Airings & Telemetry Polish**: Set `residual_power_w` to `None` (instead of `0.0`) during open-window / post-airing recovery, removed unreachable dead code in `_update_trajectory_projection()`, and displayed `_effective_dead_time` (instead of configured `_dead_time`) in `_decision_reason` messages.

---

## [0.5.0] - 2026-12-04

### Added
- **Heat-Balance Telemetry Sensors (`slab_power_w`, `heat_loss_power_w`, `residual_power_w`)**: Added 3 diagnostic power sensors (in W) and corresponding climate attributes to expose the instantaneous slab thermal power ($P_{\text{slab}}$), outdoor envelope heat loss ($P_{\text{ext}}$), and unexplained residual thermal power ($P_{\text{residual}} = C_{\text{eff}} \cdot \frac{dT}{dt} - (P_{\text{slab}} - P_{\text{ext}})$).

### Changed
- **Pure Heat-Balance Projected Temperature (`temp_projected_ahead`)**: Replaced the derivative + `transit_boost` fade formula in `_update_trajectory_projection()` with a deterministic heat balance $T_{\text{proj}} = T_{\text{filtered}} + \frac{E_{\text{slab}} - E_{\text{ext}}}{C_{\text{eff}}}$, eliminating non-physical plateaus and double-counting.

### Removed
- **Unused Configuration Options (`solar_sensor`, `wind_sensor`, `floor_temp_sensor`)**: Removed solar irradiance credit, wind convective amplification, and hydronic floor loop temperature sensors (`max_floor_temp` / `min_floor_temp`) from config flow, climate logic, diagnostics, and translations (legacy keys on existing config entries are silently ignored).

---

## [0.4.4] - 2026-11-29

### Added
- **Automatic Post-Peak-Cap Slab Diffusion Pause**: After a `peak_cycle_cap` stop in Peak hours, automatically enforces a slab thermal diffusion pause of `0.5 * effective_dead_time` (clamped between `min_off_cycle_duration` and `60 min`, no extra UI setting) before allowing a new Peak top-up, preventing back-to-back blind cycles before the heat wave reaches the room sensor (bypassed on comfort/freeze emergency or off-peak entry).

### Fixed
- **Solar-Corrected Energy Balance (Mode A)**: Solar gains accumulated during the rolling 24h window (`solar_credit_kwh / 24h` per hourly snapshot, persisted) are now added to injected energy, removing systematic `H` underestimation on sunny days.
- **Window-Contaminated Sampling Rejection (Mode A)**: A rolling window is rejected for heat-loss sampling if a window is currently open or a ventilation event occurred during the window (`_last_window_open_ts`, persisted in `Store`), so airing-related extra losses no longer inflate `H`.
- **Conservative Sample EMA**: Mode A EMA weight lowered from `0.15` to `0.05` (`HEAT_LOSS_SAMPLE_EMA_WEIGHT`) since successive rolling windows share ~90% of their data.
- **Smooth Transit-Boost Fade**: The `E_transit` projection boost now fades linearly between `dT/dt = 0.05` and `0.15 °C/h` (`TRANSIT_BOOST_FADE_START/END_DERIV`, cap `TRANSIT_BOOST_MAX_C = 0.5°C`) instead of dropping discontinuously and polluting `model_error_rms`.
- **Consistent Dead-Time Rest Guard**: `_async_start_heating_safe` now uses `2 * effective_dead_time` (instead of configured `dead_time`) for the relaxed-slab rest check, matching the projection engine.
- **`MAX_HEAT_LOSS_WK` Constant**: Moved hardcoded `500.0` upper bound for Mode A samples to `const.py`.

---

## [0.4.3] - 2026-11-27

### Fixed
- **Non-Circular 24h Energy-Balance Heat-Loss Calibration (Mode A)**: Replaced the passive night-cooling formula (`sample_ua = -tau * H_config * dT/dt / delta_T`, which was circular in `H_config` and drove `H` downward on heavy slabs) with a rolling 24h energy balance (`H = (E_injected - C_eff * delta_T_room) / (dt_span * avg_delta_T)`), persisted across restarts in `Store`.
- **Unified Thermal Capacity (`C_eff`)**: Eliminated the discrepancy between `_effective_thermal_capacity_kwh_k()` and Mode A calibration so all energy calculations share a single thermal capacity source.
- **Relaxed-Slab Guard for Dead-Time Identification (Mode B)**: Dead-time (`theta`) inflection samples are now accepted only for cycles started after at least `2 * dead_time` of rest with zero solar credit, eliminating downward bias from back-to-back cycles.
- **Dead Code Cleanup**: Removed obsolete v0.3.x `_async_quota_sensor_changed` callback referencing removed `_enforce_daily_quota_sensor`.

### Changed
- **Slab In-Transit Energy in Projected Temperature**: `_update_trajectory_projection()` now incorporates bounded net `slab_energy_in_transit_kwh / C_eff` (capped at `+0.5°C`) while `dT/dt <= 0.05°C/h` so `temp_projected_ahead` reflects heat already propagating through the slab before room temperature accelerates.

---

## [0.4.2] - 2026-11-26

### Fixed
- **Peak-Hour Micro-Cycling (`M-07` — Cycle Latch & Equivalent-°C Entry Gate)**:
  - Latched active Peak-hour `anticipated_drop` cycles (`_cycle_start_decision_key`, persisted across restarts in `Store`) so rising `slab_energy_in_transit_kwh` during a run no longer triggers `energy_balance_satisfied` at `t + 1 min` and truncates recovery cycles to `min_cycle_duration` (30 min).
  - Converted Peak-hour entry gating to equivalent room temperature drop (`delta_t_equiv = net_energy_needed_kwh / c_eff >= rule_b_threshold`) so negligible modeled kWh noise no longer starts a compressor, while preserving clean HC-to-HP handoffs and end-of-off-peak scheduling.

---

## [0.4.1] - 2026-11-25

### Fixed
- **Stale Decision Key Across Control Ticks**: Replaced the cross-tick `self._decision_key` exclusion guard with a per-tick `decision_set_this_tick` flag so `decision` and `decision_reason` cleanly return to `idle` as soon as a room stabilizes after `energy_balance_satisfied`, `off_peak_deferred`, or `overshoot_cutoff`.

---

## [0.4.0] - 2026-11-25

### Breaking Changes
- **Mandatory Weather API & External Sensor**: `weather_entity` (hourly forecast API) and `outdoor_sensor` are now required in `ConfigFlow` / `OptionsFlow`, powering a 3-tier demand-curve fallback cascade.
- **Removal of Legacy Midnight Daily Quota & Quota Entities**: Removed `enforce_daily_quota`, `enforce_daily_quota_sensor`, `use_weather_forecast_average`, `energy_quota_24h_kwh`, `heating_hours_remaining_24h`, `daily_quota_blocked`, `unserved_quota_carryover_hours`, and `decision: quota_reached`. Replaced by dedicated predictive energy-balance companion sensors (`forecast_energy_need_24h_kwh`, `slab_energy_in_transit_kwh`, `planned_heating_hours`).

### Added
- **3-Tier Forecast Demand Curve (`M-01`)**: Computes hourly thermal power demand $P_{\text{need}}(t)$ over a rolling 24h horizon with automatic fallback: **Tier 1** (`weather_api`) $\to$ **Tier 2** (`outdoor_persistence` 24h local history) $\to$ **Tier 3** (`kalata_derivative` passive cooling slope).
- **Slab In-Transit Energy Tracker (`M-02`)**: Continuously tracks injected compressor energy propagating through the slab over $1.5 \cdot \theta_{\text{eff}}$ (`slab_energy_in_transit_kwh`), combined with closed-loop room recalibration $C_{\text{eff}} \cdot (T_{\text{cur}} - T_{\text{target}})$ to prevent back-to-back blind heating cycles.
- **Unified HC/HP Engine with End-of-Off-Peak Scheduling (`M-03`)**:
  - Schedules off-peak heating pulses toward the end of the off-peak window (`off_peak_end_entity` or configurable `off_peak_duration_hours`, default `8.0 h`), exposing `off_peak_deferred` and `energy_balance_satisfied` decision states.
  - Configurable `off_peak_comfort_margin` (default `+0.3°C`, range `0.0–0.5°C`) prevents overnight charging from pushing rooms into the `+1.0°C` hard overshoot ceiling.
  - Peak-hour heating restricted to strict top-up cycles (`peak_max_run_duration`) only when a deficit is predicted before the next off-peak window.
- **Zero-Impact Home Assistant Restart Persistence (`M-04`)**: Persists timestamped `slab_energy_pulses`, rolling 24h `outdoor_history_24h`, cached `weather_forecast_curve`, and open-window / post-airing recovery timestamps (`_window_open`, `_window_recovery_until`, `_temp_history`) in `Store` so restarts have zero impact on thermal calculations.
- **New Diagnostic Companion Sensors (`M-05`)**: Added `forecast_energy_need_24h_kwh`, `slab_energy_in_transit_kwh`, and `planned_heating_hours` with full EN/FR translations, updated `README.md`, and 101 passing Pytest unit/E2E tests.

---

## [0.3.11] - 2026-11-23

### Added
- **Configurable Post-Airing Stabilization (`post_airing_recovery_minutes` & `post_airing_recovery_tolerance`)**:
  - Exposed `post_airing_recovery_minutes` (default `45` min, `0–180`, `0` to disable) and `post_airing_recovery_tolerance` (default `0.2` °C, `0.0–2.0`) in `ConfigFlow`, `OptionsFlow`, and climate entity attributes, with detailed UI descriptions in English and French.
  - Added early-exit convergence: the stabilization window ends early as soon as room temperature recovers within `post_airing_recovery_tolerance` of the pre-airing temperature.

### Fixed
- **Immediate Recovery Arming on Window Closure**:
  - Fixed a same-tick race condition where `_check_window_open_state` clearing `window_open` (e.g. on software `window_timeout` expiration) inside `_async_control_heating` left `_window_recovery_until` uninitialized until the next sensor event, allowing `emergency_deficit` or `anticipated_drop` to trigger spuriously.

---

## [0.3.10] - 2026-11-22

### Fixed
- **Post-Airing Trajectory & Kalata Observer Freeze**:
  - Froze the Kalata alpha-beta observer state (`_filtered_temp`, `_temp_derivative`, `_derivative_smooth`) during open-window events and throughout the 30-minute post-airing passive rebound (`POST_AIRING_RECOVERY_MINUTES`), preventing cold air drops from inducing negative projected slopes after windows close.
  - Suspended Rule 0 (`emergency_deficit`) and raw-error triggers in Rule B during `in_recovery` so the warm slab naturally reheats room air without spurious compressor startups.
  - Realigned `_filtered_temp` cleanly to stabilized room temperature at the end of the recovery window.

---

## [0.3.9] - 2026-11-22

### Changed
- **User-Friendly Compressor State Labels (`fsm_state`)**:
  - Renamed the `fsm_state` diagnostic sensor from `"Danfoss FSM state"` / `"État FSM Danfoss"` to `"Compressor state"` / `"État compresseur"` and simplified its state labels (`Idle` / `Au repos`, `Running (min. lock)` / `En marche (durée min.)`, `Running` / `En marche`, `Safety rest` / `Repos sécurité`).

---

## [0.3.8] - 2026-11-22

### Added
- **Translated `decision` Diagnostic Sensor (`ENUM`)**:
  - Added a dedicated `sensor.<zone>_decision` diagnostic entity (`SensorDeviceClass.ENUM`) exposing short machine keys (`off`, `idle`, `off_peak_precharge`, `anticipated_drop`, `sensor_stale`, etc.) with native English and French translations (`strings.json`, `translations/en.json`, `translations/fr.json`) and full history/logbook tracking.
  - Exposed the detailed explanation string with live values in the `detail` attribute of the `decision` sensor while preserving `decision_reason` on the `climate` entity for backward compatibility.

### Changed
- **Optional Stale Sensor Watchdog (`0` min)**:
  - Lowered the minimum value of `sensor_stale_timeout_minutes` in `ConfigFlow` and `OptionsFlow` from `30` to `0`, allowing users to disable the stale sensor fail-safe shutdown directly from the UI when using battery-powered sensors with long reporting intervals.

---

## [0.3.7] - 2026-11-15

### Changed
- **Dynamic Multi-Zone Inter-Compressor Anti-Inrush Cooldown**:
  - Replaced the static per-zone `stagger_delay` configuration with a shared 5-minute (`300s`) inter-compressor startup cooldown stored in `hass.data[DOMAIN]`.
  - Solo zone startups now engage with `0s` delay, while any other zone attempting to start within 5 minutes of another compressor's startup is deferred with `Staggered startup delay (Xs remaining, anti inrush peak protection)` and updated `next_transition_time`.
  - Removed `stagger_delay` from `OptionsFlow` UI and translations while preserving backward compatibility for existing config entries.

---

## [0.3.6] - 2026-11-15

### Fixed
- **Stale Sensor Watchdog (`last_reported` Heartbeat Support)**:
  - Updated sensor timestamp tracking (`_extract_state_timestamp` / `_refresh_sensor_timestamp`) to prioritize Home Assistant's `last_reported` timestamp (with fallback to `last_updated`), preventing false fail-safe shutdowns when a room temperature stays perfectly steady and sensors only emit identical readings.
  - Ignores `unknown` and `unavailable` states so genuine sensor outages still trigger the stale watchdog as expected.

---

## [0.3.5] - 2026-11-14

### Added
- **UI Exposure for `off_peak_start_entity`**:
  - Added `off_peak_start_entity` (`input_datetime` / `sensor`) to both `ConfigFlow` and `OptionsFlow` with English and French translations so users can configure their scheduled off-peak start time entity directly in the UI for `sensor.<zone>_next_transition_time`.

---

## [0.3.4] - 2026-11-14

### Added
- **Full UI ConfigFlow & OptionsFlow Feature Parity (`F-11`)**:
  - Exposed `comfort_temp`, `enforce_daily_quota_sensor`, `window_detection_sensor`, `min_cycle_duration`, `min_off_cycle_duration`, and `max_cycles_per_day` in both `ConfigFlow` and `OptionsFlow` with full English and French translations.
- **Persistent Sensor Watchdog Timestamps & Outdoor Sensor Coverage (`F-05`)**:
  - Persists `cur_temp_ts`, `outdoor_temp_ts`, and `last_heat_loss_sample_ts` in the Home Assistant `Store` so stale sensor detection survives restarts and config reloads without being masked by boot-time `last_updated` resets.
  - Evaluates outdoor sensor staleness and falls back cleanly to the rolling 24h weather forecast when the outdoor sensor is stale.
- **Real-Entity FSM & Safety Unit Tests (`F-14`)**:
  - Replaced standalone `MockDanfossFSM` in `tests/test_fsm.py` with tests exercising `PwmFloorHeatingThermostat` directly, plus dedicated tests for `F-04`, `F-07`, and `F-13` (90 unit tests passing).

### Changed
- **Kalata Process Noise Default & Import-Time I/O Removal (`F-08`, `F-13`)**:
  - Lowered `DEFAULT_KALATA_PROCESS_NOISE` from `0.005` to `0.001` `(°C/h)²/h`.
  - Replaced synchronous `open("manifest.json")` at module import time in `const.py` with a static `INTEGRATION_VERSION = "0.3.4"` verified against `manifest.json` by unit test, eliminating Home Assistant 2024.6+ event-loop blocking I/O warnings.
- Bumped integration version to `0.3.4` in `manifest.json` and `pyproject.toml`.

### Fixed
- **Mode A / Mode B Heat Loss ($H$) Downward Drift Prevention (`F-07`)**:
  - Restricted passive Mode A heat loss sampling to genuine night-time cooling windows (`23:00–06:00` local time with zero solar credit), throttled sample counting to at most 1 sample per hour, and enforced a minimum safety floor of `50%` of configured baseline $H$ (`MIN_HEAT_LOSS_RATIO = 0.50`) in Mode B even after `heat_loss_confidence_samples` is reached.
- **Rule B Anticipation Threshold Cap & Passive-Regime RMS Accumulation (`F-08`)**:
  - Restricted `_model_error_history` accumulation to passive cooling/resting regimes (`FSM_IDLE` / `FSM_WAITING_MIN_OFF` and `derivative_smooth <= 0.05`) and capped `rule_b_threshold` at `0.60°C` (`MAX_RULE_B_THRESHOLD`), preventing positive-slope heating or solar ramps from paralyzing Peak-Hour dead-time anticipation.
- **Decoupled Safety Guards from Outdoor Sensor Availability (`F-04`)**:
  - Moved Rule 0 (Emergency comfort deficit bypass), Rule C (Overshoot prevention), Hard Ambient Overshoot Ceiling, Stale Sensor Watchdog, and Rule E (Open window cutoff) outside the `outdoor_temp is not None` requirement so they remain unconditionally active even if the outdoor sensor becomes `unavailable`.
- **Smoothed Derivative Consistency & Window Detection Execution Order (`F-09`, `F-10`)**:
  - Exposed `_derivative_smooth` in `sensor.<zone>_temp_derivative_hourly` and `diagnostics.py` to match `climate.py`.
  - Updated `_temp_history` and the Kalata state observer before evaluating `_check_window_open_state()`, using `_derivative_smooth` consistently for ventilation detection and recovery.

---

## [0.3.3] - 2026-11-14

### Added
- **Persistent FSM State & Daily Counters Across Restarts/Reloads (`F-01`)**:
  - Persists `fsm_state`, `last_state_change`, `cycle_start_time`, `cycles_today`, `hours_run_today`, and `counters_date` inside the Home Assistant JSON `Store`.
  - Implemented `_reconcile_restored_fsm()`: when Home Assistant restarts or the config entry reloads while a compressor is actively running (`FSM_RUNNING_MIN_LOCK` or `FSM_RUNNING_NORMAL`), the integration restores the active running state and original start timestamp instead of forcing `FSM_WAITING_MIN_OFF`, protecting the mandatory 30-minute Danfoss oil-return minimum runtime lock.
- **Closed-Loop Physical Actuator Verification (`F-02`)**:
  - Implemented hardware-agnostic `_reconcile_rejected_or_stopped_heater()` to verify that `self._heater_entity` genuinely transitions to `"on"` after a `turn_on` call.
  - If a local hardware safety guard or manual override rejects the `turn_on` command (switch remains `"off"` past the 60-second confirmation window), the FSM cleanly reverts to `FSM_IDLE`, rolls back `_cycles_today`, and accumulates zero phantom runtime hours.
  - If an active heater is turned off externally after running for at least 5 minutes, actual elapsed runtime is recorded and the FSM transitions to `FSM_WAITING_MIN_OFF` to enforce the 15-minute pressure equalization rest.
- **Weather Forecast Service Response Caching (`F-17`)**:
  - Added a 15-minute TTL cache (`_weather_forecast_cache` / `_weather_forecast_cache_ts`) in `_async_update_weather_forecast()` so `weather.get_forecasts` is called at most once every 15 minutes instead of every 60 seconds during the control loop.
- **Unit Test Suite**:
  - Added 4 reconciliation and safety tests in `tests/test_v032_reconciliation.py` (`F-01`, `F-02`, `F-03`) and `test_weather_forecast_cache_ttl` in `tests/test_v028_features.py` (88 unit tests passing).

### Changed
- **Code Hygiene & Dead Code Removal (`F-16`)**:
  - Removed unused legacy constants from `const.py`, unused `_handle_thermostat_update` method from `sensor.py`, and unused imports from `config_flow.py`.
- Bumped integration version to `0.3.3` in `manifest.json`.

### Fixed
- **Peak-Hour Max Run Duration Unit Mismatch (`F-03`)**:
  - Fixed `_parse_timedelta()` where numeric `CONF_PEAK_MAX_RUN_DURATION` values saved by `OptionsFlow` (in minutes, e.g. `45`) were parsed as seconds (`45s` -> `0 min`), causing Rule G to cut off Peak-Hour heating cycles prematurely at 30 minutes. Numeric values for `CONF_PEAK_MAX_RUN_DURATION` are now explicitly parsed in minutes (`numeric_unit="minutes"`), and Rule G is guarded by `self._peak_max_run_duration.total_seconds() > 0`.
- **Danfoss 30-Minute Minimum Runtime Protection in `_async_stop_heating_safe()` (`F-01`)**:
  - Added a strict `min_cycle_duration` guard inside `_async_stop_heating_safe()` reconciliation so a running compressor within its 30-minute oil-return window can never be cut off prematurely.
- **Midnight Daily Counter Reset & Solar Forecast Alignment in User Local Timezone (`F-15`)**:
  - Replaced `datetime.now().date()` with `dt_util.now().date()` for midnight counter resets and aligned solar forecast timestamps with `dt_util.now()`.

---

## [0.3.2] - 2026-11-13

### Added
- **Active Reconciliation & Anti-Hijack Relay Guard**:
  - Implemented real-time event listener on `_heater_entity` (`async_track_state_change_event`). If the physical relay is turned ON unexpectedly by an external source (legacy thermostat, third-party automation, manual toggle) while FSM is resting (`FSM_IDLE` or `FSM_WAITING_MIN_OFF`), the thermostat immediately intercepts the event and schedules an active reconciliation cutoff (`turn_off`).
  - Hardened `_async_stop_heating_safe()`: when FSM is in `FSM_IDLE` or `FSM_WAITING_MIN_OFF`, actively queries the physical heater entity state in Home Assistant; if `state == "on"`, immediately issues a `turn_off` service call.
  - Startup reconciliation synchronization: verifies physical switch state upon `EVENT_HOMEASSISTANT_STARTED` during `_async_startup` to guarantee no residual boot-time heater excitation persists.
- **Unit Test Suite**:
  - Added `tests/test_v032_reconciliation.py` (5 unit tests) verifying reconciliation cutoff in `IDLE`, cutoff in `WAITING_MIN_OFF`, no-op when already `OFF`, immediate reaction to physical state change event, and clean bypass during authorized `RUNNING_MIN_LOCK`.

### Changed
- Bumped integration version to `0.3.2` in `manifest.json`.

---

## [0.3.1] - 2026-11-13

### Added
- **Native Next Transition Diagnostic Companion Sensor (`sensor.<zone>_next_transition`)**:
  - Automatically provisions a dedicated 9th diagnostic entity (`SensorDeviceClass.TIMESTAMP`) for each thermostat zone.
  - Predicts and surfaces the exact future wall-clock timestamp of the next FSM state transition (`turn_on` or `turn_off`).
  - Native Lovelace formatting displays relative time ("dans 1 heure", "in 45 minutes") or absolute timestamp according to user preferences.
  - Companion entity exposes rich diagnostic attributes:
    - `transition_type`: Direction of the upcoming transition (`turn_on` or `turn_off`).
    - `transition_reason`: Detailed physical or FSM rationale (e.g. Danfoss 15 min rest, scheduled off-peak precharge with stagger, Rule B cooling drop, quota completion, peak run cap).
    - `earliest_transition_time`: Earliest hardware-legal timestamp strictly respecting Danfoss compressor anti-short-cycle locks (30 min minimum runtime and 15 min pressure equalization rest).
- **Thermodynamic FSM Lookahead Engine**:
  - Implemented `_find_scheduled_off_peak_start(now)` dynamically detecting the next off-peak slot from linked sensors, schedule attributes, or `input_datetime` helpers.
  - Implemented `_update_next_transition_estimate(now)` predicting turn-off during active heating (Danfoss minimum runtime lock, peak-hour top-up run cap, daily thermal quota completion, or max continuous run diffusion pause) and turn-on during resting states (Danfoss rest lock, staggered off-peak precharge, or slab cooling trajectory intersection with Rule B).
- **Unit Test Suite**:
  - Added `tests/test_v031_transition_sensor.py` (6 unit tests) validating turn-off predictions (peak cap, quota completion, max continuous run), turn-on predictions (Danfoss rest, staggered off-peak, cooling drop), and companion sensor attribute surfacing.

### Changed
- Bumped integration version to `0.3.1` in `manifest.json`.
- Updated English and French translations with `next_transition_time` ("Next transition" / "Prochaine bascule").

---

## [0.3.0] - 2026-11-13

### Added
- **Stale Sensor Watchdog (Fail-Safe Heating Shutdown)**:
  - Tracks individual sensor update timestamps (`_cur_temp_ts`, `_outdoor_temp_ts`) on every incoming state change event.
  - Configurable stale timeout via `CONF_SENSOR_STALE_TIMEOUT_MINUTES` (default: 90 min, range: 30 to 360 min, step: 15 min).
  - Safely stops active heating, transitions FSM to `IDLE`, sets `sensor_stale: true` in `extra_state_attributes`, and records explicit diagnostic rationale in `decision_reason`.
  - Automatically clears `sensor_stale` and resumes normal control as soon as a fresh reading is received.
- **Software DTU 65.14 Slab Safeguards for Probe-less Installations**:
  - **Thermal Runaway Cutoff**: Triggers emergency heating cutoff if room heating derivative $dT/dt > +1.5^\circ\text{C/h}$ sustained for $> 30\text{ min}$ during active heating (`CONF_THERMAL_RUNAWAY_DERIVATIVE`, default: 1.5°C/h, range: 0.5 to 3.0°C/h, step: 0.1°C/h).
  - **Hard Ambient Overshoot Ceiling**: Unconditional immediate heating shutoff if room temperature exceeds target plus safety margin ($T_{\text{cur}} \ge T_{\text{target}} + \text{margin}$, `CONF_HARD_OVERSHOOT_MARGIN`, default: 1.0°C, range: 0.3 to 2.5°C, step: 0.1°C).
  - **Global Maximum Continuous Run Cap (`max_continuous_run`)**: Enforces maximum continuous run cap (`CONF_MAX_CONTINUOUS_RUN_MINUTES`, default: 120 min, range: 30 to 240 min, step: 15 min) across all tariff periods (including Off-Peak hours) to guarantee mandatory thermal diffusion rest intervals in the heavy slab.
  - **Emergency Comfort Deficit Bypass**: Rule 0 unconditional heating trigger if room falls severely below target ($T_{\text{cur}} \le T_{\text{target}} - 1.5^\circ\text{C}$), overriding daily thermal quota exhaustion blocks.
- **Runtime UI Configuration (Config Flow & Options Flow)**:
  - Exposed all four new safety parameters with UI number selectors (bounds, step, units) in both initial setup and runtime Options Flow.
  - Complete English (`en.json`) and French (`fr.json`) localization of all new parameters and descriptions.
- **Comprehensive Hardware Safety Test Suite**:
  - Added `tests/test_v030_safeties.py` (6 unit tests) asserting fail-safe watchdog shutdown, recovery, hard overshoot ceiling, global continuous run cap, thermal runaway derivative cutoff, emergency comfort deficit bypass, and config/options flow validation.

### Changed
- Bumped integration version to `0.3.0` in `manifest.json`.

---

## [0.2.9] - 2026-11-11

### Added
- **Two-Stage Mode B Self-Adaptation with Configurable Confidence Threshold**:
  - Introduced configurable `heat_loss_confidence_samples` (default: 10 samples) in both Config Flow and Options Flow.
  - Automatically transitions Mode B adaptation between two thermodynamic stages:
    1. **Stage 1 (Initial ramp-up, 3 <= N < threshold)**: Clamps effective heat loss within +/- 20% of baseline to protect against erratic early measurements.
    2. **Stage 2 (Full statistical confidence, N >= threshold)**: Releases the baseline safety clamp, applying 100% of the measured heat loss ($H_{\text{eff}} = H_{\text{measured}}$) directly with an absolute physical lower bound guard ($H \ge 0.5\text{ W/K}$).
  - Exposed `heat_loss_confidence_samples` attribute in `extra_state_attributes` and diagnostics export.
- **End-to-End Real Entity Unit Testing Suite**:
  - Implemented comprehensive end-to-end unit test suite in `tests/test_real_entity_e2e.py` operating directly on the live `PwmFloorHeatingThermostat` entity rather than isolated standalone simulator functions.
  - Validates Danfoss FSM transitions under time warping (mandatory 30 min oil return runtime lock and 15 min pressure equalization off-cycle lock).
  - Validates Rule G peak-hour run duration capping, DTU 65.14 slab water loop safeguards (max 28.0°C cutoff, freeze protection), and Mode B unconstrained adaptation on the real entity.

### Changed
- **Config Flow & Options Flow Heat Loss Lower Bound and Precision**:
  - Lowered minimum allowable heat loss coefficient `min` from 5.0 W/K to **1.0 W/K** in both Config Flow and Options Flow schemas, resolving validation errors on small, well-insulated, or passive rooms (e.g. offices, small bedrooms).
  - Refined selector step from 0.5 W/K to **0.1 W/K** for granular thermodynamic tuning.
- **Form Terminology Disambiguation**:
  - Renamed ambiguous "Heat Loss Coefficient H" to **"Baseline / Initial Heat Loss Coefficient H (W/K)"** (in French: **"Déperditions de référence (valeur initiale) H (W/K)"**), clearly establishing the distinction between baseline reference, measured passive loss (Mode A), and effective applied coefficient.

### Fixed
- Fixed `Value X is too small` validation error in Home Assistant UI when entering heat loss values below 5.0 W/K (e.g. 3.0 W/K).

---

## [0.2.8] - 2026-11-11

### Added
- **Rolling 24h Forecast Weather Average for Daily Thermal Quota**:
  - Added optional `weather_entity` selector and `use_weather_forecast_average` toggle in both Config Flow and Options Flow.
  - Resolves rolling 24-hour hourly forecast average from the weather service (calling `weather.get_forecasts` with fallback to state attributes) to stabilize the daily thermal energy quota ($E_{\text{day}}$) against instantaneous temperature fluctuations.
  - Exposed `forecast_outdoor_temp_24h` and `use_weather_forecast_average` telemetry attributes on the climate entity and diagnostics dump.
- **Weather Outage Graceful Fallback**:
  - Automatic and resilient fallback when the configured weather entity is unavailable or fails: automatically falls back to the previous day's calculated quota +5% (with explicit warning log) or to the instantaneous outdoor temperature sensor.
  - Exposed `weather_outage_fallback_active` telemetry attribute.
- **Unserved Quota Carry-Over**:
  - Automatic carry-over of unserved duty time at midnight (up to 2.0 hours maximum) into `unserved_quota_carryover_hours` to ensure slab thermal deficit is not discarded when heating was suspended (e.g., prolonged window opening or peak cap).
  - Exposed `unserved_quota_carryover_hours` telemetry attribute on the climate entity and diagnostics.
- **Native `PwmThermostatCoordinator` Architecture (`DataUpdateCoordinator`)**:
  - Introduced `PwmThermostatCoordinator` in `coordinator.py` orchestrating state synchronization between the master climate entity and companion diagnostic sensors.
  - Completely eradicated the startup busy-wait retry loop (`asyncio.sleep(0.1)`) and dispatcher signals in `sensor.py`.
  - Migrated `PwmDiagnosticSensor` to native `CoordinatorEntity[PwmThermostatCoordinator]` conforming strictly to Home Assistant Core architectural guidelines.

### Changed
- Replaced dispatcher event listeners on companion sensors with native coordinator push notifications.
- Diagnostics dump (`async_get_config_entry_diagnostics`) updated to support the coordinator pattern and export all new forecast and carry-over attributes.

---

## [0.2.7] - 2026-11-10

### Added
- **Continuous-Discrete Kalata Filter with Velocity Low-Pass Smoothing**:
  - Implemented continuous Kalata tracking formulation (`Kp = sqrt(2) * omega_0`, `Kv = omega_0^2` where `omega_0 = (q_proc / sigma_v^2)^0.25`) that scales smoothly across arbitrary time steps dt, strictly eliminating mathematical gain singularities when dt -> 0.
  - Added a first-order low-pass filter on temperature velocity (`tau_v = 1.0 h`) that completely eradicates the high-frequency +/- 0.8°C to +/- 1.2°C sawtooth ripple caused by discrete Zigbee 0.1°C stair-step quantization, yielding a smooth, continuous projected trajectory curve (`temp_projected_ahead`).
  - Added sub-second deduplication guard in `_update_trajectory_projection` (< 1 second) to cleanly ignore redundant sensor trigger cascades.
- **Dynamic Integration Version Resolution**:
  - Replaced hardcoded version strings across `device_info` and diagnostics with `get_integration_version()`, reading dynamically from `manifest.json`.
- **Configurable Regulation Parameters via Options Flow**:
  - `kalata_process_noise`: Filter process noise parameter q_proc (default: 0.005 (°C/h)²/h, adjustable from 0.001 to 0.100).
  - `outdoor_precharge_max_temp`: Outdoor temperature ceiling for Off-Peak precharge in Rule A (default: 12.0°C, adjustable from 5.0 to 20.0).
  - `comfort_safety_deficit`: Room deficit emergency override threshold in Rules D and G (default: 0.8°C, adjustable from 0.3 to 2.5).
  - `rule_b_min_threshold`: Baseline minimum anticipation threshold for Peak-hour heating in Rule B (default: 0.25°C, adjustable from 0.10 to 1.00).
  - Complete English (`en.json`) and French (`fr.json`) localization for all new configuration parameters.
- **Adaptive Rule B Trigger Threshold & RMS Diagnostic Metric**:
  - Replaced rigid static 0.15°C trigger in Rule B with an adaptive threshold scaled by statistical model uncertainty:
    `threshold = max(rule_b_min_threshold, 2.0 * RMS(model_error))`
    preventing spurious Peak-hour turn-ons triggered by background model/sensor noise.
  - Added continuous 24h rolling RMS calculation of model error (`model_error_rms`).
  - Exposed `model_error_rms`, `rule_b_threshold`, and `rule_b_min_threshold` attributes on the thermostat entity.
  - Added companion diagnostic sensor `model_error_rms` (`sensor.salon_model_error_rms`) to monitor digital twin fidelity on dashboards.

### Changed
- **Mode A Heat Loss & Dead Time Identification Noise Immunity**:
  - Switched passive calibration checks to consume the smoothed derivative `_derivative_smooth` instead of the raw quantized rate, protecting slab parameter estimation against measurement jitter.

### Fixed
- **Startup Redundant Projection Call**:
  - Removed duplicate `_update_trajectory_projection` execution in `_async_read_sensors` right before `_async_control_heating`.
- **Cleaned Dead Assignment**:
  - Removed write-only `self._heating_start_temp = self._cur_temp` assignment in `_async_start_heating_safe`.

---

## [0.2.6] - 2026-11-09

### Added
- **Adaptive PWM Period Modulation & Peak-Hour Run Cap (Rule G)**:
  - Asymmetric duration scheduling between tariff windows: promotes deep, continuous multi-hour accumulation cycles during cheap Off-Peak hours while enforcing a bounded run cap during expensive Peak hours.
  - Configurable `peak_max_run_duration` (default: 45 minutes, selectable 30-180 min in Options Flow) automatically terminating top-up cycles once the cap is reached to allow injected heat pulses to diffuse through the slab.
  - Fully compliant with Danfoss minimum 30-minute runtime requirement.
  - Automatic comfort emergency bypass (if room deficit >= 0.8°C) and floor frost protection bypass (<= 14°C).
  - Exposed via `peak_max_run_duration_min` telemetry attribute and companion diagnostics.
- **Wind Convective Heat Loss Amplification (`wind_sensor`)**:
  - Optional `wind_sensor` input integrating ambient wind speed into the 24h thermal energy quota.
  - Above calm conditions (15 km/h), applies +0.5%/km/h convective loss boost up to a strict +25% maximum ceiling.
  - Disabled by default (sensor unset, multiplier 1.0).
  - Exposed via `wind_factor` and `wind_speed` telemetry attributes.
- **Dynamic Calibration & Soft Adaptation of Slab Dead Time Theta (`auto_calibrate_dead_time`)**:
  - Automatically identifies experimental transport dead time by detecting the temperature slope reversal point upon heating cycles.
  - Computes rolling average `dead_time_measured_hours` via 90/10 exponential filter with sample counter.
  - Optional `auto_calibrate_dead_time: bool` (disabled by default) adjusting trajectory projection within a safe +/- 25% clamp of baseline configured theta.
  - Exposed via `effective_dead_time_hours`, `dead_time_measured_hours`, and `dead_time_samples_count`.

---

## [0.2.5] - 2026-11-09

### Added
- **Slow Drift Ambient Supervisor (Anti-Integral Windup)**:
  - Gentle, proportional trim (K_ambient = 0.15 / °C) applied directly to the 24h daily energy quota based on room setpoint error.
  - Strictly clamped between [0.80, 1.25] (-20% to +25%), eliminating persistent steady-state room offsets without integral accumulation, windup, or cycling.
  - Exposed via `ambient_trim_ratio` telemetry attribute and companion diagnostics.
- **Solar Irradiance Integration with Inviolable Morning Comfort Floor Guard**:
  - Optional `solar_sensor` configuration taking into account daytime solar irradiance (W/m² or illuminance).
  - **Inviolable Morning Wake-Up Comfort Guard**: Before 09:00 AM local time or during nighttime Off-Peak recharge, solar credit is strictly locked to 0.0 kWh, ensuring 100% full wake-up comfort and preventing under-heated morning floors based on afternoon solar forecasts.
  - Solar credit is immediately suspended if room ambient temperature drops below target setpoint (-0.3°C).
  - Strictly bounded to maximum 25% quota deduction (`solar_credit_kwh`), preventing midday overshoots from south-facing windows while preserving base heating needs.
- **Mode B Soft Self-Adaptation of Building Heat Loss (H = U * A)**:
  - Configurable `auto_calibrate_heat_loss: bool` option in UI Config Flow and Options Flow enabling automatic slow tuning of effective heat loss coefficient.
  - Activates only after at least 3 validated unheated night decay samples, strictly clamped within +/- 20% of baseline configured H.
  - Exposed via `effective_heat_loss_wk` and `auto_calibrate_heat_loss` attributes.

---

## [0.2.4] - 2026-11-09

### Fixed
- **FSM Deferred Shutdown on HVAC OFF**:
  - Resolved critical issue where requesting `HVACMode.OFF` while compressor was in `FSM_RUNNING_MIN_LOCK` caused premature loop exit, leaving the physical compressor running indefinitely.
  - Periodic control loop now maintains safe shutdown tracking until the 30-minute minimum runtime elapses, properly turning off the actuator and entering `FSM_WAITING_MIN_OFF`.
- **Enforce Daily Compressor Cycle Budget (`max_cycles_per_day`)**:
  - Applied Danfoss mechanical anti-fatigue constraint in `_async_start_heating_safe` (denies startup once `_cycles_today >= _max_cycles`), with safety override for floor frost protection.
- **Diagnostics Dump Field Alignment (`diagnostics.py`)**:
  - Re-aligned internal entity attribute names in diagnostics export (`_temp_derivative`, `_temp_projected`, `_energy_needed_kwh`, `_hours_needed_24h`, `_hours_run_today`, `_quota_blocked`, `_window_open`, `_cycles_today`), eliminating null values in "Download diagnostics".
- **Resilient Reboot FSM State & Counters Restoration**:
  - On Home Assistant restart during an active run cycle, safely transitions to `WAITING_MIN_OFF` to enforce mandatory refrigerant pressure equalization before allowing any restart.
  - Added datation stamp (`counters_date`) to daily cycle and run hour counters to prevent carrying over stale counters from previous days after overnight downtime.
- **Midnight Counters Reset in OFF Mode**:
  - Evaluated daily midnight counter reset prior to HVAC mode evaluation, ensuring cycles and operating hours reset cleanly even if the thermostat is turned OFF for days.

### Added
- **Modern Home Assistant Compliance**:
  - Added `ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF` in `supported_features` for full Home Assistant 2024.2+ compatibility.
  - Declared `_attr_min_temp = 16.0` and `_attr_max_temp = 26.0` properties restricting UI setpoint slider to floor heating operational ranges.
  - Migrated `iot_class` from `local_polling` to `local_push` in `manifest.json`.
  - Added `heater_required_unless_dry_run` validation check in Config Flow.
- **Defensive Error Handling & CI Concurrency**:
  - Wrapped physical switch service calls (`turn_on` / `turn_off`) in `try...except Exception` blocks to prevent unhandled service exceptions.
  - Added GitHub Actions concurrency controls and least-privilege read permissions in `validate.yaml`.

---

## [0.2.3] - 2026-11-09

### Added
- **Continuous-Discrete $\alpha$-$\beta$ State Observer (Kalata Optimal Kalman 1D)**:
  - Replaced rolling linear regression with a state observer ($T$, $\dot{T}$) modeling Zigbee sensor quantization noise ($R = \Delta^2 / 12$) and building slab acceleration limits ($q$).
  - Dynamically computes optimal $\alpha$ and $\beta$ gains using the Kalata formulation across variable event-driven update intervals $\Delta t$.
  - Completely eliminates high-frequency derivative noise and sawtooth oscillations in projected slab temperature ($T_{\text{projected}}$).
- **Ventilation & Post-Airing Thermal Damping**:
  - Automatically freezes slab projection derivative to $0.0\text{ °C/h}$ during active window opening / rapid room aeration, preventing false projection plunges.
  - Implements a 30-minute post-airing recovery window with bounded positive derivative to prevent false overshoot spikes when cold air rewarms against warm building envelope surfaces.

### Fixed
- **Startup Projection Spike Fix**:
  - Resolved startup artifact where `temp_projected_ahead` was initialized to hardcoded `19.0 °C` before first sensor reading, causing a vertical drop on Lovelace graphs.
  - Initialized to `None` with direct alignment to measured room ambient temperature on the first received sample.

### Changed
- **Codebase Internationalization & English Standardization**:
  - Standardized all Python module code, docstrings, internal comments, and unit test documentation across the entire integration repository to 100% English.

---

## [0.2.2] - 2026-11-08

### Added
- **Native Diagnostic Sensor Platform (`sensor.py`)**:
  - Automatically instantiates 7 companion diagnostic entities attached directly to the thermostat device card (`temp_projected_ahead`, `temp_derivative_hourly`, `model_error`, `energy_quota_24h_kwh`, `heating_hours_remaining_24h`, `heat_loss_measured_wk`, `fsm_state`).
  - Enables out-of-the-box long-term statistics and Lovelace graphing without requiring custom YAML template sensors.
  - Reactive state propagation with the master climate entity using Home Assistant core dispatcher (`async_dispatcher_send` / `async_dispatcher_connect`).
  - Full English and French entity localization in `strings.json` and `translations/`.
- **Thermodynamic Model Error Metric ($e_{\text{model}}$)**:
  - Continuously evaluates prediction accuracy: $e_{\text{model}}(t) = T_{\text{measured}}(t) - T_{\text{projected}}(t - \theta)$.
  - Uses linear interpolation across rolling projection history window.
  - Exposes `model_error` in `extra_state_attributes` and native diagnostics export with `RestoreEntity` state restoration.
  - Dedicated unit test suite (`tests/test_math.py`).

### Changed
- **Power Input Step Resolution**:
  - Relaxed heating power input step from 100 W to 10 W in Config Flow and Options Flow, allowing fine-grained entries like 3250 W.
- **Documentation & Localization**:
  - Full translation of the development roadmap (`TODO.md`) into technical English for HACS default repository compliance.
  - Reorganized and clarified off-peak tariff optimization vs future spot-market schedulers.

---

## [0.2.1] - 2026-11-08

### Fixed
- **Options Flow 500 Error Fix**:
  - Resolved `AttributeError: property 'config_entry' of 'OptionsFlowHandler' object has no setter` on Home Assistant 2024.4+ when accessing integration options via the gear icon ⚙️.
  - Implemented safe internal `_config_entry` encapsulation with fallback property accessor.

### Added
- **Native Diagnostics Platform (`diagnostics.py`)**:
  - Full support for Home Assistant's native "Download diagnostics" button (*Settings -> Devices & Services -> PWM Floor Heating Thermostat -> Download diagnostics*).
  - Generates a sanitized JSON export of entry data, options, live climate entity state, thermodynamic model attributes, Danfoss FSM state, and telemetry with sensitive tokens automatically redacted.
  - Dedicated unit tests (`tests/test_diagnostics.py`).
- **Standardized GitHub Issue Templates**:
  - Added structured `.github/ISSUE_TEMPLATE/bug_report.yml` prompting for HA version, integration version, heating architecture, diagnostics file attachment, and debug logs.
  - Added `.github/ISSUE_TEMPLATE/feature_request.yml`.
- **Documentation & Visual Setup Guide**:
  - Added step-by-step UI installation and configuration screenshots to `README.md`.
  - Added detailed Troubleshooting, Debug Logging (`logger:`), and Diagnostics export section.

---

## [0.2.0] - 2026-11-05

### Added
- **Native Home Assistant Config Flow (`config_flow.py`)**:
  - Full UI setup support: Add thermostats directly via *Settings -> Devices & Services -> Add Integration*.
  - Guided form validating required temperature sensors (`target_sensor`, `outdoor_sensor`), physical/virtual actuators (`heater`), off-peak tariff sensor, floor slab sensor, and core thermodynamic parameters ($H$, $P$, $\tau$, $\theta$).
  - Automatic predictable `unique_id` assignment preventing duplicate thermostat instances.
- **Dynamic Options Flow**:
  - Realtime parameter tuning without restarting Home Assistant (*Settings -> Devices & Services -> Configure*).
  - Instant toggle between *Shadow Mode (Simulation)* and *Active Physical Control* (`dry_run`).
  - Runtime calibration of building heat loss ($H$ in W/K), slab dead time ($\theta$), slab time constant ($\tau$), daily quota enforcement, open window detection, and floor temperature DTU limits.
  - Automatic entity reload with seamless state restoration via `RestoreEntity`.
- **Integration Device Registry**:
  - Exposes dedicated Home Assistant Device cards bound to `pwm_floor_heating_thermostat` (`Nitrogene` - `PWM Thermodynamic Underfloor Thermostat`).
- **Translations & Hassfest Compliance**:
  - Full localization in French (`translations/fr.json`) and English (`strings.json`, `translations/en.json`).
  - Comprehensive unit test suite (`tests/test_config_flow.py`) validating user flow, duplicate aborts, options updates, and platform delegation (35 automated unit tests passing).

---

## [0.1.6] - 2026-11-04

### Added
- **Native Home Assistant Presets (`comfort`, `eco`, `away`)**:
  - Integrated standard `ClimateEntityFeature.PRESET_MODE` with `comfort`, `eco`, and `away` modes.
  - Dedicated configurable setpoints: `eco_temp` (default: 17.0°C), `away_temp` (default: 15.0°C), and `comfort_temp` (default: target_temp).
  - One-click preset switching directly from Lovelace without losing the nominal comfort setpoint.
  - State restoration across Home Assistant reboots via `RestoreEntity`.
  - Extra state attributes: `comfort_temp`, `eco_temp`, `away_temp`.
- **Multi-Zone Coordination & Anti-Inrush Peak Staggering (`stagger_delay`)**:
  - Added `stagger_delay` (time period, default: 0s) to sequence compressor startups across multiple zones (e.g. 0s Salon, 5 min Chambre, 10 min Bureau).
  - Prevents massive electrical grid inrush current spikes and 13 kW simultaneous power surges when switching into cheap Off-Peak hours.
  - Exposes `stagger_delay_sec` in attributes with realtime countdown in `decision_reason`.

### Added
- **Open Window / Rapid Ventilation Detection**:
  - Added `window_detection` (boolean, default: true) and `window_detection_sensor` (`input_boolean` entity) for full UI toggle override from Lovelace.
  - Added `window_sensor` (`binary_sensor`) option for direct physical magnetic contact sensors.
  - Automatic drop detection: detects rapid temperature drops ($\ge 0.4^\circ\text{C}$ in $\le 15$ minutes or $dT/dt \le -1.5^\circ\text{C/h}$).
  - Heating suspension: immediately inhibits compressor start or safely winds down running cycle via Danfoss FSM without violating oil lubrication guards.
  - Auto-recovery: resumes regulation when temperature starts rising ($> +0.2^\circ\text{C/h}$) or after `window_timeout` (default: 30 minutes).
  - New telemetry attributes: `window_detection_active`, `window_open_detected`.
- **Passive Building Heat Loss Auto-Calibration (Mode A - Advisory Telemetry)**:
  - Continuously identifies the actual physical heat loss coefficient $U \cdot A$ ($W/K$) during relaxed passive night decay periods ($t_{\text{off}} \ge 2 \cdot \theta$, $\Delta T \ge 3^\circ\text{C}$, $dT/dt < -0.05^\circ\text{C/h}$, window closed).
  - Employs a robust outlier rejection filter and a slow 98/2 IIR exponential smoothing filter.
  - Persists learned value across Home Assistant reboots via `RestoreEntity`.
  - New telemetry attributes: `heat_loss_measured_wk` and `heat_loss_samples_count`.

### Added
- **Dynamic Daily Quota Enforcement (Anti-Peak Tariff Protection)**:
  - Added `enforce_daily_quota` (boolean, default: true) and `enforce_daily_quota_sensor` (`input_boolean` entity) configuration options.
  - Automatically inhibits unnecessary compressor cycles in Peak hours (Heures Pleines) once the 24-hour heat quota has been fulfilled during cheap Off-Peak hours.
  - Full UI override: toggle the switch directly from Lovelace dashboards (`maison.yaml`) without restarting Home Assistant.
  - Absolute comfort fallback: safety override triggers heating if ambient temperature unexpectedly drops more than 0.8°C below setpoint.
  - New telemetry attributes: `daily_quota_enforced`, `daily_quota_blocked`, `heating_hours_remaining_24h`.
  - Real-time continuous tracking of active running cycles in `heating_hours_done_today`.

---

## [0.1.3] - 2026-11-04

### Added
- **Automated GitHub Releases**: Fully automated GitHub Actions workflow (`.github/workflows/release.yaml`) automatically triggering, compiling and publishing official GitHub Releases upon any new `v*` tag.
- **Enhanced Documentation Badges**: Official vector logos for Open Source Initiative (MIT License), Home Assistant (HACS), and GitHub Actions status.

### Changed
- Converted all raw LaTeX mathematical formulas in `README.md` to universal standard Markdown and UTF-8 typography for clean rendering in the HACS in-app browser.

---

## [0.1.2] - 2026-11-04

### Added
- **Native `unique_id` Support**: Added official `unique_id` option to `PLATFORM_SCHEMA` and `PwmFloorHeatingThermostat` entity, allowing users to rename, configure and assign areas directly from the Home Assistant UI.

---

## [0.1.1] - 2026-11-04

### Added
- **Complete Brand Assets Pack**:
  - Light mode: `icon.png` (256x256) and `icon@2x.png` (512x512).
  - Dark mode: `dark_icon.png` (256x256) and `dark_icon@2x.png` (512x512).
  - Banners & Logos: `logo.png`, `logo@2x.png`, `dark_logo.png`, and `dark_logo@2x.png`.
- Full compliance with modern Home Assistant local branding specifications (`custom_components/<domain>/brand/`).

---

## [0.1.0] - 2026-11-03

### Initial Release
- **Predictive Thermodynamic Slab Engine**:
  - Pure dead-time ($\theta$) trajectory projection via linear regression on rolling ambient temperature.
  - Heat deficit calculation over 24-hour horizon based on building heat loss ($H$ in W/K) and outdoor forecast ($H_0 \rightarrow H+4$).
- **Inviolable Danfoss Compressor FSM**:
  - Guaranteed minimum ON duration (30 minutes) ensuring complete oil return to the crankcase.
  - Guaranteed minimum OFF duration (15 minutes) ensuring complete refrigerant pressure balance.
  - Daily cycle budget enforcement (max 6 cycles/day) protecting mechanical equipment from fatigue.
- **Shadow Mode (Digital Twin)**:
  - Zero-risk simulation (`dry_run: true`) running in parallel with existing PID thermostats.
  - Live comparison with physical switches via `observed_heater`.
  - Comprehensive telemetry attributes (`decision_reason`, `fsm_state`, `temp_projected_ahead`, `energy_quota_24h_kwh`).
- **Hydronic Floor & Water Loop Sensor Support**:
  - Optional `floor_temp_sensor` monitoring return water.
  - Anti-overshoot safety enforcing European standard DTU 65.14 (28°C max floor temperature).
  - Slab freeze protection (14°C min floor temperature).
- **Restart Resilience**:
  - Full state, timer, and cycle restoration via `RestoreEntity`.
