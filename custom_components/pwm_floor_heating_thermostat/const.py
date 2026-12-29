"""Constants for the PWM Floor Heating Thermostat integration."""

from datetime import timedelta

INTEGRATION_VERSION = "0.15.0"


def get_integration_version() -> str:
    """Return the static integration version without blocking file I/O at import time."""
    return INTEGRATION_VERSION

DOMAIN = "pwm_floor_heating_thermostat"

# Entity configuration
CONF_HEATER = "heater"
CONF_TARGET_SENSOR = "target_sensor"
CONF_OUTDOOR_SENSOR = "outdoor_sensor"
CONF_OFF_PEAK_SENSOR = "off_peak_sensor"
CONF_OFF_PEAK_START_ENTITY = "off_peak_start_entity"
CONF_OFF_PEAK_END_ENTITY = "off_peak_end_entity"
CONF_OFF_PEAK_DURATION_HOURS = "off_peak_duration_hours"
DEFAULT_OFF_PEAK_DURATION_HOURS = 8.0
CONF_OFF_PEAK_COMFORT_MARGIN = "off_peak_comfort_margin"
DEFAULT_OFF_PEAK_COMFORT_MARGIN = 0.3
CONF_HEURES_CREUSES_SENSOR = "heures_creuses_sensor"  # Alias for backward compatibility

# Simulation / Shadow mode
CONF_DRY_RUN = "dry_run"
CONF_OBSERVED_HEATER = "observed_heater"

# Thermodynamic model physical parameters
CONF_HEAT_LOSS = "heat_loss_wk"          # Overall room heat loss coefficient (W/K)
CONF_POWER_WATTS = "power_watts"        # Heat pump thermal output power (W)
CONF_THERMAL_CAPACITY = "thermal_capacity_kwh_k"  # Decoupled zone thermal capacity C_eff (kWh/K)
CONF_DEAD_TIME = "dead_time_hours"      # Pure slab transport dead time (hours)
CONF_AUTO_CALIBRATE_HEAT_LOSS = "auto_calibrate_heat_loss"  # Mode B soft self-adaptation of heat loss
DEFAULT_AUTO_CALIBRATE_HEAT_LOSS = False
CONF_HEAT_LOSS_CONFIDENCE_SAMPLES = "heat_loss_confidence_samples"  # Min samples count for unconstrained direct application
DEFAULT_HEAT_LOSS_CONFIDENCE_SAMPLES = 10  # Samples count above which measured heat loss is applied unconstrained
MIN_HEAT_LOSS_WK = 0.5  # Physical lower bound for heat loss coefficient (W/K)
MAX_HEAT_LOSS_WK = 500.0  # Physical upper bound for heat loss coefficient (W/K)
HEAT_LOSS_SAMPLE_EMA_WEIGHT = 0.05  # EMA weight for Mode A samples (highly autocorrelated rolling windows)
MIN_HEAT_LOSS_RATIO = 0.50  # Minimum ratio (50% of configured baseline H) allowed for auto-calibration
CONF_AUTO_CALIBRATE_DEAD_TIME = "auto_calibrate_dead_time"  # Soft self-adaptation of dead time theta
DEFAULT_AUTO_CALIBRATE_DEAD_TIME = False
CONF_KALATA_PROCESS_NOISE = "kalata_process_noise"  # Continuous Kalata process acceleration noise (q_proc)
DEFAULT_KALATA_PROCESS_NOISE = 0.001  # Default 0.001 (°C/h)²/h for high-inertia underfloor slabs
CONF_OUTDOOR_PRECHARGE_MAX_TEMP = "outdoor_precharge_max_temp"  # Max outdoor temp for off-peak precharge
DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP = 12.0  # °C
CONF_COMFORT_SAFETY_DEFICIT = "comfort_safety_deficit"  # Room deficit overriding peak-hour quota
DEFAULT_COMFORT_SAFETY_DEFICIT = 0.8  # °C
CONF_RULE_B_MIN_THRESHOLD = "rule_b_min_threshold"  # Minimum threshold for Rule B anticipated drop trigger
DEFAULT_RULE_B_MIN_THRESHOLD = 0.25  # °C
MAX_RULE_B_THRESHOLD = 0.60  # Maximum ceiling (°C) for Rule B anticipation threshold

# Weather forecast entity
CONF_WEATHER_ENTITY = "weather_entity"
WEATHER_FORECAST_CACHE_TTL_SECONDS = 900  # 15 minutes cache for weather.get_forecasts

