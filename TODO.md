# Development Roadmap & Technical Specifications (TODO.md)

This document tracks all **pending tasks, bug fixes, algorithmic improvements, and technical milestones** for the **PWM Floor Heating Thermostat** (`pwm_floor_heating_thermostat`) integration.
All items are strictly ordered from **most critical to least critical**.

---

## Completed Archive

- [x] **[v0.10.0 | M-13 .. M-16]** Trajectory-based MPC in `strategy.py` (`predict_trajectory_fn`), `supports_online_calibration` ownership on `ThermalModelBase`, active model `effective_capacity_kwh_k` in `StrategyContext`, and `Rc2NodeModel` slow free-gain observer (`_free_gain_w`).

- [x] **[v0.9.1]** Unified `_c_slab_kwh_k` and `_c_room_kwh_k` in `Rc2NodeModel` across `_build_snapshot()` and `estimate_energy_need_kwh()`, plus `outdoor_forecast_hourly` fallback and `_slab_power_w = None` startup fix.
- [x] **[v0.9.0]** Strict separation of responsibilities across `ThermalModelBase`, `climate.py`, and `sensor.py` (polymorphic `self._active_model` + `slab_temp_est` exposure).
- [x] **[v0.7.0 – v0.8.5]** Pluggable `Rc2NodeModel` (2-node Slab + Room Luenberger observer), parallel `shadow_models` sensors, and `OptionsFlow` Auto-Tuner (`models/tuner.py`) with physical regularization (`tuning_penalty`).
- [x] **[v0.4.3 – v0.6.x | M-07 .. M-11]** Peak-hour cycle latch, non-circular 24h Mode A energy balance, pure heat-balance projection + `P_slab`/`P_ext`/`P_residual` sensors, and `room_tau_hours` (`1–120 h`).
