"""Climate platform for the PWM Floor Heating Thermostat integration.

Thermodynamic model-based predictive thermostat for heavy underfloor heating:
- Daily thermal energy budget estimation from building heat loss (W/K) and outdoor forecast.
- Priority scheduling for continuous long heating cycles during Off-Peak tariff windows (Linky TIC / Off-Peak).
- Strict Finite State Machine (FSM) enforcing Danfoss compressor safeties (30m min ON / 15m min OFF).
- Dead-time predictive engine: continuous-discrete state observer (Kalman 1D / alpha-beta) and projection at t + theta.
- Hydronic underfloor loop / slab sensor support with DTU 65.14 barefoot comfort and freeze protection limits.
- Simulation / Shadow Mode (dry_run: true) for benchmark validation without hardware relay switching.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.components.climate import (
    PLATFORM_SCHEMA,
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_NAME,
    CONF_UNIQUE_ID,
    EVENT_HOMEASSISTANT_STOP,
    PRECISION_TENTHS,
    UnitOfTemperature,
)

try:
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
except ImportError:
    from homeassistant.const import EVENT_HOMEASSISTANT_START as EVENT_HOMEASSISTANT_STARTED  # type: ignore[no-redef]
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

from .compressor_fsm import (
    can_start_compressor,
    can_stop_compressor,
    get_inter_zone_cooldown_remaining,
    reconcile_external_heater_off,
    reconcile_restored_fsm,
)
from .const import (
    ATTR_COUNTERS_DATE,
    ATTR_DEAD_TIME_MEASURED_HOURS,
    ATTR_DEAD_TIME_SAMPLES_COUNT,
    ATTR_DEMAND_CURVE_TIER,
    ATTR_EARLIEST_TRANSITION_TIME,
    ATTR_EFFECTIVE_DEAD_TIME_HOURS,
    ATTR_EFFECTIVE_HEAT_LOSS_WK,
    ATTR_FAULT_LATCHED,
    ATTR_FORECAST_OUTDOOR_TEMP_24H,
    ATTR_HEAT_LOSS_CONFIDENCE_SAMPLES,
    ATTR_HEAT_LOSS_POWER_W,
    ATTR_KALATA_PROCESS_NOISE,
    ATTR_MODEL_ERROR_RMS,
    ATTR_NEXT_SCHEDULE_CHANGE,
    ATTR_NEXT_SCHEDULE_TEMP,
    ATTR_NEXT_TRANSITION_REASON,
    ATTR_NEXT_TRANSITION_TIME,
    ATTR_NEXT_TRANSITION_TYPE,
    ATTR_OFF_PEAK_COMFORT_MARGIN,
    ATTR_RESIDUAL_POWER_W,
    ATTR_RULE_B_THRESHOLD,
    ATTR_SCHEDULE_ENTITY,
    ATTR_SENSOR_STALE,
    ATTR_SLAB_POWER_W,
    ATTR_WEATHER_OUTAGE_FALLBACK_ACTIVE,
    AUTO_CALIBRATE_MAX_DEVIATION,
    AUTO_CALIBRATE_MIN_SAMPLES,
    CONF_ACTIVE_MODEL,
    CONF_AUTO_CALIBRATE_DEAD_TIME,
    CONF_AUTO_CALIBRATE_HEAT_LOSS,
    CONF_AWAY_TEMP,
    CONF_COMFORT_SAFETY_DEFICIT,
    CONF_COMFORT_TEMP,
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_ECO_TEMP,
    CONF_HARD_OVERSHOOT_MARGIN,
    CONF_HEAT_LOSS,
    CONF_HEAT_LOSS_CONFIDENCE_SAMPLES,
    CONF_HEATER,
    CONF_HEURES_CREUSES_SENSOR,
    CONF_KALATA_PROCESS_NOISE,
    CONF_MAX_CONTINUOUS_RUN_MINUTES,
    CONF_MAX_CYCLES_PER_DAY,
    CONF_MIN_CYCLE_DURATION,
    CONF_MIN_OFF_CYCLE_DURATION,
    CONF_OBSERVED_HEATER,
    CONF_OFF_PEAK_COMFORT_MARGIN,
    CONF_OFF_PEAK_DURATION_HOURS,
    CONF_OFF_PEAK_END_ENTITY,
    CONF_OFF_PEAK_SENSOR,
    CONF_OFF_PEAK_START_ENTITY,
    CONF_OUTDOOR_PRECHARGE_MAX_TEMP,
    CONF_OUTDOOR_SENSOR,
    CONF_PEAK_MAX_RUN_DURATION,
    CONF_POST_AIRING_RECOVERY_MINUTES,
    CONF_POST_AIRING_RECOVERY_TOLERANCE,
    CONF_POWER_WATTS,
    CONF_RULE_B_MIN_THRESHOLD,
    CONF_SCHEDULE_ENTITY,
    CONF_SENSOR_STALE_TIMEOUT_MINUTES,
    CONF_SHADOW_MODELS,
    CONF_STAGGER_DELAY,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    CONF_THERMAL_RUNAWAY_DERIVATIVE,
    CONF_WEATHER_ENTITY,
    CONF_WINDOW_DETECTION,
    CONF_WINDOW_DETECTION_SENSOR,
    CONF_WINDOW_DROP_THRESHOLD,
    CONF_WINDOW_SENSOR,
    CONF_WINDOW_TIMEOUT,
    DEAD_TIME_MAX_DEVIATION,
    DEAD_TIME_MIN_SAMPLES,
    DECISION_ACTUATOR_FAULT,
    DECISION_CYCLE_BUDGET_EXHAUSTED,
    DECISION_IDLE,
    DECISION_OFF,
    DECISION_THERMAL_RUNAWAY,
    DEFAULT_ACTIVE_MODEL,
    DEFAULT_AUTO_CALIBRATE_DEAD_TIME,
    DEFAULT_AUTO_CALIBRATE_HEAT_LOSS,
    DEFAULT_AWAY_TEMP,
    DEFAULT_COMFORT_SAFETY_DEFICIT,
    DEFAULT_DEAD_TIME_HOURS,
    DEFAULT_DRY_RUN,
    DEFAULT_ECO_TEMP,
    DEFAULT_HARD_OVERSHOOT_MARGIN,
    DEFAULT_HEAT_LOSS,
    DEFAULT_HEAT_LOSS_CONFIDENCE_SAMPLES,
    DEFAULT_KALATA_PROCESS_NOISE,
    DEFAULT_MAX_CONTINUOUS_RUN_MINUTES,
    DEFAULT_MAX_CYCLES,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_CYCLE,
    DEFAULT_MIN_OFF,
    DEFAULT_MIN_TEMP,
    DEFAULT_NAME,
    DEFAULT_OFF_PEAK_COMFORT_MARGIN,
    DEFAULT_OFF_PEAK_DURATION_HOURS,
    DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP,
    DEFAULT_PEAK_MAX_RUN_DURATION,
    DEFAULT_POST_AIRING_RECOVERY_MINUTES,
    DEFAULT_POST_AIRING_RECOVERY_TOLERANCE,
    DEFAULT_POWER_WATTS,
    DEFAULT_RULE_B_MIN_THRESHOLD,
    DEFAULT_SENSOR_STALE_TIMEOUT_MINUTES,
    DEFAULT_STAGGER_DELAY,
    DEFAULT_TARGET_TEMP,
    DEFAULT_THERMAL_CAPACITY_KWH_K,
    DEFAULT_THERMAL_RUNAWAY_DERIVATIVE,
    DEFAULT_WINDOW_DETECTION,
    DEFAULT_WINDOW_DROP_THRESHOLD,
    DEFAULT_WINDOW_TIMEOUT,
    DEMAND_CURVE_TIER_WEATHER_API,
    DOMAIN,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
    HEAT_LOSS_SAMPLE_EMA_WEIGHT,
    INTEGRATION_VERSION,
    MAX_CONSECUTIVE_ACTUATOR_FAILURES,
    MAX_HEAT_LOSS_WK,
    MIN_EFFECTIVE_THERMAL_CAPACITY_KWH_K,
    MIN_HEAT_LOSS_RATIO,
    MIN_HEAT_LOSS_WK,
    MULTI_ZONE_STARTUP_COOLDOWN_SECONDS,
    PRESET_AUTO,
    WEATHER_FORECAST_CACHE_TTL_SECONDS,
)
from .environment import (
    build_hourly_demand_curve,
    evaluate_window_open_state,
    find_next_schedule_transition,
    integrate_demand_curve_kwh,
    parse_schedule_blocks,
    resolve_schedule_temp_at,
    update_window_recovery_state,
)
from .models import (
    ModelObservation,
    ModelSnapshot,
    ThermalModelBase,
    create_thermal_model,
)
from .strategy import StrategyContext, evaluate_heating_strategy

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_SAVE_DELAY_SECONDS = 60.0

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(
    {
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Optional(CONF_HEATER): cv.entity_id,
        vol.Required(CONF_TARGET_SENSOR): cv.entity_id,
        vol.Required(CONF_OUTDOOR_SENSOR): cv.entity_id,
        vol.Required(CONF_WEATHER_ENTITY): cv.entity_id,
        vol.Optional(CONF_OFF_PEAK_SENSOR): cv.entity_id,
        vol.Optional(CONF_OFF_PEAK_START_ENTITY): cv.entity_id,
        vol.Optional(CONF_OFF_PEAK_END_ENTITY): cv.entity_id,
        vol.Optional(
            CONF_OFF_PEAK_DURATION_HOURS, default=DEFAULT_OFF_PEAK_DURATION_HOURS
        ): vol.Coerce(float),
        vol.Optional(
            CONF_OFF_PEAK_COMFORT_MARGIN, default=DEFAULT_OFF_PEAK_COMFORT_MARGIN
        ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=0.5)),
        vol.Optional(CONF_HEURES_CREUSES_SENSOR): cv.entity_id,
        vol.Optional(CONF_DRY_RUN, default=DEFAULT_DRY_RUN): cv.boolean,
        vol.Optional(CONF_OBSERVED_HEATER): cv.entity_id,
        vol.Optional(CONF_NAME, default=DEFAULT_NAME): cv.string,
        vol.Optional(CONF_HEAT_LOSS, default=DEFAULT_HEAT_LOSS): vol.Coerce(float),
        vol.Optional(CONF_POWER_WATTS, default=DEFAULT_POWER_WATTS): vol.Coerce(float),
        vol.Optional(
            CONF_THERMAL_CAPACITY, default=DEFAULT_THERMAL_CAPACITY_KWH_K
        ): vol.Coerce(float),
        vol.Optional(CONF_DEAD_TIME, default=DEFAULT_DEAD_TIME_HOURS): vol.Coerce(float),
        vol.Optional(CONF_MIN_CYCLE_DURATION, default=DEFAULT_MIN_CYCLE): cv.time_period,
        vol.Optional(CONF_MIN_OFF_CYCLE_DURATION, default=DEFAULT_MIN_OFF): cv.time_period,
        vol.Optional(CONF_MAX_CYCLES_PER_DAY, default=DEFAULT_MAX_CYCLES): vol.Coerce(int),
        vol.Optional(CONF_WINDOW_DETECTION, default=DEFAULT_WINDOW_DETECTION): cv.boolean,
        vol.Optional(CONF_WINDOW_DETECTION_SENSOR): cv.entity_id,
        vol.Optional(CONF_WINDOW_SENSOR): cv.entity_id,
        vol.Optional(CONF_WINDOW_DROP_THRESHOLD, default=DEFAULT_WINDOW_DROP_THRESHOLD): vol.Coerce(float),
        vol.Optional(CONF_WINDOW_TIMEOUT, default=DEFAULT_WINDOW_TIMEOUT): cv.time_period,
        vol.Optional(
            CONF_POST_AIRING_RECOVERY_MINUTES,
            default=DEFAULT_POST_AIRING_RECOVERY_MINUTES,
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=180)),
        vol.Optional(
            CONF_POST_AIRING_RECOVERY_TOLERANCE,
            default=DEFAULT_POST_AIRING_RECOVERY_TOLERANCE,
        ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=2.0)),
        vol.Optional(CONF_ECO_TEMP, default=DEFAULT_ECO_TEMP): vol.Coerce(float),
        vol.Optional(CONF_AWAY_TEMP, default=DEFAULT_AWAY_TEMP): vol.Coerce(float),
        vol.Optional(CONF_COMFORT_TEMP): vol.Coerce(float),
        vol.Optional(CONF_SCHEDULE_ENTITY): cv.entity_id,
        vol.Optional(CONF_STAGGER_DELAY, default=DEFAULT_STAGGER_DELAY): cv.time_period,
        vol.Optional(
            CONF_AUTO_CALIBRATE_HEAT_LOSS, default=DEFAULT_AUTO_CALIBRATE_HEAT_LOSS
        ): cv.boolean,
        vol.Optional(
            CONF_HEAT_LOSS_CONFIDENCE_SAMPLES, default=DEFAULT_HEAT_LOSS_CONFIDENCE_SAMPLES
        ): cv.positive_int,
        vol.Optional(
            CONF_AUTO_CALIBRATE_DEAD_TIME, default=DEFAULT_AUTO_CALIBRATE_DEAD_TIME
        ): cv.boolean,
        vol.Optional(
            CONF_PEAK_MAX_RUN_DURATION, default=DEFAULT_PEAK_MAX_RUN_DURATION
        ): cv.time_period,
        vol.Optional(
            CONF_KALATA_PROCESS_NOISE, default=DEFAULT_KALATA_PROCESS_NOISE
        ): vol.Coerce(float),
        vol.Optional(
            CONF_OUTDOOR_PRECHARGE_MAX_TEMP, default=DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP
        ): vol.Coerce(float),
        vol.Optional(
            CONF_COMFORT_SAFETY_DEFICIT, default=DEFAULT_COMFORT_SAFETY_DEFICIT
        ): vol.Coerce(float),
        vol.Optional(
            CONF_RULE_B_MIN_THRESHOLD, default=DEFAULT_RULE_B_MIN_THRESHOLD
        ): vol.Coerce(float),
        vol.Optional(
            CONF_SENSOR_STALE_TIMEOUT_MINUTES, default=DEFAULT_SENSOR_STALE_TIMEOUT_MINUTES
        ): cv.positive_int,
        vol.Optional(
            CONF_MAX_CONTINUOUS_RUN_MINUTES, default=DEFAULT_MAX_CONTINUOUS_RUN_MINUTES
        ): cv.positive_int,
        vol.Optional(
            CONF_THERMAL_RUNAWAY_DERIVATIVE, default=DEFAULT_THERMAL_RUNAWAY_DERIVATIVE
        ): vol.Coerce(float),
        vol.Optional(
            CONF_HARD_OVERSHOOT_MARGIN, default=DEFAULT_HARD_OVERSHOOT_MARGIN
        ): vol.Coerce(float),
    }
)


def _parse_timedelta(
    val: Any, default: timedelta, numeric_unit: str = "seconds"
) -> timedelta:
    """Convert input duration (string, dict, numeric seconds/minutes, timedelta) to timedelta."""
    if val is None:
        return default
    if isinstance(val, timedelta):
        return val
    if isinstance(val, dict):
        try:
            return timedelta(
                **{
                    k: float(v)
                    for k, v in val.items()
                    if k in ("days", "hours", "minutes", "seconds", "milliseconds")
                }
            )
        except Exception:
            return default
    if isinstance(val, (int, float)):
        if numeric_unit == "minutes":
            return timedelta(minutes=float(val))
        return timedelta(seconds=float(val))
    if isinstance(val, str):
        if ":" not in val:
            try:
                num = float(val.strip())
                if numeric_unit == "minutes":
                    return timedelta(minutes=num)
                return timedelta(seconds=num)
            except Exception:
                pass
        try:
            return cv.time_period(val)
        except Exception:
            try:
                num = float(val)
                if numeric_unit == "minutes":
                    return timedelta(minutes=num)
                return timedelta(seconds=num)
            except Exception:
                pass
    return default


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the PWM Floor Heating Thermostat platform (via YAML)."""
    async_add_entities([PwmFloorHeatingThermostat(hass, config)])


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the PWM Floor Heating Thermostat platform (via UI Config Entry)."""
    config = {**entry.data, **entry.options}
    config[CONF_UNIQUE_ID] = entry.entry_id
    if CONF_NAME not in config:
        config[CONF_NAME] = entry.title
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    entity = PwmFloorHeatingThermostat(hass, config, entry=entry, coordinator=coordinator)
    if coordinator and hasattr(coordinator, "register_thermostat"):
        coordinator.register_thermostat(entity)
    else:
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = entity
    async_add_entities([entity])


class PwmFloorHeatingThermostat(ClimateEntity, RestoreEntity):
    """Predictive thermodynamic underfloor heating thermostat entity."""

    _attr_precision = PRECISION_TENTHS
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = [PRESET_COMFORT, PRESET_ECO, PRESET_AWAY]
    _attr_min_temp = DEFAULT_MIN_TEMP
    _attr_max_temp = DEFAULT_MAX_TEMP

    def __init__(
        self,
        hass: HomeAssistant,
        config: ConfigType,
        entry: ConfigEntry | None = None,
        coordinator: Any | None = None,
    ) -> None:
        """Initialize the thermostat entity."""
        self.hass = hass
        self._entry = entry
        self._coordinator = coordinator
        self._name = config.get(CONF_NAME, DEFAULT_NAME)
        self._unique_id = config.get(CONF_UNIQUE_ID)
        self._heater_entity = config.get(CONF_HEATER)
        self._target_sensor = config[CONF_TARGET_SENSOR]
        self._outdoor_sensor = config[CONF_OUTDOOR_SENSOR]
        self._off_peak_sensor = config.get(CONF_OFF_PEAK_SENSOR) or config.get(CONF_HEURES_CREUSES_SENSOR)
        self._off_peak_start_entity = config.get(CONF_OFF_PEAK_START_ENTITY)
        self._off_peak_end_entity = config.get(CONF_OFF_PEAK_END_ENTITY)
        self._off_peak_duration_hours = float(
            config.get(CONF_OFF_PEAK_DURATION_HOURS, DEFAULT_OFF_PEAK_DURATION_HOURS)
        )
        self._off_peak_comfort_margin = float(
            config.get(CONF_OFF_PEAK_COMFORT_MARGIN, DEFAULT_OFF_PEAK_COMFORT_MARGIN)
        )
        self._dry_run = bool(config.get(CONF_DRY_RUN, DEFAULT_DRY_RUN))
        self._observed_heater = config.get(CONF_OBSERVED_HEATER)
        self._weather_entity = config.get(CONF_WEATHER_ENTITY)
        self._forecast_outdoor_temp_24h: float | None = None
        self._weather_forecast_curve: list[tuple[datetime, float]] = []
        self._weather_forecast_cache_ts: datetime | None = None
        self._weather_outage_fallback_active: bool = False
        self._outdoor_history_24h: list[tuple[datetime, float]] = []
        self._demand_curve_tier: str = DEMAND_CURVE_TIER_WEATHER_API
        self._last_energy_tick_ts: datetime | None = None
        self._scheduled_off_peak_start_time: datetime | None = None

        # Thermodynamic model parameters
        self._heat_loss = float(config.get(CONF_HEAT_LOSS, DEFAULT_HEAT_LOSS))
        self._power_watts = float(config.get(CONF_POWER_WATTS, DEFAULT_POWER_WATTS))
        self._thermal_capacity_kwh_k = float(
            config.get(CONF_THERMAL_CAPACITY, DEFAULT_THERMAL_CAPACITY_KWH_K)
        )
        self._dead_time = float(config.get(CONF_DEAD_TIME, DEFAULT_DEAD_TIME_HOURS))

        # Pluggable thermal model & Shadow observers (always polymorphic, never None)
        self._active_model_id: str = str(config.get(CONF_ACTIVE_MODEL, DEFAULT_ACTIVE_MODEL))
        self._active_model: ThermalModelBase = create_thermal_model(self._active_model_id, config)
        self._active_model_capacity_kwh_k: float | None = None
        self._slab_temp_est: float | None = None
        shadow_ids = [
            str(m)
            for m in (config.get(CONF_SHADOW_MODELS) or [])
            if str(m) != self._active_model_id
        ]
        self._shadow_models: dict[str, ThermalModelBase] = {
            mid: create_thermal_model(mid, config)
            for mid in dict.fromkeys(shadow_ids)
        }
        self._shadow_snapshots: dict[str, ModelSnapshot] = {}

        # Danfoss compressor safeties
        self._min_cycle_duration = _parse_timedelta(
            config.get(CONF_MIN_CYCLE_DURATION), DEFAULT_MIN_CYCLE, numeric_unit="minutes"
        )
        self._min_off_duration = _parse_timedelta(
            config.get(CONF_MIN_OFF_CYCLE_DURATION), DEFAULT_MIN_OFF, numeric_unit="minutes"
        )
        self._max_cycles = int(config.get(CONF_MAX_CYCLES_PER_DAY, DEFAULT_MAX_CYCLES))
        self._peak_max_run_duration = _parse_timedelta(
            config.get(CONF_PEAK_MAX_RUN_DURATION),
            DEFAULT_PEAK_MAX_RUN_DURATION,
            numeric_unit="minutes",
        )

        # Open window / ventilation detection
        self._window_detection_enabled = bool(config.get(CONF_WINDOW_DETECTION, DEFAULT_WINDOW_DETECTION))
        self._window_detection_sensor = config.get(CONF_WINDOW_DETECTION_SENSOR)
        self._window_sensor = config.get(CONF_WINDOW_SENSOR)
        self._window_drop_threshold = float(config.get(CONF_WINDOW_DROP_THRESHOLD, DEFAULT_WINDOW_DROP_THRESHOLD))
        self._window_timeout = _parse_timedelta(config.get(CONF_WINDOW_TIMEOUT), DEFAULT_WINDOW_TIMEOUT)
        self._post_airing_recovery_minutes = int(
            config.get(CONF_POST_AIRING_RECOVERY_MINUTES, DEFAULT_POST_AIRING_RECOVERY_MINUTES)
        )
        self._post_airing_recovery_tolerance = float(
            config.get(CONF_POST_AIRING_RECOVERY_TOLERANCE, DEFAULT_POST_AIRING_RECOVERY_TOLERANCE)
        )
        self._window_open = False
        self._window_open_time: datetime | None = None

        # Non-circular 24h rolling energy-balance calibration of heat loss H (Mode A)
        self._heat_loss_measured_wk: float | None = None
        self._heat_loss_samples_count: int = 0
        self._cumulative_injected_kwh: float = 0.0
        self._energy_balance_history: list[tuple[datetime, float, float, float]] = []
        self._last_window_open_ts: datetime | None = None

        # Mode B soft self-adaptation of heat loss H
        self._auto_calibrate_heat_loss = bool(
            config.get(CONF_AUTO_CALIBRATE_HEAT_LOSS, DEFAULT_AUTO_CALIBRATE_HEAT_LOSS)
        )
        self._heat_loss_confidence_samples: int = int(
            config.get(
                CONF_HEAT_LOSS_CONFIDENCE_SAMPLES,
                DEFAULT_HEAT_LOSS_CONFIDENCE_SAMPLES,
            )
        )
        self._effective_heat_loss: float = self._heat_loss

        # Dead time theta calibration & identification
        self._auto_calibrate_dead_time = bool(
            config.get(CONF_AUTO_CALIBRATE_DEAD_TIME, DEFAULT_AUTO_CALIBRATE_DEAD_TIME)
        )
        self._effective_dead_time: float = self._dead_time
        self._dead_time_measured_hours: float | None = None
        self._dead_time_samples_count: int = 0
        self._heating_start_derivative: float | None = None
        self._last_stop_time: datetime | None = None
        self._last_stop_decision_key: str | None = None
        self._cycle_started_from_rest: bool = False

        # Temperature presets & optional weekly schedule
        self._eco_temp = float(config.get(CONF_ECO_TEMP, DEFAULT_ECO_TEMP))
        self._away_temp = float(config.get(CONF_AWAY_TEMP, DEFAULT_AWAY_TEMP))
        self._comfort_temp = float(config.get(CONF_COMFORT_TEMP, DEFAULT_TARGET_TEMP))
        self._schedule_entity: str | None = config.get(CONF_SCHEDULE_ENTITY) or None
        self._schedule_blocks: dict[int, list[tuple[int, int, str | None, float | None]]] = {}
        self._schedule_cache_ts: datetime | None = None
        self._next_schedule_change: datetime | None = None
        self._next_schedule_temp: float | None = None
        self._preset_mode: str = PRESET_AUTO if self._schedule_entity else PRESET_COMFORT

        # Live state
        self._cur_temp: float | None = None
        self._outdoor_temp: float | None = None
        self._target_temp: float = DEFAULT_TARGET_TEMP
        self._hvac_mode = HVACMode.HEAT
        self._hvac_action = HVACAction.IDLE
        self._cycle_start_decision_key: str | None = None

        # Finite State Machine (FSM)
        self._fsm_state = FSM_IDLE
        self._last_state_change = dt_util.utcnow()
        self._cycle_start_time: datetime | None = None
        self._cycles_today = 0
        self._hours_run_today = 0.0
        self._last_day_reset = dt_util.now().date()

        # Predictive engine & continuous-discrete state observer (Kalman 1D alpha-beta)
        self._kalata_process_noise: float = float(
            config.get(CONF_KALATA_PROCESS_NOISE, DEFAULT_KALATA_PROCESS_NOISE)
        )
        self._outdoor_precharge_max_temp: float = float(
            config.get(CONF_OUTDOOR_PRECHARGE_MAX_TEMP, DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP)
        )
        self._comfort_safety_deficit: float = float(
            config.get(CONF_COMFORT_SAFETY_DEFICIT, DEFAULT_COMFORT_SAFETY_DEFICIT)
        )
        self._rule_b_min_threshold: float = float(
            config.get(CONF_RULE_B_MIN_THRESHOLD, DEFAULT_RULE_B_MIN_THRESHOLD)
        )
        self._current_rule_b_threshold: float = self._rule_b_min_threshold
        self._temp_history: list[tuple[datetime, float]] = []
        self._filtered_temp: float | None = None
        self._temp_derivative: float = 0.0
        self._derivative_smooth: float = 0.0
        self._temp_projected: float | None = None
        self._temp_predicted_for_now: float | None = None
        self._slab_power_w: float | None = None
        self._heat_loss_power_w: float | None = None
        self._residual_power_w: float | None = None
        self._free_gain_w: float | None = None
        self._observer_last_update: datetime | None = None
        self._model_error: float | None = None
        self._model_error_rms: float | None = None
        self._was_window_open: bool = False
        self._window_recovery_until: datetime | None = None
        self._pre_airing_temp: float | None = None

        # Telemetry & simulation
        self._simulated_heater_state = False
        self._decision_reason = "Model initializing"
        self._decision_key = DECISION_OFF if self._hvac_mode == HVACMode.OFF else DECISION_IDLE

        # Stale sensor watchdog & hardware safety guards
        self._cur_temp_ts: datetime | None = None
        self._outdoor_temp_ts: datetime | None = None
        self._outdoor_sensor_stale: bool = False
        self._last_heat_loss_sample_ts: datetime | None = None
        self._sensor_stale: bool = False
        self._sensor_stale_timeout_minutes: int = int(
            config.get(CONF_SENSOR_STALE_TIMEOUT_MINUTES, DEFAULT_SENSOR_STALE_TIMEOUT_MINUTES)
        )
        self._max_continuous_run_minutes: int = int(
            config.get(CONF_MAX_CONTINUOUS_RUN_MINUTES, DEFAULT_MAX_CONTINUOUS_RUN_MINUTES)
        )
        self._thermal_runaway_derivative: float = float(
            config.get(CONF_THERMAL_RUNAWAY_DERIVATIVE, DEFAULT_THERMAL_RUNAWAY_DERIVATIVE)
        )
        self._thermal_runaway_start_time: datetime | None = None
        self._fault_latched: str | None = None
        self._consecutive_actuator_failures: int = 0
        self._control_lock: asyncio.Lock = asyncio.Lock()
        self._hard_overshoot_margin: float = float(
            config.get(CONF_HARD_OVERSHOOT_MARGIN, DEFAULT_HARD_OVERSHOOT_MARGIN)
        )

        # Next transition estimation (v0.3.1)
        self._next_transition_time: datetime | None = None
        self._next_transition_type: str = "none"
        self._next_transition_reason: str = "Model initializing"
        self._earliest_transition_time: datetime | None = None
        self._state_store: Store[dict[str, Any]] | None = None

    def _get_state_store(self) -> Store[dict[str, Any]]:
        """Return the persistent JSON store for this thermostat instance."""
        if self._state_store is None:
            raw_id = self._unique_id or self._name.lower().replace(" ", "_")
            safe_id = "".join(c if c.isalnum() or c in ("_", "-", ".") else "_" for c in raw_id)
            self._state_store = Store(self.hass, STORAGE_VERSION, f"{DOMAIN}.{safe_id}")
        return self._state_store

    def _build_persisted_state(self) -> dict[str, Any]:
        """Serialize internal histories, FSM lock state, and observer state for persistent storage."""
        return {
            "fsm_state": self._fsm_state,
            "cycle_start_decision_key": self._cycle_start_decision_key,
            "last_state_change": self._last_state_change.isoformat() if self._last_state_change else None,
            "cycle_start_time": self._cycle_start_time.isoformat() if self._cycle_start_time else None,
            "cycles_today": self._cycles_today,
            "hours_run_today": round(self._hours_run_today, 4),
            "counters_date": str(self._last_day_reset),
            "temp_history": [[t.isoformat(), round(v, 2)] for t, v in self._temp_history[-60:]],
            "cur_temp_ts": self._cur_temp_ts.isoformat() if self._cur_temp_ts else None,
            "outdoor_temp_ts": self._outdoor_temp_ts.isoformat() if self._outdoor_temp_ts else None,
            "last_heat_loss_sample_ts": (
                self._last_heat_loss_sample_ts.isoformat() if self._last_heat_loss_sample_ts else None
            ),
            "heat_loss_samples_count": self._heat_loss_samples_count,
            "heat_loss_measured_wk": self._heat_loss_measured_wk,
            "cumulative_injected_kwh": round(self._cumulative_injected_kwh, 4),
            "energy_balance_history": [
                [t.isoformat(), round(e, 4), round(ti, 2), round(to, 2)]
                for t, e, ti, to in self._energy_balance_history[-28:]
            ],
            "last_window_open_ts": (
                self._last_window_open_ts.isoformat() if self._last_window_open_ts else None
            ),
            "dead_time_samples_count": self._dead_time_samples_count,
            "dead_time_measured_hours": self._dead_time_measured_hours,
            "last_stop_time": self._last_stop_time.isoformat() if self._last_stop_time else None,
            "last_stop_decision_key": self._last_stop_decision_key,
            "cycle_started_from_rest": self._cycle_started_from_rest,
            "fault_latched": self._fault_latched,
            "consecutive_actuator_failures": self._consecutive_actuator_failures,
            "last_energy_tick_ts": (
                self._last_energy_tick_ts.isoformat() if self._last_energy_tick_ts else None
            ),
            "outdoor_history_24h": [[t.isoformat(), round(v, 2)] for t, v in self._outdoor_history_24h],
            "weather_forecast_curve": [
                [t.isoformat(), round(v, 2)] for t, v in self._weather_forecast_curve
            ],
            "weather_forecast_cache_ts": (
                self._weather_forecast_cache_ts.isoformat() if self._weather_forecast_cache_ts else None
            ),
            "window_open": self._window_open,
            "was_window_open": self._was_window_open,
            "window_open_time": self._window_open_time.isoformat() if self._window_open_time else None,
            "window_recovery_until": (
                self._window_recovery_until.isoformat() if self._window_recovery_until else None
            ),
            "active_model_state": self._active_model.dump_state(),
            "shadow_models_state": {
                mid: model.dump_state() for mid, model in self._shadow_models.items()
            },
        }

    def _is_calibration_heater_active(self) -> bool:
        """Return heater activity for model/calibration (uses observed_heater in dry-run when configured)."""
        if self._dry_run and self._observed_heater and self.hass is not None:
            obs_st = self.hass.states.get(self._observed_heater)
            if obs_st is not None:
                return obs_st.state in ("on", "heating")
        return self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]

    def _build_model_observation(self, now: datetime) -> ModelObservation:
        """Build a standardized ModelObservation from current thermostat state."""
        heater_on = self._is_calibration_heater_active()
        in_rec = self._window_recovery_until is not None and now < self._window_recovery_until
        out_temp = self._outdoor_temp if not self._outdoor_sensor_stale else None
        effective_room_temp = None if (self._window_open or in_rec) else self._cur_temp
        return ModelObservation(
            now_utc=now,
            room_temp=effective_room_temp,
            outdoor_temp=out_temp,
            heater_active=heater_on,
            outdoor_forecast_hourly=self._weather_forecast_curve or None,
        )

    def _schedule_state_save(self) -> None:
        """Schedule a debounced save of internal model state to disk."""
        if self.hass is not None:
            self._get_state_store().async_delay_save(self._build_persisted_state, STORAGE_SAVE_DELAY_SECONDS)

    async def _async_save_state_now(self, _event: Any = None) -> None:
        """Immediately flush internal model state to persistent storage."""
        if self.hass is not None:
            await self._get_state_store().async_save(self._build_persisted_state())

    @staticmethod
    def _parse_iso_history(raw_items: Any, cutoff: datetime) -> list[tuple[datetime, float]]:
        """Parse and prune timestamped float history entries from JSON storage."""
        parsed: list[tuple[datetime, float]] = []
        if not isinstance(raw_items, list):
            return parsed
        for item in raw_items:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            try:
                ts = datetime.fromisoformat(str(item[0]))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                val = float(item[1])
                if ts >= cutoff:
                    parsed.append((ts, val))
            except (ValueError, TypeError):
                continue
        return parsed

    async def _async_restore_persisted_store(self) -> None:
        """Restore internal histories and observer state from Home Assistant storage."""
        if self.hass is None:
            return
        data = await self._get_state_store().async_load()
        if not isinstance(data, dict):
            return

        now = dt_util.utcnow()

        temp_hist = self._parse_iso_history(data.get("temp_history"), now - timedelta(minutes=15))
        if temp_hist:
            self._temp_history = temp_hist

        outdoor_hist = self._parse_iso_history(data.get("outdoor_history_24h"), now - timedelta(hours=24))
        if outdoor_hist:
            self._outdoor_history_24h = outdoor_hist

        weather_curve = self._parse_iso_history(
            data.get("weather_forecast_curve"), now - timedelta(hours=1)
        )
        if weather_curve:
            self._weather_forecast_curve = weather_curve

        for attr_name, key, caster in (
            ("_heat_loss_samples_count", "heat_loss_samples_count", int),
            ("_heat_loss_measured_wk", "heat_loss_measured_wk", float),
            ("_dead_time_samples_count", "dead_time_samples_count", int),
            ("_dead_time_measured_hours", "dead_time_measured_hours", float),
            ("_window_open", "window_open", bool),
            ("_was_window_open", "was_window_open", bool),
            ("_consecutive_actuator_failures", "consecutive_actuator_failures", int),
        ):
            val = data.get(key)
            if val is not None:
                try:
                    setattr(self, attr_name, caster(val))
                except (ValueError, TypeError):
                    pass

        raw_fault = data.get("fault_latched")
        if isinstance(raw_fault, str) and raw_fault:
            self._fault_latched = raw_fault

        for attr_name, key in (
            ("_last_state_change", "last_state_change"),
            ("_cycle_start_time", "cycle_start_time"),
            ("_cur_temp_ts", "cur_temp_ts"),
            ("_outdoor_temp_ts", "outdoor_temp_ts"),
            ("_last_heat_loss_sample_ts", "last_heat_loss_sample_ts"),
            ("_last_energy_tick_ts", "last_energy_tick_ts"),
            ("_weather_forecast_cache_ts", "weather_forecast_cache_ts"),
            ("_window_open_time", "window_open_time"),
            ("_window_recovery_until", "window_recovery_until"),
        ):
            raw_ts = data.get(key)
            if raw_ts is not None:
                try:
                    parsed_ts = datetime.fromisoformat(str(raw_ts))
                    if parsed_ts.tzinfo is None:
                        parsed_ts = parsed_ts.replace(tzinfo=UTC)
                    setattr(self, attr_name, parsed_ts)
                except (ValueError, TypeError):
                    pass

        if self._window_recovery_until is not None and now >= self._window_recovery_until:
            self._window_recovery_until = None

        if isinstance(data.get("active_model_state"), dict):
            self._active_model.restore_state(data["active_model_state"])
        elif any(
            k in data
            for k in (
                "filtered_temp",
                "slab_energy_pulses",
                "projection_history",
                "model_error_history",
            )
        ):
            # Seamless migration from pre-v0.9 top-level Gamma1D persistence
            self._active_model.restore_state(data)

        restored_snap = self._active_model.update(
            ModelObservation(
                now_utc=now,
                room_temp=None,
                outdoor_temp=None,
                heater_active=False,
            )
        )
        self._apply_model_snapshot(restored_snap)

        shadow_states = data.get("shadow_models_state")
        if isinstance(shadow_states, dict):
            for mid, smodel in self._shadow_models.items():
                if isinstance(shadow_states.get(mid), dict):
                    smodel.restore_state(shadow_states[mid])

        today_str = str(dt_util.now().date())
        if data.get("counters_date") == today_str:
            if data.get("cycles_today") is not None:
                try:
                    self._cycles_today = int(data["cycles_today"])
                except (ValueError, TypeError):
                    pass
            if data.get("hours_run_today") is not None:
                try:
                    self._hours_run_today = float(data["hours_run_today"])
                except (ValueError, TypeError):
                    pass

        stored_start_key = data.get("cycle_start_decision_key")
        self._cycle_start_decision_key = stored_start_key if isinstance(stored_start_key, str) else None

        if data.get("cumulative_injected_kwh") is not None:
            try:
                self._cumulative_injected_kwh = max(0.0, float(data["cumulative_injected_kwh"]))
            except (ValueError, TypeError):
                pass
        if isinstance(data.get("energy_balance_history"), list):
            restored_eb: list[tuple[datetime, float, float, float]] = []
            for item in data["energy_balance_history"]:
                if isinstance(item, list) and len(item) == 4:
                    ts = dt_util.parse_datetime(str(item[0]))
                    if ts is not None:
                        try:
                            restored_eb.append((ts, float(item[1]), float(item[2]), float(item[3])))
                        except (ValueError, TypeError):
                            pass
            self._energy_balance_history = restored_eb[-28:]
        if data.get("last_window_open_ts"):
            parsed_w_ts = dt_util.parse_datetime(str(data["last_window_open_ts"]))
            if parsed_w_ts is not None:
                self._last_window_open_ts = parsed_w_ts
        if data.get("last_stop_time"):
            parsed_stop = dt_util.parse_datetime(str(data["last_stop_time"]))
            if parsed_stop is not None:
                self._last_stop_time = parsed_stop
        stored_stop_key = data.get("last_stop_decision_key")
        self._last_stop_decision_key = stored_stop_key if isinstance(stored_stop_key, str) else None
        if "cycle_started_from_rest" in data:
            self._cycle_started_from_rest = bool(data["cycle_started_from_rest"])

        stored_fsm = data.get("fsm_state")
        if stored_fsm in [FSM_IDLE, FSM_WAITING_MIN_OFF, FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
            self._reconcile_restored_fsm(stored_fsm, now)

    def _reconcile_restored_fsm(self, restored_fsm: str, now: datetime) -> None:
        """Safely restore FSM state across restarts/reloads while preserving Danfoss 30-min runtime lock."""
        st_heater = self.hass.states.get(self._heater_entity) if (self.hass and self._heater_entity) else None
        heater_state = getattr(st_heater, "state", None) if st_heater is not None else None
        res = reconcile_restored_fsm(
            restored_fsm=restored_fsm,
            heater_state=heater_state,
            cycle_start_time=self._cycle_start_time,
            last_state_change=self._last_state_change,
            min_cycle_duration=self._min_cycle_duration,
            now=now,
            zone_name=self.name,
        )
        self._fsm_state = res["fsm_state"]
        self._cycle_start_time = res["cycle_start_time"]
        if res["last_state_change"] is not None:
            self._last_state_change = res["last_state_change"]
        if res["clear_decision_key"]:
            self._cycle_start_decision_key = None
        if res["heating"] is True:
            self._hvac_action = HVACAction.HEATING
            self._simulated_heater_state = True
        elif res["heating"] is False:
            self._hvac_action = HVACAction.IDLE
            self._simulated_heater_state = False

    async def async_added_to_hass(self) -> None:
        """Register event listeners and restore previous state."""
        await super().async_added_to_hass()

        # Restore previous state
        if old_state := await self.async_get_last_state():
            if old_target := old_state.attributes.get(ATTR_TEMPERATURE):
                try:
                    self._target_temp = float(old_target)
                except ValueError:
                    pass
            if old_state.state in [HVACMode.HEAT, HVACMode.OFF]:
                self._hvac_mode = HVACMode(old_state.state)

            old_attrs = old_state.attributes
            restored_fsm = old_attrs.get("fsm_state", FSM_IDLE)
            self._reconcile_restored_fsm(restored_fsm, dt_util.utcnow())

            saved_date = old_attrs.get(ATTR_COUNTERS_DATE)
            today_str = str(dt_util.now().date())
            if saved_date == today_str:
                self._cycles_today = old_attrs.get("compressor_cycles_today", 0)
                self._hours_run_today = old_attrs.get("heating_hours_done_today", 0.0)
            else:
                self._cycles_today = 0
                self._hours_run_today = 0.0
            if "temp_derivative_hourly" in old_attrs and old_attrs["temp_derivative_hourly"] is not None:
                try:
                    self._temp_derivative = float(old_attrs["temp_derivative_hourly"])
                    self._derivative_smooth = self._temp_derivative
                except (ValueError, TypeError):
                    pass
            if "temp_projected_ahead" in old_attrs and old_attrs["temp_projected_ahead"] is not None:
                try:
                    self._temp_projected = float(old_attrs["temp_projected_ahead"])
                except (ValueError, TypeError):
                    pass
            if "heat_loss_measured_wk" in old_attrs and old_attrs["heat_loss_measured_wk"] is not None:
                try:
                    self._heat_loss_measured_wk = float(old_attrs["heat_loss_measured_wk"])
                except (ValueError, TypeError):
                    pass
            if "heat_loss_samples_count" in old_attrs and old_attrs["heat_loss_samples_count"] is not None:
                try:
                    self._heat_loss_samples_count = int(old_attrs["heat_loss_samples_count"])
                except (ValueError, TypeError):
                    pass
            if "dead_time_measured_hours" in old_attrs and old_attrs["dead_time_measured_hours"] is not None:
                try:
                    self._dead_time_measured_hours = float(old_attrs["dead_time_measured_hours"])
                except (ValueError, TypeError):
                    pass
            if "dead_time_samples_count" in old_attrs and old_attrs["dead_time_samples_count"] is not None:
                try:
                    self._dead_time_samples_count = int(old_attrs["dead_time_samples_count"])
                except (ValueError, TypeError):
                    pass
            if "model_error" in old_attrs and old_attrs["model_error"] is not None:
                try:
                    self._model_error = float(old_attrs["model_error"])
                except (ValueError, TypeError):
                    pass
            if "model_error_rms" in old_attrs and old_attrs["model_error_rms"] is not None:
                try:
                    self._model_error_rms = float(old_attrs["model_error_rms"])
                except (ValueError, TypeError):
                    pass
            if old_preset := old_attrs.get("preset_mode"):
                if old_preset == PRESET_AUTO and self._schedule_entity:
                    self._preset_mode = PRESET_AUTO
                elif old_preset in [PRESET_COMFORT, PRESET_ECO, PRESET_AWAY, PRESET_NONE]:
                    self._preset_mode = old_preset
                elif not self._schedule_entity and self._preset_mode == PRESET_AUTO:
                    self._preset_mode = PRESET_COMFORT
            if old_comfort := old_attrs.get("comfort_temp"):
                try:
                    self._comfort_temp = float(old_comfort)
                except (ValueError, TypeError):
                    pass

        # Restore internal histories and observer state from self-contained HA Store
        await self._async_restore_persisted_store()

        # Flush internal state on Home Assistant shutdown
        self.async_on_remove(
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._async_save_state_now)
        )

        # Track state changes
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._target_sensor], self._async_target_sensor_changed
            )
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._outdoor_sensor], self._async_outdoor_sensor_changed
            )
        )
        if self._off_peak_sensor:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._off_peak_sensor], self._async_off_peak_sensor_changed
                )
            )

        if self._observed_heater:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._observed_heater], self._async_observed_heater_changed
                )
            )

        if self._window_detection_sensor:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._window_detection_sensor], self._async_window_detection_sensor_changed
                )
            )

        if self._window_sensor:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._window_sensor], self._async_window_sensor_changed
                )
            )

        if self._weather_entity:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._weather_entity], self._async_weather_entity_changed
                )
            )

        if self._heater_entity and not self._dry_run:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._heater_entity], self._async_heater_entity_changed
                )
            )

        # Periodic control loop (every minute)
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._async_control_heating, timedelta(minutes=1)
            )
        )

        @callback
        def _async_startup(*_) -> None:
            """Initial sensor synchronization once Home Assistant is fully started."""
            self._async_read_sensors()
            self.hass.async_create_task(self._async_control_heating())

        if self.hass.is_running:
            _async_startup()
        else:
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _async_startup)

    async def async_will_remove_from_hass(self) -> None:
        """Persist internal model state and safely turn off relay on permanent removal/disable."""
        await self._async_save_state_now()

        if self.hass is not None and not self._dry_run and self._heater_entity:
            entry_id = self._entry.entry_id if self._entry is not None else self._unique_id
            domain_data = self.hass.data.get(DOMAIN, {}) if isinstance(self.hass.data, dict) else {}
            reloading_entries = (
                domain_data.get("_reloading_entries", set())
                if isinstance(domain_data, dict)
                else set()
            )
            is_reloading = entry_id is not None and entry_id in reloading_entries
            is_stopping = getattr(self.hass, "is_stopping", False) is True

            if not is_reloading and not is_stopping:
                st = self.hass.states.get(self._heater_entity)
                heater_is_on = st is not None and getattr(st, "state", None) == "on"
                fsm_running = self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]
                if fsm_running or heater_is_on:
                    domain = self._heater_entity.split(".")[0]
                    _LOGGER.warning(
                        "Thermostat %s is being unloaded/removed while heating (fsm=%s, relay=%s). "
                        "Turning off %s to avoid leaving the heater stuck ON "
                        "(configure a hardware auto-off watchdog on the relay as defense-in-depth).",
                        self._name,
                        self._fsm_state,
                        "on" if heater_is_on else "unknown/off",
                        self._heater_entity,
                    )
                    try:
                        await self.hass.services.async_call(
                            domain, "turn_off", {"entity_id": self._heater_entity}, blocking=False
                        )
                    except Exception as err:  # noqa: BLE001
                        _LOGGER.error(
                            "Failed to turn off heater entity %s during unload: %s",
                            self._heater_entity,
                            err,
                        )

        await super().async_will_remove_from_hass()

    @property
    def unique_id(self) -> str | None:
        """Return unique ID of the entity."""
        return self._unique_id

    @property
    def device_info(self) -> DeviceInfo | None:
        """Return device registry info for Home Assistant."""
        if self._unique_id:
            return DeviceInfo(
                identifiers={(DOMAIN, self._unique_id)},
                name=self._name,
                manufacturer="Nitrogene",
                model="PWM Thermodynamic Underfloor Thermostat",
                sw_version=INTEGRATION_VERSION,
            )
        return None

    @property
    def name(self) -> str:
        """Return name of the entity."""
        return self._name

    @callback
    def async_write_ha_state(self) -> None:
        """Write state and dispatch update signal to companion sensors."""
        super().async_write_ha_state()
        if self._coordinator:
            self._coordinator.async_notify_update()

    @property
    def current_temperature(self) -> float | None:
        """Return measured room ambient temperature."""
        return self._cur_temp

    @property
    def target_temperature(self) -> float | None:
        """Return target temperature."""
        return self._target_temp

    @property
    def preset_mode(self) -> str | None:
        """Return active preset mode."""
        return self._preset_mode

    @property
    def preset_modes(self) -> list[str]:
        """Return available preset modes (Auto is exposed only when a schedule is configured)."""
        if self._schedule_entity:
            return [PRESET_AUTO, PRESET_COMFORT, PRESET_ECO, PRESET_AWAY]
        return [PRESET_COMFORT, PRESET_ECO, PRESET_AWAY]

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Switch active preset mode (Auto, Comfort, Eco, Away)."""
        if preset_mode == self._preset_mode:
            return

        if preset_mode == PRESET_AUTO:
            if not self._schedule_entity:
                _LOGGER.warning("Auto preset requested but no schedule_entity is configured")
                return
            self._preset_mode = PRESET_AUTO
            now_utc = dt_util.utcnow()
            await self._async_refresh_schedule(now_utc, force=True)
            if any(self._schedule_blocks.values()):
                self._target_temp = resolve_schedule_temp_at(
                    now_utc,
                    self._schedule_blocks,
                    self._comfort_temp,
                    self._eco_temp,
                    self._away_temp,
                )
        elif preset_mode == PRESET_ECO:
            if self._preset_mode in [PRESET_COMFORT, PRESET_NONE]:
                self._comfort_temp = self._target_temp
            self._target_temp = self._eco_temp
            self._preset_mode = PRESET_ECO
        elif preset_mode == PRESET_AWAY:
            if self._preset_mode in [PRESET_COMFORT, PRESET_NONE]:
                self._comfort_temp = self._target_temp
            self._target_temp = self._away_temp
            self._preset_mode = PRESET_AWAY
        elif preset_mode in [PRESET_COMFORT, PRESET_NONE]:
            self._target_temp = self._comfort_temp
            self._preset_mode = PRESET_COMFORT
        else:
            _LOGGER.warning("Unrecognized preset mode: %s", preset_mode)
            return

        await self._async_control_heating()
        self.async_write_ha_state()

    @property
    def hvac_mode(self) -> HVACMode:
        """Return current HVAC mode."""
        return self._hvac_mode

    @property
    def hvac_action(self) -> HVACAction:
        """Return current thermodynamic action."""
        return self._hvac_action

    @property
    def extra_state_attributes(self) -> dict:
        """Return telemetry and diagnostic state attributes."""
        now = dt_util.utcnow()
        elapsed = (now - self._last_state_change).total_seconds()
        min_on_rem = 0
        min_off_rem = 0
        if self._fsm_state == FSM_RUNNING_MIN_LOCK:
            min_on_rem = max(0, int(self._min_cycle_duration.total_seconds() - elapsed))
        elif self._fsm_state == FSM_WAITING_MIN_OFF:
            min_off_rem = max(0, int(self._min_off_duration.total_seconds() - elapsed))

        off_peak_active = False
        if self._off_peak_sensor:
            st = self.hass.states.get(self._off_peak_sensor)
            off_peak_active = st is not None and st.state == "on"

        window_detection_active = self._window_detection_enabled
        if self._window_detection_sensor:
            st_w = self.hass.states.get(self._window_detection_sensor)
            if st_w and st_w.state not in ["unknown", "unavailable"]:
                window_detection_active = st_w.state == "on"

        run_hours = self._total_heating_hours_today

        return {
            "dry_run": self._dry_run,
            "simulated_heater_state": self._simulated_heater_state,
            "decision_reason": self._decision_reason,
            "observed_heater": self._observed_heater,
            "fsm_state": self._fsm_state,
            "outdoor_temperature": self._outdoor_temp,
            "dead_time_hours": self._dead_time,
            ATTR_EFFECTIVE_DEAD_TIME_HOURS: self._effective_dead_time,
            ATTR_DEAD_TIME_MEASURED_HOURS: self._dead_time_measured_hours,
            ATTR_DEAD_TIME_SAMPLES_COUNT: self._dead_time_samples_count,
            "auto_calibrate_dead_time": self._auto_calibrate_dead_time,
            ATTR_KALATA_PROCESS_NOISE: self._kalata_process_noise,
            "outdoor_precharge_max_temp": self._outdoor_precharge_max_temp,
            ATTR_OFF_PEAK_COMFORT_MARGIN: self._off_peak_comfort_margin,
            "comfort_safety_deficit": self._comfort_safety_deficit,
            "temp_derivative_hourly": round(self._derivative_smooth, 3),
            "temp_projected_ahead": (
                round(self._temp_projected, 2) if self._temp_projected is not None else None
            ),
            "temp_predicted_for_now": self._temp_predicted_for_now,
            "model_error": self._model_error,
            ATTR_MODEL_ERROR_RMS: self._model_error_rms,
            ATTR_RULE_B_THRESHOLD: self._current_rule_b_threshold,
            "rule_b_min_threshold": self._rule_b_min_threshold,
            "heat_loss_factor_wk": self._heat_loss,
            ATTR_EFFECTIVE_HEAT_LOSS_WK: self._effective_heat_loss,
            "thermal_capacity_kwh_k": self._effective_thermal_capacity_kwh_k(),
            "auto_calibrate_heat_loss": self._auto_calibrate_heat_loss,
            ATTR_HEAT_LOSS_CONFIDENCE_SAMPLES: self._heat_loss_confidence_samples,
            "compressor_power_watts": self._power_watts,
            ATTR_SLAB_POWER_W: self._slab_power_w,
            ATTR_HEAT_LOSS_POWER_W: self._heat_loss_power_w,
            ATTR_RESIDUAL_POWER_W: self._residual_power_w,
            ATTR_DEMAND_CURVE_TIER: self._demand_curve_tier,
            "active_model": self._active_model_id,
            "shadow_models": list(self._shadow_models.keys()),
            "slab_temp_est": self._slab_temp_est,
            "free_gain_w": self._free_gain_w,
            "heating_hours_done_today": round(run_hours, 2),
            "window_detection_active": window_detection_active,
            "window_open_detected": self._window_open,
            CONF_POST_AIRING_RECOVERY_MINUTES: self._post_airing_recovery_minutes,
            CONF_POST_AIRING_RECOVERY_TOLERANCE: self._post_airing_recovery_tolerance,
            "heat_loss_measured_wk": self._heat_loss_measured_wk,
            "heat_loss_samples_count": self._heat_loss_samples_count,
            "comfort_temp": self._comfort_temp,
            "eco_temp": self._eco_temp,
            "away_temp": self._away_temp,
            "stagger_delay_sec": MULTI_ZONE_STARTUP_COOLDOWN_SECONDS,
            "peak_max_run_duration_min": int(self._peak_max_run_duration.total_seconds() // 60),
            "compressor_cycles_today": self._cycles_today,
            "max_cycles_budget": self._max_cycles,
            ATTR_COUNTERS_DATE: str(dt_util.now().date()),
            "min_cycle_lock_remaining_sec": min_on_rem,
            "min_off_lock_remaining_sec": min_off_rem,
            "off_peak_active": off_peak_active,
            "heures_creuses_active": off_peak_active,
            CONF_WEATHER_ENTITY: self._weather_entity,
            ATTR_FORECAST_OUTDOOR_TEMP_24H: (
                round(self._forecast_outdoor_temp_24h, 2)
                if self._forecast_outdoor_temp_24h is not None
                else None
            ),
            ATTR_WEATHER_OUTAGE_FALLBACK_ACTIVE: self._weather_outage_fallback_active,
            ATTR_SENSOR_STALE: self._sensor_stale,
            CONF_SENSOR_STALE_TIMEOUT_MINUTES: self._sensor_stale_timeout_minutes,
            CONF_MAX_CONTINUOUS_RUN_MINUTES: self._max_continuous_run_minutes,
            CONF_THERMAL_RUNAWAY_DERIVATIVE: self._thermal_runaway_derivative,
            CONF_HARD_OVERSHOOT_MARGIN: self._hard_overshoot_margin,
            ATTR_NEXT_TRANSITION_TIME: (
                self._next_transition_time.isoformat() if self._next_transition_time else None
            ),
            ATTR_NEXT_TRANSITION_TYPE: self._next_transition_type,
            ATTR_NEXT_TRANSITION_REASON: self._next_transition_reason,
            ATTR_EARLIEST_TRANSITION_TIME: (
                self._earliest_transition_time.isoformat() if self._earliest_transition_time else None
            ),
            ATTR_SCHEDULE_ENTITY: self._schedule_entity,
            ATTR_NEXT_SCHEDULE_CHANGE: (
                self._next_schedule_change.isoformat() if self._next_schedule_change else None
            ),
            ATTR_NEXT_SCHEDULE_TEMP: self._next_schedule_temp,
            ATTR_FAULT_LATCHED: self._fault_latched,
        }

    async def async_set_temperature(self, **kwargs) -> None:
        """Adjust target temperature setpoint (exits Auto preset as a manual override)."""
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is not None:
            self._target_temp = float(temp)
            if self._preset_mode == PRESET_AUTO:
                self._preset_mode = PRESET_NONE
            if self._preset_mode in [PRESET_COMFORT, PRESET_NONE]:
                self._comfort_temp = self._target_temp
            await self._async_control_heating()
            self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Change HVAC mode (Heat / Off) under the control lock to prevent race conditions."""
        # Update mode immediately so any in-flight control loop awaiting an external service
        # observes HVACMode.OFF before issuing a turn_on command.
        self._hvac_mode = hvac_mode
        async with self._control_lock:
            self._hvac_mode = hvac_mode
            if hvac_mode == HVACMode.OFF:
                if self._fault_latched is not None or self._consecutive_actuator_failures > 0:
                    _LOGGER.info(
                        "Thermostat %s: latched safety fault (%s) acknowledged and cleared via HVACMode.OFF.",
                        self._name,
                        self._fault_latched,
                    )
                    self._fault_latched = None
                    self._consecutive_actuator_failures = 0
                    self._thermal_runaway_start_time = None
                    self._schedule_state_save()
                self._decision_key = DECISION_OFF
                self._decision_reason = "Thermostat is turned off (HVACMode.OFF)"
                await self._async_stop_heating_safe()
            else:
                await self._async_control_heating_locked()
            self.async_write_ha_state()

    @staticmethod
    def _extract_state_timestamp(state: Any) -> datetime | None:
        """Return the freshest valid timestamp (last_reported, fallback last_updated) from a HA state."""
        if state is None or getattr(state, "state", None) in ["unknown", "unavailable"]:
            return None
        lr = getattr(state, "last_reported", None)
        if isinstance(lr, datetime):
            return lr
        lu = getattr(state, "last_updated", None)
        if isinstance(lu, datetime):
            return lu
        return None

    def _refresh_sensor_timestamp(
        self, entity_id: str | None, current_ts: datetime | None
    ) -> datetime | None:
        """Refresh cached sensor timestamp when HA reports a newer state_reported or state_changed time."""
        if not entity_id or self.hass is None:
            return current_ts
        st = self.hass.states.get(entity_id)
        ts = self._extract_state_timestamp(st)
        if ts is not None and (current_ts is None or ts > current_ts):
            return ts
        return current_ts

    @callback
    def _async_target_sensor_changed(self, event) -> None:
        """Handle ambient temperature sensor state change."""
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in ["unknown", "unavailable"]:
            return
        try:
            self._cur_temp = float(new_state.state)
            now_utc = dt_util.utcnow()
            self._cur_temp_ts = self._extract_state_timestamp(new_state) or now_utc
            self._update_trajectory_projection(now_utc)
            self._check_window_open_state(now_utc)
            self._schedule_state_save()
            self.async_write_ha_state()
        except (ValueError, TypeError):
            pass

    @callback
    def _async_outdoor_sensor_changed(self, event) -> None:
        """Handle outdoor temperature / weather forecast sensor state change."""
        new_state = event.data.get("new_state")
        if new_state is None or getattr(new_state, "state", None) in ["unknown", "unavailable"]:
            return
        try:
            self._outdoor_temp = float(new_state.state)
            self._outdoor_temp_ts = self._extract_state_timestamp(new_state) or dt_util.utcnow()
            self._schedule_state_save()
            self.async_write_ha_state()
        except (ValueError, TypeError):
            pass

    @callback
    def _async_off_peak_sensor_changed(self, event) -> None:
        """Handle Off-Peak tariff sensor state change."""
        self.async_write_ha_state()

    @callback
    def _async_observed_heater_changed(self, event) -> None:
        """Passive listener for observed heater state in Shadow / Digital Twin Mode."""
        new_state = event.data.get("new_state")
        if new_state is not None:
            _LOGGER.debug(
                "[SHADOW OBSERVER] Observed heater %s changed to %s",
                self._observed_heater,
                new_state.state,
            )

    @callback
    def _async_heater_entity_changed(self, event) -> None:
        """Handle physical heater switch state change for active reconciliation."""
        new_state = event.data.get("new_state")
        if new_state is None:
            return
        if new_state.state == "on" and self._fsm_state in [FSM_IDLE, FSM_WAITING_MIN_OFF]:
            _LOGGER.warning(
                "Thermostat %s: heater entity %s turned ON unexpectedly while FSM state is %s. Scheduling reconciliation cutoff.",
                self._name,
                self._heater_entity,
                self._fsm_state,
            )
            self.hass.async_create_task(self._async_reconcile_unexpected_heater_on())
        elif new_state.state == "off" and self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
            if self._reconcile_rejected_or_stopped_heater(dt_util.utcnow(), force=True):
                self.async_write_ha_state()

    async def _async_reconcile_unexpected_heater_on(self) -> None:
        """Stop an unexpectedly energized heater under the control lock."""
        async with self._control_lock:
            await self._async_stop_heating_safe()

    def _reconcile_rejected_or_stopped_heater(self, now: datetime, force: bool = False) -> bool:
        """Reconcile FSM if the physical heater rejected a turn_on command or turned off externally."""
        if self._dry_run or not self._heater_entity:
            return False
        if self._fsm_state not in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
            return False

        if not force:
            st = self.hass.states.get(self._heater_entity) if self.hass else None
            if st is None or getattr(st, "state", None) != "off":
                return False

        ref_start = self._cycle_start_time or self._last_state_change
        elapsed_run = (now - ref_start).total_seconds()
        if not force and elapsed_run < 5.0:
            return False

        res = reconcile_external_heater_off(
            elapsed_run_sec=elapsed_run,
            cycles_today=self._cycles_today,
            hours_run_today=self._hours_run_today,
            has_cycle_start=self._cycle_start_time is not None,
            now=now,
            zone_name=self._name,
            heater_entity=self._heater_entity,
        )
        self._fsm_state = res["fsm_state"]
        self._cycles_today = res["cycles_today"]
        self._hours_run_today = res["hours_run_today"]
        self._cycle_start_time = res["cycle_start_time"]
        if res["last_state_change"] is not None:
            self._last_state_change = res["last_state_change"]
        self._hvac_action = HVACAction.IDLE
        self._simulated_heater_state = False

        if res.get("early_cutoff"):
            self._consecutive_actuator_failures += 1
            if self._consecutive_actuator_failures >= MAX_CONSECUTIVE_ACTUATOR_FAILURES:
                self._fault_latched = DECISION_ACTUATOR_FAULT
                self._decision_key = DECISION_ACTUATOR_FAULT
                self._decision_reason = (
                    f"Actuator fault latched after {self._consecutive_actuator_failures} consecutive "
                    "early cutoffs/rejections: switch thermostat OFF then HEAT to acknowledge."
                )
                _LOGGER.error(
                    "Thermostat %s: %s",
                    self._name,
                    self._decision_reason,
                )
        else:
            self._consecutive_actuator_failures = 0

        self._schedule_state_save()
        return True

    @callback
    def _async_window_detection_sensor_changed(self, event) -> None:
        """Immediate reaction to window detection master switch toggle."""
        new_state = event.data.get("new_state")
        if new_state is not None:
            _LOGGER.debug(
                "Window detection switch %s toggled to %s",
                self._window_detection_sensor,
                new_state.state,
            )
            if new_state.state != "on":
                self._window_open = False
                self._window_open_time = None
            self.hass.async_create_task(self._async_control_heating())

    @callback
    def _async_window_sensor_changed(self, event) -> None:
        """Immediate reaction to physical contact window sensor state change."""
        new_state = event.data.get("new_state")
        if new_state is not None:
            self._window_open = new_state.state == "on"
            self._window_open_time = dt_util.utcnow() if self._window_open else None
            if self._window_open:
                self._last_window_open_ts = self._window_open_time
            _LOGGER.info(
                "Physical window sensor %s : %s",
                self._window_sensor,
                "OPEN" if self._window_open else "CLOSED",
            )
            self.hass.async_create_task(self._async_control_heating())

    @callback
    def _async_weather_entity_changed(self, event: Any) -> None:
        """Handle weather entity state change, invalidate forecast cache, and trigger regulation."""
        self._weather_forecast_cache_ts = None
        self.hass.async_create_task(self._async_control_heating())

    async def _async_get_weather_hourly_forecast(self, now_utc: datetime) -> list[tuple[datetime, float]]:
        """Fetch 24-hour hourly forecast curve from weather service (with 15-min TTL cache & persistence)."""
        if not self._weather_entity:
            return []

        if (
            self._weather_forecast_cache_ts is not None
            and self._weather_forecast_curve
            and (now_utc - self._weather_forecast_cache_ts).total_seconds() < WEATHER_FORECAST_CACHE_TTL_SECONDS
        ):
            return self._weather_forecast_curve

        st_weather = self.hass.states.get(self._weather_entity)
        forecast_list: list[dict[str, Any]] = []
        if st_weather and st_weather.state not in ["unknown", "unavailable"]:
            if self.hass.services.has_service("weather", "get_forecasts"):
                try:
                    response = await self.hass.services.async_call(
                        "weather",
                        "get_forecasts",
                        {"entity_id": self._weather_entity, "type": "hourly"},
                        blocking=True,
                        return_response=True,
                    )
                    if response and self._weather_entity in response:
                        forecast_list = response[self._weather_entity].get("forecast") or []
                except Exception as err:
                    _LOGGER.debug("weather.get_forecasts call failed: %s", err)

            if not forecast_list and "forecast" in st_weather.attributes:
                forecast_list = st_weather.attributes.get("forecast") or []

        parsed_curve: list[tuple[datetime, float]] = []
        horizon_dt = now_utc + timedelta(hours=24)
        for idx, entry in enumerate(forecast_list):
            if "temperature" not in entry or entry["temperature"] is None:
                continue
            try:
                temp_val = float(entry["temperature"])
            except (ValueError, TypeError):
                continue
            entry_time = entry.get("datetime")
            if entry_time is not None:
                parsed_time = dt_util.parse_datetime(str(entry_time))
                if parsed_time is not None:
                    ts_utc = parsed_time.astimezone(UTC) if parsed_time.tzinfo else parsed_time.replace(tzinfo=UTC)
                    if ts_utc < now_utc - timedelta(hours=1) or ts_utc > horizon_dt:
                        continue
                    parsed_curve.append((ts_utc, temp_val))
                    if len(parsed_curve) >= 24:
                        break
                    continue
            parsed_curve.append((now_utc + timedelta(hours=idx), temp_val))
            if len(parsed_curve) >= 24:
                break

        if not parsed_curve and forecast_list:
            for idx, entry in enumerate(forecast_list[:24]):
                if "temperature" in entry and entry["temperature"] is not None:
                    try:
                        parsed_curve.append((now_utc + timedelta(hours=idx), float(entry["temperature"])))
                    except (ValueError, TypeError):
                        continue

        if parsed_curve:
            self._weather_forecast_curve = parsed_curve
            self._weather_forecast_cache_ts = now_utc
            return parsed_curve

        # Weather API outage: reuse persisted forecast curve if >= 6 future hours remain
        future_cached = [
            (ts, val) for ts, val in self._weather_forecast_curve if ts >= now_utc - timedelta(hours=1)
        ]
        if len(future_cached) >= 6:
            return future_cached
        return []

    def _record_outdoor_history(self, now_utc: datetime) -> None:
        """Record at most one outdoor temperature sample per hour over a rolling 24h window."""
        if self._outdoor_temp is None or self._outdoor_sensor_stale:
            return
        cutoff = now_utc - timedelta(hours=24)
        self._outdoor_history_24h = [(t, v) for t, v in self._outdoor_history_24h if t >= cutoff]
        if not self._outdoor_history_24h or (now_utc - self._outdoor_history_24h[-1][0]).total_seconds() >= 3600:
            self._outdoor_history_24h.append((now_utc, float(self._outdoor_temp)))

    def _record_slab_energy_pulse(self, now_utc: datetime) -> None:
        """Accumulate compressor injected energy (kWh) for Mode A 24h heat-loss calibration."""
        if self._is_calibration_heater_active():
            ref_ts = self._last_energy_tick_ts or self._cycle_start_time or now_utc
            dt_hours = max(0.0, (now_utc - ref_ts).total_seconds() / 3600.0)
            if 0.0 < dt_hours <= 4.0:
                kwh = (self._power_watts / 1000.0) * dt_hours
                if kwh > 0.0:
                    self._cumulative_injected_kwh += kwh
            self._last_energy_tick_ts = now_utc
        else:
            self._last_energy_tick_ts = None

    def _effective_thermal_capacity_kwh_k(self) -> float:
        """Return effective room+slab thermal capacity C_eff in kWh/K (preferring active model)."""
        if self._active_model_capacity_kwh_k is not None:
            return max(MIN_EFFECTIVE_THERMAL_CAPACITY_KWH_K, self._active_model_capacity_kwh_k)
        return max(MIN_EFFECTIVE_THERMAL_CAPACITY_KWH_K, self._thermal_capacity_kwh_k)

    async def _async_refresh_schedule(self, now_utc: datetime, force: bool = False) -> None:
        """Fetch and cache weekly schedule blocks via schedule.get_schedule (15-min TTL)."""
        if not self._schedule_entity or self.hass is None:
            return
        if (
            not force
            and self._schedule_cache_ts is not None
            and (now_utc - self._schedule_cache_ts).total_seconds() < WEATHER_FORECAST_CACHE_TTL_SECONDS
        ):
            return
        try:
            response = await self.hass.services.async_call(
                "schedule",
                "get_schedule",
                {},
                target={"entity_id": self._schedule_entity},
                blocking=True,
                return_response=True,
            )
            if isinstance(response, dict) and self._schedule_entity in response:
                self._schedule_blocks = parse_schedule_blocks(response[self._schedule_entity])
                self._schedule_cache_ts = now_utc
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Failed to fetch schedule for %s: %s",
                self._schedule_entity,
                err,
            )

    async def _async_build_hourly_demand_curve(self, now_utc: datetime) -> tuple[list[float], str]:
        """Build 24h hourly thermal demand curve (kW per hour) using strict 3-tier fallback cascade."""
        forecast_curve = await self._async_get_weather_hourly_forecast(now_utc)
        curve_kw, tier, avg_ext, outage_active = build_hourly_demand_curve(
            target_temp=self._target_temp,
            effective_heat_loss_wk=self._effective_heat_loss,
            effective_capacity_kwh_k=self._effective_thermal_capacity_kwh_k(),
            forecast_curve=forecast_curve,
            outdoor_temp=self._outdoor_temp,
            outdoor_sensor_stale=self._outdoor_sensor_stale,
            outdoor_history_24h=self._outdoor_history_24h,
            derivative_smooth=self._derivative_smooth,
        )
        self._forecast_outdoor_temp_24h = avg_ext
        self._weather_outage_fallback_active = outage_active
        if tier == DEMAND_CURVE_TIER_WEATHER_API and forecast_curve:
            temps = [val for _, val in forecast_curve]
            while len(temps) < 24:
                temps.append(temps[-1])
            self._last_hourly_outdoor_temps: list[float] | None = temps[:24]
        elif self._outdoor_temp is not None and not self._outdoor_sensor_stale:
            self._last_hourly_outdoor_temps = [float(self._outdoor_temp)] * 24
        else:
            self._last_hourly_outdoor_temps = None
        return curve_kw, tier

    @staticmethod
    def _integrate_demand_curve_kwh(curve_kw: list[float], hours: float) -> float:
        """Integrate hourly power demand curve (kW) over a fractional horizon in hours."""
        return integrate_demand_curve_kwh(curve_kw, hours)

    @staticmethod
    def _today_start_utc(now_utc: datetime) -> datetime:
        """Return the UTC timestamp corresponding to local midnight at the start of today."""
        now_local = dt_util.as_local(now_utc)
        midnight_local = datetime(
            now_local.year, now_local.month, now_local.day, tzinfo=now_local.tzinfo
        )
        return dt_util.as_utc(midnight_local)

    @property
    def _total_heating_hours_today(self) -> float:
        """Total cumulative heating run hours today (including post-midnight portion of active cycle)."""
        total = self._hours_run_today
        if self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL] and self._cycle_start_time:
            now = dt_util.utcnow()
            effective_start = max(self._cycle_start_time, self._today_start_utc(now))
            total += max(0.0, (now - effective_start).total_seconds()) / 3600.0
        return total

    def _check_window_open_state(self, now_utc: datetime) -> None:
        """Evaluate open window / ventilation detection state."""
        window_detection_active = self._window_detection_enabled
        if self._window_detection_sensor:
            st_w = self.hass.states.get(self._window_detection_sensor)
            if st_w and st_w.state not in ["unknown", "unavailable"]:
                window_detection_active = st_w.state == "on"

        phys_state: str | None = None
        if self._window_sensor:
            st_ws = self.hass.states.get(self._window_sensor)
            if st_ws and st_ws.state not in ["unknown", "unavailable"]:
                phys_state = st_ws.state

        res = evaluate_window_open_state(
            now_utc=now_utc,
            window_detection_active=window_detection_active,
            physical_window_state=phys_state,
            has_physical_sensor=bool(self._window_sensor),
            window_open=self._window_open,
            window_open_time=self._window_open_time,
            last_window_open_ts=self._last_window_open_ts,
            window_timeout=self._window_timeout,
            window_drop_threshold=self._window_drop_threshold,
            derivative_smooth=self._derivative_smooth,
            cur_temp=self._cur_temp,
            temp_history=self._temp_history,
        )
        self._window_open = res["window_open"]
        self._window_open_time = res["window_open_time"]
        self._last_window_open_ts = res["last_window_open_ts"]
        self._handle_window_recovery_state(now_utc)

    def _handle_window_recovery_state(self, now: datetime) -> None:
        """Arm or clear post-airing recovery damping on window closure and early convergence."""
        res = update_window_recovery_state(
            now=now,
            was_window_open=self._was_window_open,
            window_open=self._window_open,
            window_recovery_until=self._window_recovery_until,
            post_airing_recovery_minutes=self._post_airing_recovery_minutes,
            post_airing_recovery_tolerance=self._post_airing_recovery_tolerance,
            cur_temp=self._cur_temp,
            filtered_temp=self._filtered_temp,
            pre_airing_temp=self._pre_airing_temp,
        )
        self._was_window_open = res["was_window_open"]
        self._window_recovery_until = res["window_recovery_until"]
        self._pre_airing_temp = res["pre_airing_temp"]
        self._filtered_temp = res["filtered_temp"]
        if res["reset_derivative"]:
            self._temp_derivative = 0.0
            self._derivative_smooth = 0.0
        if res["update_observer_ts"]:
            self._observer_last_update = now

    def _apply_model_snapshot(self, snap: ModelSnapshot) -> None:
        """Apply telemetry and state estimates from a ModelSnapshot to the thermostat."""
        if snap.filtered_temp is not None:
            self._filtered_temp = snap.filtered_temp
        if snap.derivative_hourly is not None:
            self._derivative_smooth = snap.derivative_hourly
            self._temp_derivative = snap.derivative_hourly
        if snap.projected_temp is not None:
            self._temp_projected = snap.projected_temp
        self._temp_predicted_for_now = snap.predicted_for_now
        self._model_error = snap.model_error
        self._model_error_rms = snap.model_error_rms
        self._slab_temp_est = snap.slab_temp_est
        self._slab_power_w = snap.slab_power_w
        self._heat_loss_power_w = snap.heat_loss_power_w
        self._residual_power_w = snap.residual_power_w
        if snap.effective_capacity_kwh_k is not None:
            self._active_model_capacity_kwh_k = snap.effective_capacity_kwh_k
        if snap.effective_heat_loss_wk is not None:
            self._effective_heat_loss = snap.effective_heat_loss_wk
        if snap.effective_dead_time_hours is not None:
            self._effective_dead_time = snap.effective_dead_time_hours
        self._free_gain_w = snap.free_gain_w

    def _update_trajectory_projection(self, now: datetime) -> None:
        """Delegate state estimation and trajectory projection to the active thermal model."""
        if self._cur_temp is None:
            return

        # Deduplication guard: ignore sub-second duplicate calls (< 1 second)
        if self._observer_last_update is not None:
            if (now - self._observer_last_update).total_seconds() < 1.0:
                return

        # Maintain 15-minute history window for rapid thermal drop / ventilation detection
        self._temp_history.append((now, self._cur_temp))
        cutoff_15m = now - timedelta(minutes=15)
        self._temp_history = [(t, v) for t, v in self._temp_history if t >= cutoff_15m]

        self._handle_window_recovery_state(now)

        obs = self._build_model_observation(now)

        # Update any passive shadow models configured for parallel comparison
        for mid, smodel in self._shadow_models.items():
            self._shadow_snapshots[mid] = smodel.update(obs)

        # Always delegate active observer to the configured pluggable model
        snap = self._active_model.update(obs)
        self._apply_model_snapshot(snap)
        self._observer_last_update = now
        self._schedule_state_save()

    def _async_read_sensors(self) -> None:
        """Synchronize states from configured sensors."""
        st_in = self.hass.states.get(self._target_sensor)
        if st_in and getattr(st_in, "state", None) not in ["unknown", "unavailable"]:
            try:
                self._cur_temp = float(st_in.state)
                now_utc = dt_util.utcnow()
                if self._cur_temp_ts is None:
                    self._cur_temp_ts = self._extract_state_timestamp(st_in) or now_utc
                self._update_trajectory_projection(now_utc)
                self._check_window_open_state(now_utc)
            except (ValueError, TypeError):
                pass

        st_out = self.hass.states.get(self._outdoor_sensor)
        if st_out and getattr(st_out, "state", None) not in ["unknown", "unavailable"]:
            try:
                self._outdoor_temp = float(st_out.state)
                if self._outdoor_temp_ts is None:
                    self._outdoor_temp_ts = self._extract_state_timestamp(st_out) or dt_util.utcnow()
            except (ValueError, TypeError):
                pass

    async def _async_control_heating(self, now: datetime | None = None) -> None:
        """Main algorithmic loop serialized by _control_lock."""
        async with self._control_lock:
            await self._async_control_heating_locked(now=now)

    async def _async_control_heating_locked(self, now: datetime | None = None) -> None:
        """Execute thermodynamic control loop while holding _control_lock."""
        now_utc = dt_util.utcnow()

        # Midnight daily mechanical cycle counter reset (evaluated unconditionally regardless of mode)
        today = dt_util.now().date()
        if today != self._last_day_reset:
            self._hours_run_today = 0.0
            self._cycles_today = 0
            self._last_day_reset = today
            _LOGGER.info("Midnight daily cycle counters reset for %s", self.name)

        if self._hvac_mode == HVACMode.OFF:
            self._decision_key = DECISION_OFF
            self._decision_reason = "Thermostat is turned off (HVACMode.OFF)"
            # If compressor is in running state, ensure safe shutdown once min cycle is fulfilled
            if self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
                await self._async_stop_heating_safe()
                self.async_write_ha_state()
            return

        # Update FSM state transitions based on elapsed lock durations
        elapsed = (now_utc - self._last_state_change).total_seconds()
        if self._fsm_state == FSM_RUNNING_MIN_LOCK and elapsed >= self._min_cycle_duration.total_seconds():
            self._fsm_state = FSM_RUNNING_NORMAL

        if self._fsm_state == FSM_WAITING_MIN_OFF and elapsed >= self._min_off_duration.total_seconds():
            self._fsm_state = FSM_IDLE

        if self._fault_latched is not None:
            self._decision_key = self._fault_latched
            self._decision_reason = (
                f"Safety fault latched ({self._fault_latched}): "
                "switch thermostat OFF then HEAT to acknowledge."
            )
            await self._async_stop_heating_safe()
            return

        # Check Stale Sensor Watchdog (Indoor & Outdoor)
        self._sensor_stale = False
        self._outdoor_sensor_stale = False
        if self._sensor_stale_timeout_minutes > 0:
            self._cur_temp_ts = self._refresh_sensor_timestamp(
                self._target_sensor, self._cur_temp_ts
            )
            if self._cur_temp_ts is not None and isinstance(self._cur_temp_ts, datetime):
                elapsed_stale_sec = (now_utc - self._cur_temp_ts).total_seconds()
                if isinstance(elapsed_stale_sec, (int, float)) and elapsed_stale_sec >= (
                    self._sensor_stale_timeout_minutes * 60
                ):
                    self._sensor_stale = True

            self._outdoor_temp_ts = self._refresh_sensor_timestamp(
                self._outdoor_sensor, self._outdoor_temp_ts
            )
            if self._outdoor_temp_ts is not None and isinstance(self._outdoor_temp_ts, datetime):
                elapsed_out_sec = (now_utc - self._outdoor_temp_ts).total_seconds()
                if isinstance(elapsed_out_sec, (int, float)) and elapsed_out_sec >= (
                    self._sensor_stale_timeout_minutes * 60
                ):
                    self._outdoor_sensor_stale = True

        # 1. Evaluate effective dead time theta (only for models supporting online calibration)
        self._effective_dead_time = self._dead_time
        if (
            self._active_model.supports_online_calibration
            and self._auto_calibrate_dead_time
            and self._dead_time_measured_hours is not None
            and self._dead_time_samples_count >= DEAD_TIME_MIN_SAMPLES
        ):
            min_d = round((1.0 - DEAD_TIME_MAX_DEVIATION) * self._dead_time, 2)
            max_d = round((1.0 + DEAD_TIME_MAX_DEVIATION) * self._dead_time, 2)
            self._effective_dead_time = round(
                max(min_d, min(max_d, self._dead_time_measured_hours)), 2
            )

        # 2. Sync Mode A/B calibration and update state observer / trajectory projection
        self._active_model.sync_calibration(
            effective_heat_loss_wk=self._effective_heat_loss,
            effective_dead_time_hours=self._effective_dead_time,
        )
        self._update_trajectory_projection(now_utc)

        # 3. Evaluate ventilation / window open state (using updated _temp_history and _derivative_smooth)
        self._check_window_open_state(now_utc)

        # 4. Mode B Soft Self-Adaptation: only for models supporting online calibration
        if self._active_model.supports_online_calibration:
            self._effective_heat_loss = self._heat_loss
            if (
                self._auto_calibrate_heat_loss
                and self._heat_loss_measured_wk is not None
                and self._heat_loss_samples_count >= AUTO_CALIBRATE_MIN_SAMPLES
            ):
                if self._heat_loss_samples_count >= self._heat_loss_confidence_samples:
                    # Enforce realistic lower bound (>= 50% of configured baseline H, and >= MIN_HEAT_LOSS_WK)
                    min_h_floor = max(MIN_HEAT_LOSS_WK, round(MIN_HEAT_LOSS_RATIO * self._heat_loss, 1))
                    self._effective_heat_loss = round(
                        max(min_h_floor, self._heat_loss_measured_wk), 1
                    )
                else:
                    # Soft progressive adaptation (clamped within +/-20% of baseline)
                    min_h = round((1.0 - AUTO_CALIBRATE_MAX_DEVIATION) * self._heat_loss, 1)
                    max_h = round((1.0 + AUTO_CALIBRATE_MAX_DEVIATION) * self._heat_loss, 1)
                    self._effective_heat_loss = round(
                        max(min_h, min(max_h, self._heat_loss_measured_wk)), 1
                    )
            self._active_model.sync_calibration(
                effective_heat_loss_wk=self._effective_heat_loss,
                effective_dead_time_hours=self._effective_dead_time,
            )

        # 5. Check Off-Peak tariff active state
        off_peak_active = False
        if self._off_peak_sensor:
            st = self.hass.states.get(self._off_peak_sensor)
            off_peak_active = st is not None and st.state == "on"

        # 6. Record outdoor persistence history & injected energy
        self._record_outdoor_history(now_utc)
        self._record_slab_energy_pulse(now_utc)

        # 7. Refresh 24h weather forecast curve & optional weekly schedule
        _hourly_curve_kw, self._demand_curve_tier = await self._async_build_hourly_demand_curve(now_utc)
        target_temp_fn = None
        if self._schedule_entity:
            await self._async_refresh_schedule(now_utc)
            if any(self._schedule_blocks.values()):
                self._next_schedule_change, self._next_schedule_temp = find_next_schedule_transition(
                    now_utc,
                    self._schedule_blocks,
                    self._comfort_temp,
                    self._eco_temp,
                    self._away_temp,
                )
                if self._preset_mode == PRESET_AUTO:
                    self._target_temp = resolve_schedule_temp_at(
                        now_utc,
                        self._schedule_blocks,
                        self._comfort_temp,
                        self._eco_temp,
                        self._away_temp,
                    )
                    blocks_ref = self._schedule_blocks
                    c_t, e_t, a_t = self._comfort_temp, self._eco_temp, self._away_temp

                    def target_temp_fn(offset_h: float) -> float:
                        return resolve_schedule_temp_at(
                            now_utc + timedelta(hours=offset_h),
                            blocks_ref,
                            c_t,
                            e_t,
                            a_t,
                        )

        # Resolve Off-Peak window boundaries for unified horizon scheduling
        t_hc_end = self._resolve_off_peak_end(now_utc) if off_peak_active else None
        t_next_hc = self._find_scheduled_off_peak_start(now_utc) if not off_peak_active else None
        hours_until_next_hc = (
            max(0.0, (t_next_hc - now_utc).total_seconds() / 3600.0)
            if t_next_hc is not None
            else 24.0
        )
        self._scheduled_off_peak_start_time = None

        # 9. Unified HC/HP 100% Trajectory-Driven Decision Engine
        should_heat = False
        outdoor_ref = (
            self._forecast_outdoor_temp_24h
            if self._forecast_outdoor_temp_24h is not None
            else (
                self._outdoor_temp
                if (self._outdoor_temp is not None and not self._outdoor_sensor_stale)
                else None
            )
        )

        model_obs = self._build_model_observation(now_utc)
        decision = evaluate_heating_strategy(
            StrategyContext(
                now_utc=now_utc,
                cur_temp=self._cur_temp,
                target_temp=self._target_temp,
                projected_temp=self._temp_projected,
                derivative_smooth=self._derivative_smooth or 0.0,
                model_error_rms=self._model_error_rms,
                effective_dead_time=self._effective_dead_time,
                outdoor_ref=outdoor_ref,
                off_peak_active=off_peak_active,
                t_hc_end=t_hc_end,
                hours_until_next_hc=hours_until_next_hc,
                fsm_state=self._fsm_state,
                cycle_start_time=self._cycle_start_time,
                last_stop_time=self._last_stop_time,
                last_stop_decision_key=self._last_stop_decision_key,
                min_cycle_duration=self._min_cycle_duration,
                min_off_duration=self._min_off_duration,
                peak_max_run_duration=self._peak_max_run_duration,
                max_continuous_run_minutes=self._max_continuous_run_minutes,
                off_peak_comfort_margin=self._off_peak_comfort_margin,
                outdoor_precharge_max_temp=self._outdoor_precharge_max_temp,
                comfort_safety_deficit=self._comfort_safety_deficit,
                rule_b_min_threshold=self._rule_b_min_threshold,
                hard_overshoot_margin=self._hard_overshoot_margin,
                sensor_stale=self._sensor_stale,
                cur_temp_ts=self._cur_temp_ts,
                sensor_stale_timeout_minutes=self._sensor_stale_timeout_minutes,
                window_open=self._window_open,
                in_recovery=bool(self._window_recovery_until and now_utc < self._window_recovery_until),
                window_recovery_until=self._window_recovery_until,
                pre_airing_temp=self._pre_airing_temp,
                stagger_remaining_sec=(
                    self._get_inter_zone_cooldown_remaining(now_utc) if self._fsm_state == FSM_IDLE else 0
                ),
                thermal_runaway_derivative=self._thermal_runaway_derivative,
                thermal_runaway_start_time=self._thermal_runaway_start_time,
                slab_temp_est=self._slab_temp_est,
                predict_trajectory_fn=lambda h, u=0.0, dt=15.0: self._active_model.predict_trajectory(
                    model_obs, h, u, dt
                ),
                target_temp_fn=target_temp_fn,
            )
        )
        should_heat = decision.should_heat
        self._decision_key = decision.decision_key
        self._decision_reason = decision.decision_reason
        self._current_rule_b_threshold = decision.rule_b_threshold
        self._scheduled_off_peak_start_time = decision.scheduled_off_peak_start_time
        self._thermal_runaway_start_time = decision.thermal_runaway_start_time

        if decision.decision_key == DECISION_THERMAL_RUNAWAY:
            self._fault_latched = DECISION_THERMAL_RUNAWAY
            self._schedule_state_save()
            _LOGGER.error(
                "Thermostat %s: thermal runaway fault latched. "
                "Heating will remain locked until thermostat is switched OFF then HEAT.",
                self._name,
            )

        # Re-check HVAC mode and fault latch after awaits (weather/schedule fetches)
        if self._hvac_mode != HVACMode.HEAT:
            should_heat = False
            self._decision_key = DECISION_OFF
            self._decision_reason = "Thermostat is turned off (HVACMode.OFF)"
        elif self._fault_latched is not None:
            should_heat = False

        # 6. Execute heating decision under strict FSM constraints
        if should_heat:
            await self._async_start_heating_safe()
        else:
            await self._async_stop_heating_safe()

        # 8. Non-circular 24h rolling energy-balance calibration of heat loss factor H (W/K)
        if (
            not self._window_open
            and self._cur_temp is not None
            and self._outdoor_temp is not None
            and not self._outdoor_sensor_stale
        ):
            eb_cutoff = now_utc - timedelta(hours=26)
            self._energy_balance_history = [
                entry for entry in self._energy_balance_history if entry[0] >= eb_cutoff
            ]
            if (
                not self._energy_balance_history
                or (now_utc - self._energy_balance_history[-1][0]).total_seconds() >= 3600.0
            ):
                self._energy_balance_history.append(
                    (
                        now_utc,
                        round(self._cumulative_injected_kwh, 4),
                        float(self._cur_temp),
                        float(self._outdoor_temp),
                    )
                )

            sample_throttled = (
                self._last_heat_loss_sample_ts is not None
                and (now_utc - self._last_heat_loss_sample_ts).total_seconds() < 3600.0
            )
            if not sample_throttled and len(self._energy_balance_history) >= 20:
                oldest_ts, oldest_kwh, oldest_tin, _ = self._energy_balance_history[0]
                newest_ts, newest_kwh, newest_tin, _ = self._energy_balance_history[-1]
                dt_span_h = (newest_ts - oldest_ts).total_seconds() / 3600.0
                # Reject windows contaminated by a ventilation event (extra heat loss
                # unrelated to the building envelope would inflate H).
                window_contaminated = (
                    self._window_open
                    or (self._last_window_open_ts is not None and self._last_window_open_ts >= oldest_ts)
                )
                if dt_span_h >= 20.0 and not window_contaminated:
                    e_total_kwh = max(0.0, newest_kwh - oldest_kwh)
                    avg_delta_t = sum(
                        ti - to for _, _, ti, to in self._energy_balance_history
                    ) / len(self._energy_balance_history)
                    if e_total_kwh > 0.0 and avg_delta_t >= 5.0:
                        c_eff_kwh_k = self._effective_thermal_capacity_kwh_k()
                        delta_t_room = newest_tin - oldest_tin
                        net_loss_kwh = e_total_kwh - (c_eff_kwh_k * delta_t_room)
                        if net_loss_kwh > 0.0:
                            sample_ua = (net_loss_kwh * 1000.0) / (dt_span_h * avg_delta_t)
                            if MIN_HEAT_LOSS_WK <= sample_ua <= MAX_HEAT_LOSS_WK:
                                if self._heat_loss_measured_wk is None:
                                    self._heat_loss_measured_wk = round(sample_ua, 1)
                                else:
                                    self._heat_loss_measured_wk = round(
                                        (1.0 - HEAT_LOSS_SAMPLE_EMA_WEIGHT) * self._heat_loss_measured_wk
                                        + HEAT_LOSS_SAMPLE_EMA_WEIGHT * sample_ua,
                                        1,
                                    )
                                self._heat_loss_samples_count += 1
                                self._last_heat_loss_sample_ts = now_utc
                                self._schedule_state_save()

        # 9. Experimental identification of slab transport dead time theta (inflection point)
        # Only accept samples from cycles started after a relaxed slab (>= 2 * theta rest) with no solar gain.
        if (
            self._is_calibration_heater_active()
            and self._cycle_start_time
            and self._cycle_started_from_rest
            and self._heating_start_derivative is not None
            and self._heating_start_derivative <= 0.0
        ):
            if self._derivative_smooth >= 0.05:
                # Slope reversed from cooling/flat to active warming: heat wave has traversed the slab
                measured_theta = (now_utc - self._cycle_start_time).total_seconds() / 3600.0
                if 0.5 <= measured_theta <= 5.0:
                    if self._dead_time_measured_hours is None:
                        self._dead_time_measured_hours = round(measured_theta, 2)
                    else:
                        self._dead_time_measured_hours = round(
                            0.90 * self._dead_time_measured_hours + 0.10 * measured_theta, 2
                        )
                    self._dead_time_samples_count += 1
                self._heating_start_derivative = None  # Measure once per cycle

        # 10. Next transition time estimation (v0.3.1)
        self._update_next_transition_estimate(now_utc)

        self.async_write_ha_state()

    def _find_scheduled_off_peak_start(self, now: datetime) -> datetime | None:
        """Attempt to resolve the next scheduled off-peak slot start timestamp."""
        if not self.hass or not hasattr(self.hass, "states") or not self.hass.states:
            return None

        # 1. Check attributes on off_peak_sensor
        if self._off_peak_sensor:
            st = self.hass.states.get(self._off_peak_sensor)
            if st and hasattr(st, "attributes") and isinstance(st.attributes, dict):
                for attr_key in ["next_start", "next_slot", "start_time", "start"]:
                    val = st.attributes.get(attr_key)
                    if isinstance(val, datetime):
                        return val.astimezone(UTC) if val.tzinfo else val.replace(tzinfo=UTC)
                    if isinstance(val, str):
                        try:
                            parsed = datetime.fromisoformat(val)
                            return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
                        except (ValueError, TypeError):
                            pass

        # 2. Check optional configured off_peak_start_entity (e.g. input_datetime or timestamp sensor)
        if self._off_peak_start_entity:
            st_start = self.hass.states.get(self._off_peak_start_entity)
            if st_start and getattr(st_start, "state", None) not in [None, "unknown", "unavailable", "none"]:
                state_str = str(st_start.state).strip()
                parts = state_str.split(":")
                if len(parts) >= 2:
                    try:
                        h = int(parts[0])
                        m = int(parts[1])
                        s = int(parts[2]) if len(parts) > 2 else 0
                        now_local = dt_util.as_local(now) if now.tzinfo else now
                        local_tz = now_local.tzinfo
                        today_local = datetime(
                            now_local.year, now_local.month, now_local.day, h, m, s, tzinfo=local_tz
                        )
                        if dt_util.as_utc(today_local) <= dt_util.as_utc(now_local):
                            next_day = now_local.date() + timedelta(days=1)
                            slot_local = datetime(
                                next_day.year, next_day.month, next_day.day, h, m, s, tzinfo=local_tz
                            )
                        else:
                            slot_local = today_local
                        return dt_util.as_utc(slot_local)
                    except (ValueError, TypeError):
                        pass

        return None

    def _resolve_off_peak_end(self, now: datetime) -> datetime | None:
        """Resolve end timestamp (UTC) of the active off-peak window."""
        if not self.hass:
            return now + timedelta(hours=self._off_peak_duration_hours)

        # 1. Check attributes on off_peak_sensor
        if self._off_peak_sensor:
            st = self.hass.states.get(self._off_peak_sensor)
            if st and hasattr(st, "attributes") and isinstance(st.attributes, dict):
                for attr_key in ["next_end", "end_time", "end"]:
                    val = st.attributes.get(attr_key)
                    if isinstance(val, datetime):
                        end_utc = val.astimezone(UTC) if val.tzinfo else val.replace(tzinfo=UTC)
                        if end_utc > now:
                            return end_utc
                    if isinstance(val, str):
                        try:
                            parsed = datetime.fromisoformat(val)
                            end_utc = parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
                            if end_utc > now:
                                return end_utc
                        except (ValueError, TypeError):
                            pass

        # 2. Check optional configured off_peak_end_entity (e.g. input_datetime or sensor HH:MM[:SS])
        if self._off_peak_end_entity:
            st_end = self.hass.states.get(self._off_peak_end_entity)
            if st_end and getattr(st_end, "state", None) not in [None, "unknown", "unavailable", "none"]:
                parts = str(st_end.state).strip().split(":")
                if len(parts) >= 2:
                    try:
                        h = int(parts[0])
                        m = int(parts[1])
                        s = int(parts[2]) if len(parts) > 2 else 0
                        now_local = dt_util.as_local(now) if now.tzinfo else now
                        local_tz = now_local.tzinfo
                        end_local = datetime(
                            now_local.year, now_local.month, now_local.day, h, m, s, tzinfo=local_tz
                        )
                        if dt_util.as_utc(end_local) <= dt_util.as_utc(now_local):
                            next_day = now_local.date() + timedelta(days=1)
                            end_local = datetime(
                                next_day.year, next_day.month, next_day.day, h, m, s, tzinfo=local_tz
                            )
                        return dt_util.as_utc(end_local)
                    except (ValueError, TypeError):
                        pass

        # 3. Derive from off_peak_start_entity + off_peak_duration_hours if available
        if self._off_peak_start_entity:
            st_start = self.hass.states.get(self._off_peak_start_entity)
            if st_start and getattr(st_start, "state", None) not in [None, "unknown", "unavailable", "none"]:
                parts = str(st_start.state).strip().split(":")
                if len(parts) >= 2:
                    try:
                        h = int(parts[0])
                        m = int(parts[1])
                        s = int(parts[2]) if len(parts) > 2 else 0
                        now_local = dt_util.as_local(now) if now.tzinfo else now
                        local_tz = now_local.tzinfo
                        start_local = datetime(
                            now_local.year, now_local.month, now_local.day, h, m, s, tzinfo=local_tz
                        )
                        if dt_util.as_utc(start_local) > dt_util.as_utc(now_local):
                            prev_day = now_local.date() - timedelta(days=1)
                            start_local = datetime(
                                prev_day.year, prev_day.month, prev_day.day, h, m, s, tzinfo=local_tz
                            )
                        end_utc = dt_util.as_utc(start_local) + timedelta(
                            hours=self._off_peak_duration_hours
                        )
                        if end_utc > dt_util.as_utc(now_local):
                            return end_utc
                    except (ValueError, TypeError):
                        pass

        return now + timedelta(hours=self._off_peak_duration_hours)

    def _update_next_transition_estimate(self, now: datetime) -> None:
        """Estimate the timestamp, type and rationale of the next FSM transition."""
        # 1. When heating is ACTIVE (running_min_lock or running_normal) -> next transition is turn_off
        if self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
            self._next_transition_type = "turn_off"
            cycle_start = self._cycle_start_time or now
            t_min = cycle_start + self._min_cycle_duration
            self._earliest_transition_time = t_min

            off_peak_active = False
            if self._off_peak_sensor:
                st = self.hass.states.get(self._off_peak_sensor)
                off_peak_active = st is not None and getattr(st, "state", None) == "on"

            if not off_peak_active:
                # Peak hours: Rule G run duration cap
                t_peak_cap = cycle_start + self._peak_max_run_duration
                if t_peak_cap >= t_min:
                    self._next_transition_time = t_peak_cap
                    self._next_transition_reason = (
                        f"Peak-hour top-up run cap reached ({int(self._peak_max_run_duration.total_seconds() // 60)} min)"
                    )
                else:
                    self._next_transition_time = t_min
                    self._next_transition_reason = (
                        f"Danfoss minimum runtime lock ({int(self._min_cycle_duration.total_seconds() // 60)} min)"
                    )
            else:
                # Off-peak hours: end of off-peak window or continuous run cap
                t_hc_end = self._resolve_off_peak_end(now)
                t_max_run = (
                    cycle_start + timedelta(minutes=self._max_continuous_run_minutes)
                    if self._max_continuous_run_minutes > 0
                    else None
                )

                candidates = []
                if t_max_run is not None:
                    candidates.append(
                        (
                            t_max_run,
                            f"Max continuous run cap ({self._max_continuous_run_minutes} min thermal diffusion pause)",
                        )
                    )
                if t_hc_end is not None:
                    candidates.append((t_hc_end, "End of off-peak window"))

                if candidates:
                    t_target, reason = min(candidates, key=lambda item: item[0])
                else:
                    t_target = t_min
                    reason = "Off-peak trajectory comfort ceiling"

                if t_target < t_min:
                    self._next_transition_time = t_min
                    self._next_transition_reason = (
                        f"Danfoss minimum runtime lock ({int(self._min_cycle_duration.total_seconds() // 60)} min)"
                    )
                else:
                    self._next_transition_time = t_target
                    self._next_transition_reason = reason
            return

        # 2. When heating is INACTIVE (idle or waiting_min_off) -> next transition is turn_on
        self._next_transition_type = "turn_on"
        t_min = now
        if self._fsm_state == FSM_WAITING_MIN_OFF and self._last_state_change:
            t_min = self._last_state_change + self._min_off_duration
        elif self._fsm_state == FSM_IDLE:
            cooldown_rem = self._get_inter_zone_cooldown_remaining(now)
            if cooldown_rem > 0:
                t_min = now + timedelta(seconds=cooldown_rem)
        self._earliest_transition_time = t_min

        # Inhibit prediction if sensors are stale or window open
        if self._sensor_stale:
            self._next_transition_time = None
            self._next_transition_reason = "Suspended: ambient sensor stale"
            return
        if self._window_open:
            self._next_transition_time = None
            self._next_transition_reason = "Suspended: window open"
            return

        # Attempt to resolve scheduled Off-Peak start time (or deferred end-of-HC target)
        t_off_peak: datetime | None = self._scheduled_off_peak_start_time
        if t_off_peak is None:
            off_peak_start_time = self._find_scheduled_off_peak_start(now)
            if off_peak_start_time is not None:
                t_off_peak = off_peak_start_time

        # Evaluate cooling trajectory in Peak hours (Rule B anticipated drop)
        t_drop: datetime | None = None
        drop_hours: float | None = None
        v = self._derivative_smooth
        if v is not None and v < -0.01 and self._cur_temp is not None:
            threshold = (
                self._current_rule_b_threshold
                if self._current_rule_b_threshold is not None
                else self._rule_b_min_threshold
            )
            proj = self._temp_projected if self._temp_projected is not None else self._cur_temp
            delta_drop = proj - (self._target_temp - threshold)
            if delta_drop > 0:
                drop_hours = delta_drop / abs(v)
                t_drop = now + timedelta(hours=drop_hours)

        if t_off_peak is not None and (t_drop is None or t_off_peak <= t_drop):
            self._next_transition_time = max(t_min, t_off_peak)
            self._next_transition_reason = "Off-peak precharge scheduled"
        elif t_drop is not None:
            self._next_transition_time = max(t_min, t_drop)
            self._next_transition_reason = (
                f"Anticipated thermal drop below target in {round(drop_hours, 1)}h (cooling at {round(abs(v), 2)}°C/h)"
            )
        elif t_off_peak is not None:
            self._next_transition_time = max(t_min, t_off_peak)
            self._next_transition_reason = "Off-peak precharge scheduled"
        else:
            self._next_transition_time = None
            self._next_transition_reason = "Idle (stable trajectory, no heating demand predicted)"

    def _get_shared_startup_state(self) -> dict[str, Any] | None:
        """Return shared multi-zone startup lock state stored in hass.data[DOMAIN]."""
        if self.hass is None or not isinstance(getattr(self.hass, "data", None), dict):
            return None
        domain_data = self.hass.data.setdefault(DOMAIN, {})
        if not isinstance(domain_data, dict):
            return None
        state = domain_data.setdefault("_multi_zone_startup", {})
        return state if isinstance(state, dict) else None

    def _get_inter_zone_cooldown_remaining(self, now: datetime) -> int:
        """Return remaining seconds of the 5-minute inter-compressor anti-inrush cooldown."""
        return get_inter_zone_cooldown_remaining(
            self._get_shared_startup_state(),
            self._unique_id or self._name,
            now,
        )

    async def _async_start_heating_safe(self) -> None:
        """Start compressor if minimum off-cycle safety conditions are satisfied."""
        now = dt_util.utcnow()

        if self._hvac_mode != HVACMode.HEAT or self._fault_latched is not None:
            _LOGGER.debug(
                "Start denied for %s: mode=%s, fault_latched=%s",
                self._name,
                self._hvac_mode,
                self._fault_latched,
            )
            return

        if self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
            self._reconcile_rejected_or_stopped_heater(now)
            return

        allowed, reason = can_start_compressor(
            fsm_state=self._fsm_state,
            last_state_change=self._last_state_change,
            now=now,
            min_off_duration=self._min_off_duration,
            cycles_today=self._cycles_today,
            max_cycles=self._max_cycles,
        )
        if not allowed:
            if reason == "cycle_budget_exhausted":
                _LOGGER.info(
                    "Start denied: daily compressor cycle budget exhausted (%d / %d). Next budget at midnight.",
                    self._cycles_today,
                    self._max_cycles,
                )
                self._decision_key = DECISION_CYCLE_BUDGET_EXHAUSTED
                self._decision_reason = (
                    f"Daily cycle budget exhausted ({self._cycles_today}/{self._max_cycles}). "
                    "Next budget at midnight."
                )
            else:
                _LOGGER.debug("Startup deferred: compressor minimum off safety in progress (%s)", reason)
            return

        # Start heating (physical or simulated)
        self._simulated_heater_state = True
        if self._dry_run:
            _LOGGER.info(
                "[DRY-RUN / SHADOW MODE] Simulated compressor start for %s (Reason: %s)",
                self._name,
                self._decision_reason,
            )
            if self._heater_entity and self._heater_entity.startswith("input_boolean."):
                await self.hass.services.async_call(
                    "input_boolean", "turn_on", {"entity_id": self._heater_entity}, blocking=False
                )
        else:
            if self._heater_entity:
                domain = self._heater_entity.split(".")[0]
                _LOGGER.info("Physical compressor start: %s", self._heater_entity)
                try:
                    await self.hass.services.async_call(
                        domain, "turn_on", {"entity_id": self._heater_entity}, blocking=False
                    )
                except Exception as err:
                    _LOGGER.error("Failed to turn on heater entity %s: %s", self._heater_entity, err)
                    return

        required_rest_sec = 2.0 * self._effective_dead_time * 3600.0
        self._cycle_started_from_rest = (
            self._last_stop_time is None
            or (now - self._last_stop_time).total_seconds() >= required_rest_sec
        )
        self._fsm_state = FSM_RUNNING_MIN_LOCK
        self._last_state_change = now
        self._cycle_start_time = now
        self._cycle_start_decision_key = self._decision_key
        self._last_energy_tick_ts = now
        self._heating_start_derivative = self._derivative_smooth
        self._hvac_action = HVACAction.HEATING
        self._cycles_today += 1
        if not self._dry_run:
            shared = self._get_shared_startup_state()
            if shared is not None:
                shared["last_start_ts"] = now
                shared["last_start_zone"] = self._unique_id or self._name
        self._schedule_state_save()

    async def _async_stop_heating_safe(self) -> None:
        """Stop compressor if and only if minimum runtime safety is satisfied."""
        now = dt_util.utcnow()

        if self._fsm_state in [FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL]:
            if self._reconcile_rejected_or_stopped_heater(now):
                return

        if self._fsm_state in [FSM_IDLE, FSM_WAITING_MIN_OFF]:
            # Reconciliation guard: Ensure physical heater is strictly OFF when FSM is resting
            if not self._dry_run and self._heater_entity:
                st = self.hass.states.get(self._heater_entity)
                if st is not None and st.state == "on":
                    # Never interrupt an active compressor within its Danfoss 30-min minimum runtime lock
                    if (
                        self._cycle_start_time is not None
                        and (now - self._cycle_start_time) < self._min_cycle_duration
                    ):
                        _LOGGER.warning(
                            "Reconciliation cutoff deferred for %s: compressor is within Danfoss 30-min runtime lock "
                            "(%ds remaining). Restoring FSM to RUNNING_MIN_LOCK.",
                            self._heater_entity,
                            int((self._min_cycle_duration - (now - self._cycle_start_time)).total_seconds()),
                        )
                        self._fsm_state = FSM_RUNNING_MIN_LOCK
                        self._last_state_change = self._cycle_start_time
                        self._hvac_action = HVACAction.HEATING
                        self._simulated_heater_state = True
                        self._schedule_state_save()
                        return

                    domain = self._heater_entity.split(".")[0]
                    _LOGGER.warning(
                        "Reconciliation cutoff: heater entity %s is ON while FSM state is %s. Forcing turn_off.",
                        self._heater_entity,
                        self._fsm_state,
                    )
                    try:
                        await self.hass.services.async_call(
                            domain, "turn_off", {"entity_id": self._heater_entity}, blocking=False
                        )
                    except Exception as err:
                        _LOGGER.error(
                            "Failed to turn off heater entity %s during reconciliation: %s",
                            self._heater_entity,
                            err,
                        )
            return

        can_stop, rem_sec = can_stop_compressor(
            fsm_state=self._fsm_state,
            last_state_change=self._last_state_change,
            now=now,
            min_cycle_duration=self._min_cycle_duration,
        )
        if not can_stop:
            _LOGGER.debug(
                "Stop deferred: compressor minimum runtime safety in progress (%ds remaining)",
                rem_sec,
            )
            return

        # Stop heating (physical or simulated)
        self._simulated_heater_state = False
        if self._dry_run:
            _LOGGER.info(
                "[DRY-RUN / SHADOW MODE] Simulated compressor stop for %s (Reason: %s)",
                self._name,
                self._decision_reason,
            )
            if self._heater_entity and self._heater_entity.startswith("input_boolean."):
                await self.hass.services.async_call(
                    "input_boolean", "turn_off", {"entity_id": self._heater_entity}, blocking=False
                )
        else:
            if self._heater_entity:
                domain = self._heater_entity.split(".")[0]
                _LOGGER.info("Physical compressor stop: %s", self._heater_entity)
                try:
                    await self.hass.services.async_call(
                        domain, "turn_off", {"entity_id": self._heater_entity}, blocking=False
                    )
                except Exception as err:
                    _LOGGER.error("Failed to turn off heater entity %s: %s", self._heater_entity, err)

        if self._cycle_start_time:
            self._record_slab_energy_pulse(now)
            run_sec = (now - self._cycle_start_time).total_seconds()
            effective_start = max(self._cycle_start_time, self._today_start_utc(now))
            run_sec_today = max(0.0, (now - effective_start).total_seconds())
            self._hours_run_today += run_sec_today / 3600.0
            if run_sec >= 300.0:
                self._consecutive_actuator_failures = 0
            self._cycle_start_time = None
            self._last_energy_tick_ts = None

        self._fsm_state = FSM_WAITING_MIN_OFF
        self._last_state_change = now
        self._last_stop_time = now
        self._last_stop_decision_key = self._decision_key
        self._cycle_started_from_rest = False
        self._cycle_start_decision_key = None
        self._hvac_action = HVACAction.IDLE
        self._schedule_state_save()
        self._thermal_runaway_start_time = None