# Compressor mechanical safeties (Danfoss)
CONF_MIN_CYCLE_DURATION = "min_cycle_duration"
CONF_MIN_OFF_CYCLE_DURATION = "min_off_cycle_duration"
CONF_MAX_CYCLES_PER_DAY = "max_cycles_per_day"
CONF_PEAK_MAX_RUN_DURATION = "peak_max_run_duration"  # Adaptive PWM modulation: max continuous run in peak hours

# Predictive energy-balance demand curve tiers
DEMAND_CURVE_TIER_WEATHER_API = "weather_api"
DEMAND_CURVE_TIER_OUTDOOR_PERSISTENCE = "outdoor_persistence"
DEMAND_CURVE_TIER_KALATA_DERIVATIVE = "kalata_derivative"

# Predictive energy-balance telemetry attributes
ATTR_DEMAND_CURVE_TIER = "demand_curve_tier"
ATTR_OFF_PEAK_COMFORT_MARGIN = "off_peak_comfort_margin"
MIN_EFFECTIVE_THERMAL_CAPACITY_KWH_K = 0.5  # Minimum effective room+slab thermal capacity (kWh/K)

# Open window / ventilation detection
CONF_SCHEDULE_ENTITY = "schedule_entity"
PRESET_AUTO = "auto"
ATTR_SCHEDULE_ENTITY = "schedule_entity"
ATTR_NEXT_SCHEDULE_CHANGE = "next_schedule_change"
ATTR_NEXT_SCHEDULE_TEMP = "next_schedule_temp"

CONF_WINDOW_DETECTION = "window_detection"
CONF_WINDOW_DETECTION_SENSOR = "window_detection_sensor"
CONF_WINDOW_SENSOR = "window_sensor"
CONF_WINDOW_DROP_THRESHOLD = "window_drop_threshold"
CONF_WINDOW_TIMEOUT = "window_timeout"
CONF_POST_AIRING_RECOVERY_MINUTES = "post_airing_recovery_minutes"
CONF_POST_AIRING_RECOVERY_TOLERANCE = "post_airing_recovery_tolerance"

DEFAULT_WINDOW_DETECTION = True
DEFAULT_WINDOW_DROP_THRESHOLD = 0.4  # Drop of 0.4°C in <= 15 min
DEFAULT_WINDOW_TIMEOUT = timedelta(minutes=30)
DEFAULT_POST_AIRING_RECOVERY_MINUTES = 45
DEFAULT_POST_AIRING_RECOVERY_TOLERANCE = 0.2

# Temperature presets (Comfort, Eco, Away)
CONF_ECO_TEMP = "eco_temp"
CONF_AWAY_TEMP = "away_temp"
CONF_COMFORT_TEMP = "comfort_temp"

DEFAULT_ECO_TEMP = 17.0
DEFAULT_AWAY_TEMP = 15.0

# Multi-Zone coordination & inrush staggering
MULTI_ZONE_STARTUP_COOLDOWN_SECONDS = 300  # 5 min global inter-compressor startup cooldown
CONF_STAGGER_DELAY = "stagger_delay"  # Deprecated: kept for config backward compatibility
DEFAULT_STAGGER_DELAY = timedelta(seconds=0)

# Default values
DEFAULT_NAME = "PWM Floor Heating Thermostat"
DEFAULT_TARGET_TEMP = 19.0
DEFAULT_MIN_TEMP = 16.0
DEFAULT_MAX_TEMP = 26.0
DEFAULT_DRY_RUN = False

DEFAULT_HEAT_LOSS = 60.0               # ~60 W/K for an average living room
DEFAULT_POWER_WATTS = 6500.0           # 2x Danfoss M26DX compressors (~6.5 kW th)
DEFAULT_THERMAL_CAPACITY_KWH_K = 4.0   # ~4.0 kWh/K effective room+slab thermal capacity
DEFAULT_DEAD_TIME_HOURS = 2.25         # ~2h15 slab dead time

DEFAULT_MIN_CYCLE = timedelta(minutes=30)
DEFAULT_MIN_OFF = timedelta(minutes=15)
DEFAULT_PEAK_MAX_RUN_DURATION = timedelta(minutes=45)
DEFAULT_MAX_CYCLES = 6

# Finite State Machine (FSM) states
FSM_IDLE = "idle"
FSM_RUNNING_MIN_LOCK = "running_min_lock"        # Heating active, locked for Danfoss 30 min minimum runtime
FSM_RUNNING_NORMAL = "running_normal"            # Heating active, beyond 30 min minimum runtime
FSM_WAITING_MIN_OFF = "waiting_min_off"          # Heating stopped, locked for 15 min pressure equalization

