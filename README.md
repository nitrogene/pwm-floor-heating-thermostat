# PWM Floor Heating Thermostat for Home Assistant

[![HACS Default](https://img.shields.io/badge/HACS-Default-blue.svg?logo=homeassistant&logoColor=white)](https://github.com/hacs/default)
[![License](https://img.shields.io/github/license/nitrogene/pwm-floor-heating-thermostat)](https://github.com/nitrogene/pwm-floor-heating-thermostat/blob/main/LICENSE)
[![GitHub Release](https://img.shields.io/github/v/release/nitrogene/pwm-floor-heating-thermostat?logo=github&logoColor=white)](https://github.com/nitrogene/pwm-floor-heating-thermostat/releases)

A predictive, thermodynamic underfloor heating thermostat for Home Assistant, engineered specifically for high thermal inertia heavy slabs (*chape liquide / dalle béton*) and on/off (TOR / *Tout-Ou-Rien*) heating devices: geothermal heat pumps, hydronic manifolds with electrothermal wax actuators, and pellet boilers.

> [!NOTE]
> **Project status:** The current controller uses physical thermal models (`rc_2node` and `gamma_1d`), trajectory-based HC/HP scheduling, built-in Auto-Tune calibration, and a compressor safety FSM with persistent fault latching. The residual machine-learning and global multi-zone MPC items in the [Roadmap](#roadmap) are **future development goals**, not features of the current release.

---

## Targeted Heating Systems & Architectures

This integration is purpose-built to solve the acute regulation challenges of **heavy inertia floor heating** powered by **fixed-speed on/off (TOR) actuators**:

### 1. Direct-Expansion & Hydronic Geothermal Systems (Enalsa, Sofath, France Géothermie...)
* **Compressors**: Danfoss (Maneurop M26DX, MT series), Copeland Scroll, Tecumseh.
* **Mechanical & Refrigerant Constraints**:
  * **Mandatory Oil Return (>= 30 min ON)**: Unlike inverter heat pumps, fixed-speed scroll or hermetic reciprocating compressors eject lubrication oil into the refrigeration circuits during operation. In direct-expansion floor loops (hundreds of meters of copper tubing embedded in concrete), it takes **at least 20 to 30 minutes of continuous flow** for the oil to migrate back to the compressor crankcase. Stopping prematurely causes progressive oil starvation and catastrophic mechanical seizure.
  * **Pressure Equalization (>= 15 min OFF)**: After compressor shutdown, High Pressure (HP) and Low Pressure (BP) sides must fully balance before restarting. Starting against a residual differential pressure causes severe motor stall, capacitor degradation, or thermal breaker trips.
  * **Cycle Budget (<= 6 cycles/day)**: Eliminating mechanical fatigue by substituting erratic micro-starts with long, consolidated heat charges.

### 2. Heavy Screed Dalles & High Thermal Inertia
* Designed for 5 to 8 cm screeds (*chape fluide anhydrite, chape ciment, dalle béton armé*).
* Characterized by a **pure dead time of 2 to 3 hours** (theta) before heat reaches the room surface, and a **thermal dissipation time constant of 12 to 20 hours** (tau).

### 3. Hydronic Manifolds with Electrothermal Wax Actuators
* 230V or 24V Normally Closed (NC) / Normally Open (NO) thermal actuators on distribution manifolds.
* These actuators feature a slow wax-expansion response (3 to 5 minutes to fully open/close), which naturally pairs with this thermostat's slow-cycle PWM modulation (1 to 3 hours PWM periods).

---

## Why standard PID thermostats fail on heavy slabs

Standard PID thermostats (such as `smart_thermostat`) are ill-adapted for heavy underfloor heating:
1. **Dead Time (θ ≈ 2h to 3h)**: Heat takes hours to diffuse through the slab. During this time, the error persists, the integral term saturates (*integral windup*), forcing the heater to run too long and causing massive overshoots (+1.5°C to +2.5°C).
2. **Destructive Compressor Short-Cycling**: PID algorithms frequently oscillate around the setpoint, turning on/off compressors within minutes—severely damaging Danfoss compressors without guaranteed oil return and pressure equalization.
3. **No Tariff Optimization**: Conventional thermostats heat reactively whenever ambient temperature drops, missing the opportunity to store cheap calories in the slab during Off-Peak hours (*Heures Creuses*).

---

## Beyond the Heating Curve (*Loi d'Eau*): Predictive Time-Modulated Quotas

Traditional hydronic heating systems rely on a **Heating Curve (*Loi d'eau*)**, which calculates the supply water temperature dynamically from instantaneous outdoor temperature:
> `T_water_supply = T_setpoint + Slope * (T_setpoint - T_outdoor)`

### Why the classical Heating Curve fails on fixed-speed & heavy slab systems:
1. **Compressors cannot modulate flow temperature**: Fixed-speed scroll or hermetic reciprocating compressors (Danfoss, Copeland) run at **100% capacity or 0%**. In direct-expansion systems, condensing refrigerant enters the slab at a constant thermodynamic condensing temperature (~35°C to 40°C). Flow temperature modulation is physically impossible.
2. **Phase Lag & The Morning Cold Dip**: When a winter night freeze occurs at 04:00 AM, a reactive heating curve responds at 04:00 AM. But with a theta = 2.25 h dead time, heat only emerges into the living space around 06:30 or 07:00 AM—resulting in the infamous morning temperature drop.
3. **Blindness to Tariff Opportunities**: A heating curve forces heating whenever outdoor temperature is cold, regardless of peak electricity pricing.

### The Solution: 100% Trajectory-Driven Control & Pure Thermal Models (`v0.11.0`)
Instead of varying supply temperature or coupling the decision brain to a separate `kWh` energy-balance quota, **`pwm_floor_heating_thermostat` separates control into 4 clean blocks** where the active thermal model's predicted temperature trajectory `T(t)` is the **single source of truth**:
1. **Sensor Conditioning (`environment.py` / `climate.py`):** Detects open windows and post-airing recovery (`pre_airing_temp`), tracks the stale-sensor watchdog, and masks `room_temp = None` upstream when the ambient reading is polluted by cold airing drafts.
2. **Pure Thermal Model (`models/gamma_1d.py` | `models/rc_2node.py`):**
   * **2-Node RC Model (`rc_2node`, recommended):** Coupled Slab + Room state-space observer (Luenberger filter + 2nd-order Runge-Kutta trajectory projection) estimating live slab temperature (`slab_temp_est`), slab heat release ($P_{\text{slab}}$), and slow free gains (`free_gain_w`, 4h EMA of $P_{\text{residual}}$ decaying over 2h in projections), calibrated via built-in **Auto-Tune** (`OptionsFlow`) over `recorder` history.
   * **1D Gamma Model (`gamma_1d`, legacy):** Kalata $\alpha\text{-}\beta$ observer paired with a 2nd-order gamma slab diffusion kernel, pure heat balance $H(t) = \text{Slab}(t) - \text{Ext}(t)$, and optional online Mode A/B calibration (`supports_online_calibration = True`).
   * **Shadow Models:** Any model can run passively in parallel (`shadow_models`) to compare 24h `model_error_rms` and projected trajectories before switching `active_model`.
   * Models never inspect `window_open` or `in_post_airing_recovery`: when `room_temp` is `None`, they evolve open-loop without assimilating cold drafts, and `predict_trajectory()` always starts from the internal estimated state.
3. **Trajectory Decision Brain (`strategy.py`):** Compares simulated free-coast (`u = 0`) and heating (`u = pulse`) trajectories `T(t)` directly against `target_temp`, tariff windows, and thermal safety cutoffs — with zero `kWh` energy-balance inputs or blind cycle latches.
4. **Danfoss Compressor FSM (`compressor_fsm.py`):** Enforces incompressible mechanical protections (`30 min` min ON, `15 min` min OFF, stagger delay, daily cycle budget).

#### 3-Tier Weather Forecast Cascade (Mandatory `weather_entity` + `outdoor_sensor`)
1. **Tier 1 (`weather_api` — Primary):** Hourly weather forecast curve over the next 24h via `weather.get_forecasts(type="hourly")` (15-min cache, persisted across restarts).
2. **Tier 2 (`outdoor_persistence` — Local Fallback):** Rolling 24h local persistence profile from `outdoor_sensor` when the weather API is unavailable.
3. **Tier 3 (`kalata_derivative` — Degraded Fallback):** Observed passive cooling derivative $dT/dt$ from the observer when `outdoor_sensor` is also unavailable or stale.

#### Unified Off-Peak (HC) & Peak (HP) Regulation
* **Off-Peak (HC) Trajectory Scheduling:** Checks the free-coast trajectory over at least `max(remaining_HC, 1.5 * effective_dead_time)` so heat already in transit inside the slab is always seen. If free coast stays above `target_temp - rule_b_threshold` and reaches `target + off_peak_comfort_margin` (default **`+0.3°C`**), heating is skipped or stopped cleanly. Otherwise, a binary search over `predict_trajectory()` finds the latest start time before `t_hc_end` (`off_peak_deferred` → `off_peak_precharge`).
* **Peak (HP) Free-vs-Pulse Control:** Compares the forward free-coast trajectory (`u = 0`) against a minimum-duration pulse (`u = pulse`). Starts top-up cycles (`peak_max_run_duration`, default `45 min`) only when trajectory drop exceeds threshold, not near HC, and the pulse will not breach `target + hard_overshoot_margin`. Running cycles stop cleanly once the free-coast trajectory recovers above `target_temp` (subject to the Danfoss 30-min lock), preserving `-1.5°C` emergency and `-0.8°C` comfort safety overrides.
* **Post-Airing Recovery (`post_airing_recovery`):** Arms reliably on window closure (using `pre_airing_temp` frozen at window opening), masks `room_temp = None` to the model, blocks pessimistic `projected_error` startups during stabilization, and emits its own diagnostic decision state until early rebound or timeout.
* **Optional Weekly Schedule (`schedule_entity`) & `auto` Preset (`v0.12.0`):** Bind a native Home Assistant `schedule.*` helper in *OptionsFlow → Strategy & Consignes* to enable the dynamic `auto` preset (`["auto", "comfort", "eco", "away"]`). `strategy.py` evaluates trajectories against the future `T_target(t)` curve (`on` = `comfort_temp`, `off` = `eco_temp`, optional YAML `data.preset` / `data.temperature` supported). Manual preset/dial changes override cleanly without overwriting `comfort_temp`; selecting `auto` resumes immediately.

#### Zero-Impact Home Assistant Restart Persistence
All time-stamped model state is persisted in Home Assistant's `Store` (`.storage/pwm_floor_heating.<unique_id>`) and flushed on `EVENT_HOMEASSISTANT_STOP`: Danfoss FSM locks (`30 min` ON / `15 min` OFF), timestamped slab diffusion pulses, rolling 24h `outdoor_sensor` history, cached hourly weather curve, observer state, and open-window / post-airing recovery windows (`_window_recovery_until`). Elapsed downtime is accurately subtracted on boot.

#### Thermodynamic Model Parameters & Calculated Quantities (`v0.10.0`)

##### 1. Input Parameters (Configured per Zone)
| Parameter | Unit | Role | Typical Values / Source |
| :--- | :---: | :--- | :--- |
| `power_watts` ($P_{\text{comp}}$) | **W** | Useful thermal power delivered to the slab when the compressor is running | Heat pump thermal output ($\text{elec} \times \text{COP}$) / loop share |
| `heat_loss_wk` ($H_0$) | **W/K** | Baseline envelope heat-loss coefficient toward outdoors | Initial reference (Mode A/B applies to `gamma_1d` only; `rc_2node` uses Auto-Tune) |
| `thermal_capacity_kwh_k` ($C_{\text{eff}}$) | **kWh/K** | Decoupled zone thermal capacity (slab + walls + air) | e.g. `~8.5 kWh/K` (living room), `~3.5 kWh/K` (bedroom), `~2.5 kWh/K` (office); overridden by $C_{\text{room}} + C_{\text{slab}}$ under `rc_2node` |
| `dead_time_hours` ($\theta_0$) | **h** | Initial slab transport dead-time delay / `rc_2node` lookahead horizon | e.g. `1.5–2.25 h` (Mode B applies to `gamma_1d` only) |

##### 2. Calculated & Auto-Calibrated Quantities
| Quantity | Unit | Role | Formula |
| :--- | :---: | :--- | :--- |
| $H_{\text{eff}}$ (`effective_heat_loss_wk`) | **W/K** | Active heat-loss coefficient used across the model | Mode A 24h balance: $\frac{(E_{\text{inj}} - C_{\text{eff}} \cdot \Delta T_{\text{room}}) \times 1000}{\Delta t \cdot \overline{\Delta T}}$ |
| $\theta_{\text{eff}}$ (`effective_dead_time_hours`) | **h** | Measured slab transport dead time to slope inflection | Measured at `dT/dt >= +0.05 °C/h` after $\ge 2\,\theta$ rest, clamped to $\pm 25\%$ of $\theta_0$ |
| $\tau_{\text{diff}}$ | **h** | Slab diffusion time constant (gamma order-2 kernel) | $\tau_{\text{diff}} = 0.7 \cdot \theta_{\text{eff}}$ (initial transport delay $t_0 = 0.3 \cdot \theta_{\text{eff}}$) |
| $P_{\text{slab}}(t)$ (`slab_power_w`) | **W** | Smoothed instantaneous thermal power released by the slab | $\sum_{\text{pulses}} E_i \cdot \frac{u_i}{\tau_{\text{diff}}^2} e^{-u_i/\tau_{\text{diff}}} \times 1000$ ($u_i = \text{age}_i - t_0 \ge 0$) |
| $P_{\text{ext}}(t)$ (`heat_loss_power_w`) | **W** | Instantaneous envelope heat loss toward outdoors | $H_{\text{eff}} \cdot \max(0,\; T_{\text{filtered}} - T_{\text{ext}})$ |
| $P_{\text{residual}}(t)$ (`residual_power_w`) | **W** | Unmodeled gains / deviations (solar, cooking, occupants…) | $(C_{\text{eff}} \cdot \frac{dT}{dt} \cdot 1000) - (P_{\text{slab}}(t) - P_{\text{ext}}(t))$ |
| $E_{\text{slab}}(t \to t+\theta_{\text{eff}})$ | **kWh** | Slab energy released over the prediction horizon $\theta_{\text{eff}}$ | Exact analytical CDF integral of $P_{\text{slab}}$ over $[t,\, t+\theta_{\text{eff}}]$ |
| $E_{\text{ext}}(t \to t+\theta_{\text{eff}})$ | **kWh** | Outdoor heat loss over the prediction horizon $\theta_{\text{eff}}$ | $\frac{P_{\text{ext}}(t)}{1000} \cdot \theta_{\text{eff}}$ |
| $T_{\text{proj}}(t)$ (`temp_projected_ahead`) | **°C** | Projected room temperature at $t + \theta_{\text{eff}}$ | $T_{\text{filtered}}(t) + \frac{E_{\text{slab}}(t \to t+\theta_{\text{eff}}) - E_{\text{ext}}(t \to t+\theta_{\text{eff}})}{C_{\text{eff}}}$ |
| $T_{\text{pred\_now}}(t)$ (`temp_predicted_for_now`) | **°C** | Lagged prediction made at $t - \theta_{\text{eff}}$ for now | Interpolated $T_{\text{proj}}(t - \theta_{\text{eff}})$ |
| `model_error` | **°C** | Live prediction error | $T_{\text{measured}}(t) - T_{\text{pred\_now}}(t)$ |

#### Companion Diagnostic Sensors (`12` entities)
| Sensor Key | Unit / Type | Description |
| :--- | :--- | :--- |
| `temp_projected_ahead` | °C | Projected room temperature at $t + \theta_{\text{eff}}$ via active model (`rc_2node` RK2 or `gamma_1d` heat balance) |
| `slab_temp_est` | °C | Estimated slab temperature (climate attribute, when `rc_2node` is active) |
| `free_gain_w` | W | Slow 4h EMA of unmodeled free gains from $P_{\text{residual}}$ (climate attribute, when `rc_2node` is active) |
| `temp_predicted_for_now` | °C | Lagged prediction $T_{\text{projected}}(t - \theta_{\text{eff}})$ for direct superposition with actual temperature |
| `temp_derivative_hourly` | °C/h | Smoothed hourly temperature slope |
| `model_error` / `model_error_rms` | °C | Live prediction error and 24h passive-cooling RMS |
| `slab_power_w` | W | Instantaneous thermal power currently released by the slab ($P_{\text{slab}}$) |
| `heat_loss_power_w` | W | Instantaneous envelope heat loss ($P_{\text{ext}}$) |
| `residual_power_w` | W | Unexplained thermal power ($P_{\text{residual}} = C_{\text{eff}} \cdot dT/dt - (P_{\text{slab}} - P_{\text{ext}})$) |
| `heat_loss_measured_wk` | W/K | Empirically measured heat loss $H$ (Mode A 24h energy balance) |
| `fsm_state` | enum | Compressor state (`idle`, `running_min_lock`, `running_normal`, `waiting_min_off`) |
| `next_transition_time` | timestamp | Predicted next turn-on or turn-off timestamp |
| `decision` | enum | Translated decision reason (`off_peak_precharge`, `off_peak_deferred`, `energy_balance_satisfied`, `anticipated_drop`, `post_airing_recovery`, `thermal_runaway`, `actuator_fault`, etc.) |
| `fault_latched` | attribute | Active latched safety fault (`thermal_runaway` or `actuator_fault`), blocking restarts until manually acknowledged via **`OFF` → `HEAT`** |

#### Migration Notes
* **`v0.10.x` → `v0.11.0`:** Diagnostic sensors and attributes `forecast_energy_need_24h_kwh`, `slab_energy_in_transit_kwh`, and `planned_heating_hours` have been removed. Remove those rows from Lovelace dashboards if present. No ConfigFlow or YAML reconfiguration is required.
* **`v0.3.x` → `v0.4.0`:** `weather_entity` is required alongside `outdoor_sensor` in ConfigFlow / OptionsFlow, and legacy midnight quota options were removed.

---

## Key Features

- 🏗️ **Thermodynamic Slab Model**: Predicts the daily heat deficit based on outdoor temperature (current and forecast) and room heat loss ($H$ in W/K, configurable down to 1.0 W/K with 0.1 W/K granularity).
- 🧠 **Mode B Two-Stage Self-Adaptation**: Unifies three heat loss representations:
  - **Baseline / Initial $H$**: Configured reference value used at startup.
  - **Measured $U \cdot A$ (Mode A)**: Empirically estimated from unheated night decay slopes.
  - **Effective $H_{\text{eff}}$**: Injected into the daily energy quota equation. Automatically shifts from a $\pm 20\%$ safety clamp (initial ramp-up $3 \le N < N_{\text{confidence}}$) to **direct unconstrained application** ($N \ge N_{\text{confidence}}$, configurable default: 10 samples), letting real-world physics prevail.
- ⏱️ **Predictive Dead-Time Anticipation**: Projects the slab's internal thermal wave to prevent cold morning drops without overshooting.
- 🛡️ **Compressor Safety Guard & Persistent Fault Latch**: Built-in, non-bypassable FSM:
  - Configurable minimum ON duration (e.g. 30 minutes for oil return), minimum OFF duration (e.g. 15 minutes for pressure equalization), and daily cycle budget (e.g. 6 cycles/day) — always verify against your compressor manufacturer's documentation.
  - External or early relay cutoffs always enforce `waiting_min_off` without rolling back the cycle count, and latch `actuator_fault` after 3 consecutive early cutoffs.
  - Severe faults (`thermal_runaway`, `actuator_fault`) are persisted across restarts and require manual acknowledgement (**switch thermostat `OFF`, then back to `HEAT`**) before heating can resume.
  - Disabling or removing the integration turns off an active relay to prevent leaving the heater stuck ON, while options reloads and Home Assistant restarts preserve running cycles to honor minimum runtime locks.
- ⚡ **Dynamic Off-Peak (*Heures Creuses*) Scheduling**: Prioritizes running long charging cycles when electricity is cheapest (Linky TIC / dynamic sensor integration).
- 👻 **Shadow Mode / Digital Twin (Dry-Run)**: Run in parallel with an existing legacy thermostat without actuating physical relays to compare theoretical decisions against real curves before live switchover.
- 🔍 **AI Auto-Tuning & Telemetry**: Exposes model error e_model, trajectory projections, energy quota, passive cooling rates, and FSM diagnostics for automated calibration via AI agents or analytics.
- 🔄 **Restart-Resilient**: Inherits `RestoreEntity`—restores running state, elapsed timers, and cycle counts after Home Assistant reboots.

---

## Installation

### Via HACS (Recommended)

As an official integration included in the HACS default catalog:

1. Open **HACS** in your Home Assistant instance.
2. Search for **PWM Floor Heating Thermostat** under the **Integrations** tab.
3. Click **Download**, then restart Home Assistant.

![HACS Download](images/marketplace_install.png)

> *Optional fallback:* If not yet indexed in your local HACS cache, click the three dots ⋮ in the top right corner -> **Custom repositories** -> add `https://github.com/nitrogene/pwm-floor-heating-thermostat` as an **Integration**.

### Manual Installation

Copy all files into `<home_assistant_config>/custom_components/pwm_floor_heating_thermostat/` and restart Home Assistant.

---

## Configuration via User Interface (Config Flow)

Setting up your thermostat is fully supported directly in the Home Assistant UI without writing any YAML:

1. Navigate to **Settings** -> **Devices & Services** -> **Add Integration**.
2. Search for **PWM Floor Heating Thermostat**.
3. **Step 1 - Entity Mapping:** Name your thermostat and select your ambient sensor, outdoor sensor (or forecast sensor), heating actuator relay, and optional off-peak tariff sensor:

| Initial Selection | Filled Form |
| :---: | :---: |
| ![Config Flow Step 1](images/config_flow_step1.png) | ![Config Flow Filled Step 1](images/config_flow_filled_step1.png) |

4. **Step 2 - Thermodynamic Parameters:** Enter the baseline / initial heat loss coefficient $H$ (range: 1.0 to 300.0 W/K, step: 0.1 W/K), heating output $P$, slab time constant $\tau$, and dead time $\theta$:

| Parameters Form | Configured Parameters |
| :---: | :---: |
| ![Config Flow Parameters](images/config_flow_parameters.png) | ![Config Flow Parameters Filled](images/config_flow_parameters_filled.png) |

5. **Step 3 - Device Registry:** Assign the thermostat to an area. A dedicated Home Assistant device card and climate entity are instantly created:

| Device Registration | Device Card Overview |
| :---: | :---: |
| ![Device Registration](images/device_registry_success.png) | ![Device Card](images/device_card.png) |

![Integration Hub](images/integration_hub.png)

---

## Dynamic Options Flow (Runtime Tuning)

You can recalibrate any thermodynamic parameter or toggle between **Shadow Mode** and **Live Physical Control** at any time without restarting Home Assistant:
- Navigate to **Settings** -> **Devices & Services** -> **PWM Floor Heating Thermostat** -> click the **Configure** (gear icon ⚙️) button.

| Options Flow - General & Presets | Options Flow - Slab & Staggering |
| :---: | :---: |
| ![Options Flow Top](images/options_flow_step1.png) | ![Options Flow Bottom](images/options_flow_step2.png) |

---

## YAML Configuration Examples (Alternative)

### 1. Geothermal Heat Pump (Direct Expansion / TOR Compressors)

```yaml
climate:
  - platform: pwm_floor_heating_thermostat
    name: "Living Room Geothermal"
    heater: switch.living_room_compressor_relay
    target_sensor: sensor.living_room_temperature
    outdoor_sensor: sensor.outdoor_temperature_forecast
    weather_entity: weather.home
    off_peak_sensor: binary_sensor.off_peak_electricity_tariff # Optional: French Linky TIC or energy tariff
    off_peak_comfort_margin: 0.3                               # Max °C above target during Off-Peak charging
    
    # Building thermal characteristics
    heat_loss_wk: 60.0          # Thermal loss rate (W/K)
    power_watts: 6500.0         # Useful heat output (W) - e.g. 2x Danfoss M26DX
    thermal_capacity_kwh_k: 4.0 # Decoupled zone thermal capacity C_eff (0.5–30.0 kWh/K)
    dead_time_hours: 2.25       # Dead time for heat wave diffusion (hours)
    
    # Mechanical compressor protections (Danfoss specifications)
    min_cycle_duration: "00:30:00"      # Minimum ON time (30 min for oil return)
    min_off_cycle_duration: "00:15:00"  # Minimum OFF time (15 min for pressure balance)
    max_cycles_per_day: 6
    
    # Setpoints
    target_temp: 19.0
    min_temp: 16.0
    max_temp: 26.0
```

### 2. Hydronic Floor Heating (Manifold / Wax Actuators)

For hydronic manifold systems with wax actuators:

```yaml
climate:
  - platform: pwm_floor_heating_thermostat
    name: "Kitchen Hydronic Floor"
    heater: switch.kitchen_underfloor_actuator
    target_sensor: sensor.kitchen_ambient_temperature
    outdoor_sensor: sensor.outdoor_temperature
    off_peak_sensor: binary_sensor.off_peak_electricity_tariff
    
    # Shorter cycles adapted for manifold wax actuators
    min_cycle_duration: "00:15:00"
    min_off_cycle_duration: "00:10:00"
    heat_loss_wk: 45.0
    power_watts: 3200.0
    dead_time_hours: 1.5
```

### 3. Shadow / Simulation Mode (Dry-Run in parallel with existing PID)

Run safely alongside an existing PID or manual thermostat. The model will calculate everything, record state, and report why and when it would have started heating—**without triggering the physical switch**:

```yaml
climate:
  - platform: pwm_floor_heating_thermostat
    name: "Living Room Simulation Shadow"
    target_sensor: sensor.living_room_temperature
    outdoor_sensor: sensor.outdoor_temperature_forecast
    weather_entity: weather.home
    off_peak_sensor: binary_sensor.off_peak_electricity_tariff
    off_peak_end_entity: input_datetime.off_peak_end          # Optional: end of Off-Peak window for end-of-HC scheduling
    off_peak_comfort_margin: 0.3                              # Max °C above target during Off-Peak charging
    
    # Shadow mode configuration
    dry_run: true                                          # Disables physical relay switching!
    heater: input_boolean.living_room_simulated_relay      # Optional: virtual helper to visualize simulated state
    observed_heater: switch.living_room_compressor_relay   # Observe what the existing PID is currently doing
    
    heat_loss_wk: 60.0
    power_watts: 6500.0
    thermal_capacity_kwh_k: 4.0
    dead_time_hours: 2.25
    
    # Open Window / Rapid Ventilation Detection
    window_detection: true                                 # Inhibit heating during rapid temperature drops or open window
    window_detection_sensor: input_boolean.window_detection_living_room # Optional: toggle switch in Lovelace UI
    # window_sensor: binary_sensor.living_room_window_contact # Optional: physical magnetic contact sensor
    window_drop_threshold: 0.4                             # °C drop over 15 min to trigger suspension
    window_timeout: "00:30:00"                             # Auto-resume timeout
    
    # Presets & Multi-Zone Staggering
    eco_temp: 17.0                                         # Preset Eco setpoint
    away_temp: 15.0                                        # Preset Away setpoint (extended absence)
    stagger_delay: "00:00:00"                              # Startup delay to stagger multiple zones (e.g. "00:05:00")
```

> [!NOTE]
> **French Linky TIC users:** For backward compatibility, `heures_creuses_sensor` can be used as a direct alias for `off_peak_sensor` (e.g. `heures_creuses_sensor: binary_sensor.heures_creuses_nuit`).

---

## Troubleshooting & Diagnostics

### 1. Enabling Debug Logs

To view detailed cycle scheduling decisions, thermodynamic calculations, and FSM transitions, enable debug logging in your Home Assistant `configuration.yaml`:

```yaml
logger:
  default: info
  logs:
    custom_components.pwm_floor_heating_thermostat: debug
```

After updating `configuration.yaml`, reload the logger configuration or restart Home Assistant.

### 2. Downloading Diagnostics (Sanitized)

If you encounter unexpected regulation behavior or wish to share your model state for assistance:
1. Navigate to **Settings** -> **Devices & Services** -> **PWM Floor Heating Thermostat**.
2. Click on your thermostat device (or the three dots next to the entry) and select **Download diagnostics**.
3. Home Assistant will export a sanitized JSON file containing entry configuration, live model attributes, Danfoss FSM timers, and telemetry metrics (all passwords, tokens, and sensitive keys are automatically redacted).

![Download Diagnostics Button](images/device_diagnostics_button.png)

Sample sanitized export preview:
![Diagnostics Export Preview](images/diagnostics_json_preview.png)

### 3. Filing an Issue

If you find a bug or have a feature request:
- Open an issue on GitHub: [Submit an Issue](https://github.com/nitrogene/pwm-floor-heating-thermostat/issues/new/choose).
- Use the **Bug Report** template and attach your sanitized `diagnostics.json` along with relevant debug log extracts.

---

## Development & Testing

Contributions and reproducible bug reports are welcome. Run the lint and test suite locally before submitting changes:

```bash
ruff check custom_components/ tests/
pytest -q
```

Passing unit tests do not replace commissioning and validation in **dry-run / shadow mode** on the actual heating installation.

---

## Roadmap

The items below describe **planned directions** rather than features of the current release. The physical thermal model and hardware safety FSM will remain the baseline and fallback layer.

1. **Out-of-Sample Calibration Validation:** Chronological train/validation splits for Auto-Tune, reporting out-of-sample RMSE and model confidence.
2. **Bounded Adaptive Residual Learning:** Lightweight model (e.g., scikit-learn / LightGBM) learning systematic residuals (solar gains, occupancy patterns) on top of the physical RC model, automatically bounded and disabled when inputs are degraded.
3. **Global Multi-Zone Coordination:** Coordinated demand estimation, compressor start scheduling, and zone prioritization across shared heat-pump equipment.
4. **Finite-Horizon MPC & Staged Rollout:** Cost-based optimization (comfort, tariff, switching wear) under hard equipment constraints, validated through *offline replay → shadow mode → supervised activation*.

---

## Safety Notes & Hardware Watchdog

> [!CAUTION]
> This integration can influence mains-voltage equipment and fixed-speed compressors. **Software protection alone is never a substitute for hardware safety.**

- **Verify equipment limits:** Example values (`30 min` min ON, `15 min` min OFF, `6 cycles/day`) are illustrative, not universal specifications. Always verify timings and start limits against your exact compressor and heat-pump manufacturer's documentation.
- **Preserve factory protections:** Never bypass factory electrical, refrigerant, high/low-pressure, or thermal safety controls. Have wiring, contactors, and protection devices designed and checked by a qualified professional.
- **Configure a hardware auto-off watchdog:** If Home Assistant crashes, loses power, or disconnects from the network while heating, software cannot turn the relay off. Configure an independent hardware auto-off timer on the relay itself (e.g. Shelly / Zigbee relay auto-off slightly above `max_continuous_run_minutes`) as defense-in-depth.
- **Commission in dry-run mode first:** Validate trajectories, schedules, and off-peak windows with `dry_run: true` before connecting physical actuator control.

---

## License

MIT License - Copyright (c) 2026 Nitrogene.