# Thermodynamic operational thresholds & constants
OUTDOOR_PRECHARGE_MAX_TEMP = 12.0               # Outdoor cutoff above which off-peak precharge is inhibited (°C)
COMFORT_SAFETY_DEFICIT_OVERRIDE = 0.8           # Room deficit below target that overrides peak-hour quota block (°C)
WINDOW_DERIVATIVE_THRESHOLD = -1.5              # Negative hourly derivative threshold for rapid ventilation (°C/h)
POST_AIRING_RECOVERY_MINUTES = DEFAULT_POST_AIRING_RECOVERY_MINUTES  # Backward-compatible alias
POST_AIRING_MAX_DERIVATIVE = 0.05               # Max allowed positive derivative during post-airing recovery (°C/h)

PEAK_DIFFUSION_PAUSE_MAX_MINUTES = 60  # Max automatic diffusion pause after peak_cycle_cap (min)
ATTR_COUNTERS_DATE = "counters_date"
ATTR_AMBIENT_TRIM_RATIO = "ambient_trim_ratio"
ATTR_EFFECTIVE_HEAT_LOSS_WK = "effective_heat_loss_wk"
ATTR_HEAT_LOSS_CONFIDENCE_SAMPLES = "heat_loss_confidence_samples"

# Ambient supervisor & calibration parameters
AMBIENT_TRIM_MIN = 0.80                         # Max 20% quota reduction on warm rooms
AMBIENT_TRIM_MAX = 1.25                         # Max 25% quota boost on cold rooms
AMBIENT_TRIM_GAIN = 0.15                        # 15% quota trim per °C of room error
AUTO_CALIBRATE_MIN_SAMPLES = 3                  # Minimum validated night decay samples before engaging Mode B
AUTO_CALIBRATE_MAX_DEVIATION = 0.20             # Max +/-20% variation allowed around configured baseline H

# Dead time & heat-balance telemetry attributes
DEAD_TIME_MIN_SAMPLES = 3                       # Minimum validated cycles before soft adapting dead time
DEAD_TIME_MAX_DEVIATION = 0.25                  # Max +/-25% variation allowed around configured baseline dead time

ATTR_SLAB_POWER_W = "slab_power_w"
ATTR_HEAT_LOSS_POWER_W = "heat_loss_power_w"
ATTR_RESIDUAL_POWER_W = "residual_power_w"
ATTR_DEAD_TIME_MEASURED_HOURS = "dead_time_measured_hours"
ATTR_DEAD_TIME_SAMPLES_COUNT = "dead_time_samples_count"
ATTR_EFFECTIVE_DEAD_TIME_HOURS = "effective_dead_time_hours"
ATTR_KALATA_PROCESS_NOISE = "kalata_process_noise"
ATTR_MODEL_ERROR_RMS = "model_error_rms"
ATTR_RULE_B_THRESHOLD = "rule_b_threshold"
ATTR_FORECAST_OUTDOOR_TEMP_24H = "forecast_outdoor_temp_24h"
ATTR_WEATHER_OUTAGE_FALLBACK_ACTIVE = "weather_outage_fallback_active"

# Sensor stale watchdog & hardware safety guards
CONF_SENSOR_STALE_TIMEOUT_MINUTES = "sensor_stale_timeout_minutes"
DEFAULT_SENSOR_STALE_TIMEOUT_MINUTES = 90  # 90 minutes watchdog timeout
ATTR_SENSOR_STALE = "sensor_stale"

CONF_MAX_CONTINUOUS_RUN_MINUTES = "max_continuous_run_minutes"
DEFAULT_MAX_CONTINUOUS_RUN_MINUTES = 120  # Max 120 min continuous run even off-peak

CONF_THERMAL_RUNAWAY_DERIVATIVE = "thermal_runaway_derivative"
DEFAULT_THERMAL_RUNAWAY_DERIVATIVE = 1.5  # °C/h sustained positive slope cutoff

CONF_HARD_OVERSHOOT_MARGIN = "hard_overshoot_margin"
DEFAULT_HARD_OVERSHOOT_MARGIN = 1.0  # °C above target ceiling cutoff

EMERGENCY_COMFORT_DEFICIT_OVERRIDE = 1.5  # °C below target emergency bypass

# Next transition estimation
ATTR_NEXT_TRANSITION_TIME = "next_transition_time"
ATTR_NEXT_TRANSITION_TYPE = "next_transition_type"
ATTR_NEXT_TRANSITION_REASON = "next_transition_reason"
ATTR_EARLIEST_TRANSITION_TIME = "earliest_transition_time"

# Decision enum keys for diagnostic sensor
DECISION_OFF = "off"
DECISION_IDLE = "idle"
DECISION_EMERGENCY_DEFICIT = "emergency_deficit"
DECISION_OFF_PEAK_PRECHARGE = "off_peak_precharge"
DECISION_OFF_PEAK_DEFERRED = "off_peak_deferred"
DECISION_ENERGY_BALANCE_SATISFIED = "energy_balance_satisfied"
DECISION_ANTICIPATED_DROP = "anticipated_drop"
DECISION_OVERSHOOT_CUTOFF = "overshoot_cutoff"
DECISION_HARD_OVERSHOOT_CUTOFF = "hard_overshoot_cutoff"
DECISION_SENSOR_STALE = "sensor_stale"
DECISION_WINDOW_OPEN = "window_open"
DECISION_POST_AIRING_RECOVERY = "post_airing_recovery"
DECISION_STAGGERED_STARTUP = "staggered_startup"
DECISION_PEAK_CYCLE_CAP = "peak_cycle_cap"
DECISION_MAX_RUN_CAP = "max_run_cap"
DECISION_THERMAL_RUNAWAY = "thermal_runaway"
DECISION_CYCLE_BUDGET_EXHAUSTED = "cycle_budget_exhausted"
DECISION_ACTUATOR_FAULT = "actuator_fault"

ATTR_FAULT_LATCHED = "fault_latched"
MAX_CONSECUTIVE_ACTUATOR_FAILURES = 3

DECISION_OPTIONS = [
    DECISION_OFF,
    DECISION_IDLE,
    DECISION_EMERGENCY_DEFICIT,
    DECISION_OFF_PEAK_PRECHARGE,
    DECISION_OFF_PEAK_DEFERRED,
    DECISION_ENERGY_BALANCE_SATISFIED,
    DECISION_ANTICIPATED_DROP,
    DECISION_OVERSHOOT_CUTOFF,
    DECISION_HARD_OVERSHOOT_CUTOFF,
    DECISION_SENSOR_STALE,
    DECISION_WINDOW_OPEN,
    DECISION_POST_AIRING_RECOVERY,
    DECISION_STAGGERED_STARTUP,
    DECISION_PEAK_CYCLE_CAP,
    DECISION_MAX_RUN_CAP,
    DECISION_THERMAL_RUNAWAY,
    DECISION_CYCLE_BUDGET_EXHAUSTED,
    DECISION_ACTUATOR_FAULT,
]

# Pluggable thermal model & per-model Shadow Mode
CONF_ACTIVE_MODEL = "active_model"
CONF_SHADOW_MODELS = "shadow_models"
MODEL_GAMMA_1D = "gamma_1d"
MODEL_RC_2NODE = "rc_2node"
DEFAULT_ACTIVE_MODEL = MODEL_GAMMA_1D
AVAILABLE_THERMAL_MODELS = [MODEL_GAMMA_1D, MODEL_RC_2NODE]

# RC 2-node state-space parameters (Slab + Room)
CONF_RC2_P_CHAUFFE = "rc2_p_chauffe"
CONF_RC2_A = "rc2_a"
CONF_RC2_B = "rc2_b"
CONF_RC2_K_EXT = "rc2_k_ext"

DEFAULT_RC2_P_CHAUFFE = 0.88685
DEFAULT_RC2_A = 0.0642
DEFAULT_RC2_B = 0.07704
DEFAULT_RC2_K_EXT = 0.02629

# Shared model auto-tuning
CONF_AUTO_TUNE_MIN_DAYS = "auto_tune_min_days"
DEFAULT_AUTO_TUNE_MIN_DAYS = 7

# Control strategy selection & Shadow Strategy comparison (per-zone MPC)
CONF_CONTROL_STRATEGY = "control_strategy"
CONF_SHADOW_STRATEGY_ENABLED = "shadow_strategy_enabled"
STRATEGY_HEURISTIC = "heuristic"
STRATEGY_MPC = "mpc"
DEFAULT_CONTROL_STRATEGY = STRATEGY_HEURISTIC
AVAILABLE_CONTROL_STRATEGIES = [STRATEGY_HEURISTIC, STRATEGY_MPC]

CONF_MPC_HORIZON_HOURS = "mpc_horizon_hours"
CONF_MPC_PEAK_TARIFF_RATIO = "mpc_peak_tariff_ratio"
CONF_MPC_CYCLE_PENALTY = "mpc_cycle_penalty"
CONF_MPC_ENERGY_WEIGHT = "mpc_energy_weight"
DEFAULT_MPC_HORIZON_HOURS = 12.0
DEFAULT_MPC_PEAK_TARIFF_RATIO = 1.5
DEFAULT_MPC_CYCLE_PENALTY = 0.25
DEFAULT_MPC_ENERGY_WEIGHT = 3.0
