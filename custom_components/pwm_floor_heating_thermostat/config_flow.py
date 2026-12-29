"""Config flow for PWM Floor Heating Thermostat integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.core import callback

try:
    from homeassistant.config_entries import ConfigFlowResult, OptionsFlowResult
except ImportError:
    from homeassistant.data_entry_flow import FlowResult as ConfigFlowResult  # type: ignore[assignment]
    from homeassistant.data_entry_flow import FlowResult as OptionsFlowResult  # type: ignore[assignment]
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from .const import (
    AVAILABLE_CONTROL_STRATEGIES,
    AVAILABLE_THERMAL_MODELS,
    CONF_ACTIVE_MODEL,
    CONF_AUTO_TUNE_MIN_DAYS,
    CONF_AWAY_TEMP,
    CONF_COMFORT_SAFETY_DEFICIT,
    CONF_COMFORT_TEMP,
    CONF_CONTROL_STRATEGY,
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_ECO_TEMP,
    CONF_HARD_OVERSHOOT_MARGIN,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_KALATA_PROCESS_NOISE,
    CONF_MAX_CONTINUOUS_RUN_MINUTES,
    CONF_MAX_CYCLES_PER_DAY,
    CONF_MIN_CYCLE_DURATION,
    CONF_MIN_OFF_CYCLE_DURATION,
    CONF_MPC_CYCLE_PENALTY,
    CONF_MPC_ENERGY_WEIGHT,
    CONF_MPC_HORIZON_HOURS,
    CONF_MPC_PEAK_TARIFF_RATIO,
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
    CONF_RC2_A,
    CONF_RC2_B,
    CONF_RC2_K_EXT,
    CONF_RC2_P_CHAUFFE,
    CONF_RULE_B_MIN_THRESHOLD,
    CONF_SCHEDULE_ENTITY,
    CONF_SENSOR_STALE_TIMEOUT_MINUTES,
    CONF_SHADOW_MODELS,
    CONF_SHADOW_STRATEGY_ENABLED,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    CONF_THERMAL_RUNAWAY_DERIVATIVE,
    CONF_WEATHER_ENTITY,
    CONF_WINDOW_DETECTION,
    CONF_WINDOW_DETECTION_SENSOR,
    CONF_WINDOW_SENSOR,
    DEFAULT_ACTIVE_MODEL,
    DEFAULT_AUTO_TUNE_MIN_DAYS,
    DEFAULT_AWAY_TEMP,
    DEFAULT_COMFORT_SAFETY_DEFICIT,
    DEFAULT_CONTROL_STRATEGY,
    DEFAULT_DEAD_TIME_HOURS,
    DEFAULT_DRY_RUN,
    DEFAULT_ECO_TEMP,
    DEFAULT_HARD_OVERSHOOT_MARGIN,
    DEFAULT_HEAT_LOSS,
    DEFAULT_KALATA_PROCESS_NOISE,
    DEFAULT_MAX_CONTINUOUS_RUN_MINUTES,
    DEFAULT_MAX_CYCLES,
    DEFAULT_MPC_CYCLE_PENALTY,
    DEFAULT_MPC_ENERGY_WEIGHT,
    DEFAULT_MPC_HORIZON_HOURS,
    DEFAULT_MPC_PEAK_TARIFF_RATIO,
    DEFAULT_NAME,
    DEFAULT_OFF_PEAK_COMFORT_MARGIN,
    DEFAULT_OFF_PEAK_DURATION_HOURS,
    DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP,
    DEFAULT_POST_AIRING_RECOVERY_MINUTES,
    DEFAULT_POST_AIRING_RECOVERY_TOLERANCE,
    DEFAULT_POWER_WATTS,
    DEFAULT_RULE_B_MIN_THRESHOLD,
    DEFAULT_SENSOR_STALE_TIMEOUT_MINUTES,
    DEFAULT_TARGET_TEMP,
    DEFAULT_THERMAL_CAPACITY_KWH_K,
    DEFAULT_THERMAL_RUNAWAY_DERIVATIVE,
    DEFAULT_WINDOW_DETECTION,
    DOMAIN,
    MODEL_GAMMA_1D,
    MODEL_RC_2NODE,
    STRATEGY_HEURISTIC,
    STRATEGY_MPC,
)
from .models import MODEL_REGISTRY
from .models.rc_2node import Rc2NodeModel
from .models.tuner import (
    TuneResult,
    async_load_history_observations,
    tune_model,
)
from .mpc_tuner import (
    MPC_PROFILE_BALANCED,
    MPC_PROFILE_COMFORT,
    MPC_PROFILE_ECO,
    MpcTuneResult,
    tune_mpc_profiles,
)

_LOGGER = logging.getLogger(__name__)


def _needs_rc2_step(data: dict[str, Any]) -> bool:
    """Return True if RC 2-node model is selected as active or shadow."""
    active = data.get(CONF_ACTIVE_MODEL, DEFAULT_ACTIVE_MODEL)
    shadows = data.get(CONF_SHADOW_MODELS) or []
    return active == MODEL_RC_2NODE or MODEL_RC_2NODE in shadows


def _build_rc2_schema(defaults_src: dict[str, Any]) -> vol.Schema:
    """Build schema for RC 2-node parameters with physical defaults."""
    derived = Rc2NodeModel.from_physical_params(
        power_watts=float(defaults_src.get(CONF_POWER_WATTS, DEFAULT_POWER_WATTS)),
        heat_loss_wk=float(defaults_src.get(CONF_HEAT_LOSS, DEFAULT_HEAT_LOSS)),
        thermal_capacity_kwh_k=float(
            defaults_src.get(CONF_THERMAL_CAPACITY, DEFAULT_THERMAL_CAPACITY_KWH_K)
        ),
        dead_time_hours=float(defaults_src.get(CONF_DEAD_TIME, DEFAULT_DEAD_TIME_HOURS)),
    )
    return vol.Schema(
        {
            vol.Required(
                CONF_RC2_P_CHAUFFE,
                default=float(defaults_src.get(CONF_RC2_P_CHAUFFE, round(derived._p_chauffe, 5))),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.05,
                    max=10.0,
                    step="any",
                    unit_of_measurement="°C/h",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_RC2_A,
                default=float(defaults_src.get(CONF_RC2_A, round(derived._a, 5))),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.005,
                    max=2.0,
                    step="any",
                    unit_of_measurement="h⁻¹",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_RC2_B,
                default=float(defaults_src.get(CONF_RC2_B, round(derived._b, 5))),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.005,
                    max=5.0,
                    step="any",
                    unit_of_measurement="h⁻¹",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_RC2_K_EXT,
                default=float(defaults_src.get(CONF_RC2_K_EXT, round(derived._k_ext, 5))),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.001,
                    max=1.0,
                    step="any",
                    unit_of_measurement="h⁻¹",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
    )


class PwmFloorHeatingConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for PWM Floor Heating Thermostat."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial user step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            target_sensor = user_input.get(CONF_TARGET_SENSOR)
            outdoor_sensor = user_input.get(CONF_OUTDOOR_SENSOR)
            weather_entity = user_input.get(CONF_WEATHER_ENTITY)

            if not target_sensor:
                errors[CONF_TARGET_SENSOR] = "missing_target_sensor"
            if not outdoor_sensor:
                errors[CONF_OUTDOOR_SENSOR] = "missing_outdoor_sensor"
            if not weather_entity:
                errors[CONF_WEATHER_ENTITY] = "missing_weather_entity"
            if not user_input.get(CONF_DRY_RUN) and not user_input.get(CONF_HEATER):
                errors[CONF_HEATER] = "heater_required_unless_dry_run"

            if not errors:
                unique_key = (
                    f"{target_sensor}_{user_input.get(CONF_HEATER) or user_input.get(CONF_NAME, DEFAULT_NAME)}"
                )
                await self.async_set_unique_id(unique_key)
                self._abort_if_unique_id_configured()

                title = user_input.get(CONF_NAME, DEFAULT_NAME)
                if _needs_rc2_step(user_input):
                    self._pending_data = dict(user_input)
                    self._pending_title = title
                    return await self.async_step_rc2_params()
                return self.async_create_entry(title=title, data=user_input)

        data_schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=DEFAULT_NAME): selector.TextSelector(),
                vol.Optional(
                    CONF_ACTIVE_MODEL, default=DEFAULT_ACTIVE_MODEL
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_THERMAL_MODELS,
                        translation_key="thermal_model",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_SHADOW_MODELS, default=[]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_THERMAL_MODELS,
                        translation_key="thermal_model",
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Required(CONF_TARGET_SENSOR): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["sensor"])
                ),
                vol.Required(CONF_OUTDOOR_SENSOR): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["sensor", "weather"])
                ),
                vol.Required(CONF_WEATHER_ENTITY): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["weather"])
                ),
                vol.Optional(CONF_HEATER): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["switch", "climate", "input_boolean"])
                ),
                vol.Optional(CONF_OFF_PEAK_SENSOR): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["binary_sensor", "input_boolean"])
                ),
                vol.Optional(CONF_OFF_PEAK_START_ENTITY): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["input_datetime", "sensor"])
                ),
                vol.Optional(CONF_OFF_PEAK_END_ENTITY): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["input_datetime", "sensor"])
                ),
                vol.Optional(
                    CONF_OFF_PEAK_DURATION_HOURS,
                    default=DEFAULT_OFF_PEAK_DURATION_HOURS,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1.0,
                        max=16.0,
                        step=0.5,
                        unit_of_measurement="h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_OFF_PEAK_COMFORT_MARGIN,
                    default=DEFAULT_OFF_PEAK_COMFORT_MARGIN,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.0,
                        max=0.5,
                        step=0.05,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_DRY_RUN, default=DEFAULT_DRY_RUN): selector.BooleanSelector(),
                vol.Optional(CONF_OBSERVED_HEATER): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["switch", "climate", "input_boolean"])
                ),
                vol.Required(CONF_HEAT_LOSS, default=DEFAULT_HEAT_LOSS): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1.0,
                        max=300.0,
                        step=0.1,
                        unit_of_measurement="W/K",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_POWER_WATTS, default=DEFAULT_POWER_WATTS): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=500.0,
                        max=30000.0,
                        step=10.0,
                        unit_of_measurement="W",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_THERMAL_CAPACITY, default=DEFAULT_THERMAL_CAPACITY_KWH_K
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.5,
                        max=30.0,
                        step=0.1,
                        unit_of_measurement="kWh/K",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_DEAD_TIME, default=DEFAULT_DEAD_TIME_HOURS): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.5,
                        max=10.0,
                        step=0.25,
                        unit_of_measurement="h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_SENSOR_STALE_TIMEOUT_MINUTES,
                    default=DEFAULT_SENSOR_STALE_TIMEOUT_MINUTES,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=360,
                        step=15,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_MAX_CONTINUOUS_RUN_MINUTES,
                    default=DEFAULT_MAX_CONTINUOUS_RUN_MINUTES,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=30,
                        max=240,
                        step=15,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_THERMAL_RUNAWAY_DERIVATIVE,
                    default=DEFAULT_THERMAL_RUNAWAY_DERIVATIVE,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.5,
                        max=3.0,
                        step=0.1,
                        unit_of_measurement="°C/h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_HARD_OVERSHOOT_MARGIN,
                    default=DEFAULT_HARD_OVERSHOOT_MARGIN,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.3,
                        max=2.5,
                        step=0.1,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_COMFORT_TEMP,
                    default=DEFAULT_TARGET_TEMP,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=15.0,
                        max=25.0,
                        step=0.5,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(CONF_WINDOW_DETECTION_SENSOR): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["binary_sensor", "input_boolean", "switch"])
                ),
                vol.Optional(
                    CONF_POST_AIRING_RECOVERY_MINUTES,
                    default=DEFAULT_POST_AIRING_RECOVERY_MINUTES,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=180,
                        step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_POST_AIRING_RECOVERY_TOLERANCE,
                    default=DEFAULT_POST_AIRING_RECOVERY_TOLERANCE,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.0,
                        max=2.0,
                        step=0.1,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_MIN_CYCLE_DURATION,
                    default=30,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5,
                        max=120,
                        step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_MIN_OFF_CYCLE_DURATION,
                    default=15,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5,
                        max=60,
                        step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_MAX_CYCLES_PER_DAY,
                    default=DEFAULT_MAX_CYCLES,
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=24,
                        step=1,
                        unit_of_measurement="cycles/day",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_rc2_params(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure RC 2-node thermal model parameters."""
        pending = getattr(self, "_pending_data", {})
        title = getattr(self, "_pending_title", DEFAULT_NAME)
        if user_input is not None:
            merged = {**pending, **user_input}
            return self.async_create_entry(title=title, data=merged)

        return self.async_show_form(
            step_id="rc2_params",
            data_schema=_build_rc2_schema(pending),
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Get the options flow for this handler."""
        if hasattr(config_entries.OptionsFlow, "config_entry"):
            return PwmFloorHeatingOptionsFlowHandler()
        return PwmFloorHeatingOptionsFlowHandler(config_entry)


class PwmFloorHeatingOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle options flow for PWM Floor Heating Thermostat."""

    def __init__(self, config_entry: config_entries.ConfigEntry | None = None) -> None:
        """Initialize options flow compatible with all Home Assistant versions."""
        if config_entry is not None:
            self._config_entry = config_entry

    @property
    def config_entry(self) -> config_entries.ConfigEntry:
        """Return the configuration entry."""
        if hasattr(self, "_config_entry"):
            return self._config_entry
        return super().config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Show the 5-category options menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "model_select",
                "strategy_select",
                "strategy",
                "safeties",
                "wiring",
            ],
        )

    def _save_merged_options(self, updates: dict[str, Any]) -> OptionsFlowResult:
        """Merge updated category fields with existing entry options."""
        merged = {**self.config_entry.options, **updates}
        return self.async_create_entry(title="", data=merged)

    async def async_step_model_select(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 1 (Step 1/2): Choose active thermal model and passive shadow models."""
        curr = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            self._pending_model_choice = dict(user_input)
            self._pending_tune_placeholders: dict[str, str] = {}
            self._pending_tuned_values: dict[str, float] = {}
            return await self.async_step_model_action()

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ACTIVE_MODEL,
                    default=curr.get(CONF_ACTIVE_MODEL, DEFAULT_ACTIVE_MODEL),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_THERMAL_MODELS,
                        translation_key="thermal_model",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_SHADOW_MODELS,
                    default=list(curr.get(CONF_SHADOW_MODELS, [])),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_THERMAL_MODELS,
                        translation_key="thermal_model",
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="model_select", data_schema=schema)

    async def async_step_model_action(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 1 (Step 2/3): Choose manual tuning or model auto-tune."""
        curr = {**self.config_entry.data, **self.config_entry.options}
        choice = getattr(self, "_pending_model_choice", {})
        merged_ctx = {**curr, **choice}
        active = merged_ctx.get(CONF_ACTIVE_MODEL, DEFAULT_ACTIVE_MODEL)
        shadows = merged_ctx.get(CONF_SHADOW_MODELS) or []
        use_gamma = active == MODEL_GAMMA_1D or MODEL_GAMMA_1D in shadows
        use_rc2 = active == MODEL_RC_2NODE or MODEL_RC_2NODE in shadows

        menu_options = ["model_params"]
        if use_gamma:
            menu_options.append("auto_tune_gamma_1d")
        if use_rc2:
            menu_options.append("auto_tune_rc_2node")

        return self.async_show_menu(
            step_id="model_action",
            menu_options=menu_options,
        )

    async def async_step_auto_tune_gamma_1d(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Run shared auto-tuner for Gamma 1D and open review form."""
        return await self._async_run_auto_tune(MODEL_GAMMA_1D)

    async def async_step_auto_tune_rc_2node(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Run shared auto-tuner for RC 2-Node and open review form."""
        return await self._async_run_auto_tune(MODEL_RC_2NODE)

    @staticmethod
    def _build_tune_placeholders(model_id: str, result: TuneResult) -> dict[str, str]:
        """Build language-neutral numeric/diff placeholders for localized templates."""
        elig = result.eligibility
        model_cls = MODEL_REGISTRY[model_id]
        diff_lines: list[str] = []
        for spec in model_cls.tunable_params():
            old_v = result.before_params.get(spec.key)
            new_v = result.after_params.get(spec.key)
            unit = f" {spec.unit}" if spec.unit else ""
            diff_lines.append(f"- **{spec.label}**: `{old_v}` → **`{new_v}`**{unit}")
        return {
            "model_id": model_id,
            "days": str(elig.days_covered),
            "cycles": str(elig.cycle_count),
            "heating_hours": str(elig.heating_hours),
            "delta_t": str(elig.mean_delta_t),
            "rms_before": str(result.rms_before) if result.rms_before is not None else "-",
            "rms_after": str(result.rms_after) if result.rms_after is not None else "-",
            "val_rms_before": (
                str(result.validation_rms_before)
                if result.validation_rms_before is not None
                else "-"
            ),
            "val_rms_after": (
                str(result.validation_rms_after)
                if result.validation_rms_after is not None
                else "-"
            ),
            "confidence": result.confidence,
            "params_diff": "\n".join(diff_lines),
        }

    async def _async_run_auto_tune(self, model_id: str) -> OptionsFlowResult:
        """Extract recorder history, run shared Nelder-Mead tuner, and preview params."""
        curr = {**self.config_entry.data, **self.config_entry.options}
        choice = getattr(self, "_pending_model_choice", {})
        merged_ctx = {**curr, **choice}
        min_days = int(merged_ctx.get(CONF_AUTO_TUNE_MIN_DAYS, DEFAULT_AUTO_TUNE_MIN_DAYS))
        model_cls = MODEL_REGISTRY[model_id]

        observations = await async_load_history_observations(
            self.hass, merged_ctx, days=max(min_days, 7)
        )
        current_params = {
            spec.key: float(merged_ctx.get(spec.key, spec.min_val))
            for spec in model_cls.tunable_params()
        }
        if model_id == MODEL_RC_2NODE and CONF_RC2_P_CHAUFFE not in merged_ctx:
            derived = Rc2NodeModel.from_physical_params(
                power_watts=float(merged_ctx.get(CONF_POWER_WATTS, DEFAULT_POWER_WATTS)),
                heat_loss_wk=float(merged_ctx.get(CONF_HEAT_LOSS, DEFAULT_HEAT_LOSS)),
                thermal_capacity_kwh_k=float(
                    merged_ctx.get(CONF_THERMAL_CAPACITY, DEFAULT_THERMAL_CAPACITY_KWH_K)
                ),
                dead_time_hours=float(merged_ctx.get(CONF_DEAD_TIME, DEFAULT_DEAD_TIME_HOURS)),
            )
            current_params = {
                CONF_RC2_P_CHAUFFE: round(derived._p_chauffe, 5),
                CONF_RC2_A: round(derived._a, 5),
                CONF_RC2_B: round(derived._b, 5),
                CONF_RC2_K_EXT: round(derived._k_ext, 5),
            }

        result = await self.hass.async_add_executor_job(
            tune_model,
            model_cls,
            current_params,
            merged_ctx,
            observations,
            min_days,
        )
        self._pending_tune_placeholders = self._build_tune_placeholders(model_id, result)
        if not result.eligibility.eligible:
            self._pending_tuned_values = {}
            return await self._render_model_params_step(
                "model_params",
                errors={"base": result.eligibility.reason_key or "insufficient_days"},
            )
        if not result.improved:
            self._pending_tuned_values = {}
            return await self.async_step_model_params_no_gain()
        self._pending_tuned_values = dict(result.after_params)
        return await self.async_step_model_params_tuned()

    async def async_step_model_params(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 1 (Step 3/3): Manual model parameters form."""
        return await self._render_model_params_step("model_params", user_input=user_input)

    async def async_step_model_params_tuned(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 1 (Step 3/3): Auto-Tune before/after preview form."""
        return await self._render_model_params_step(
            "model_params_tuned",
            user_input=user_input,
            description_placeholders=getattr(self, "_pending_tune_placeholders", {}),
        )

    async def async_step_model_params_no_gain(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 1 (Step 3/3): Auto-Tune form when no RMS improvement was found."""
        return await self._render_model_params_step(
            "model_params_no_gain",
            user_input=user_input,
            description_placeholders=getattr(self, "_pending_tune_placeholders", {}),
        )

    async def _render_model_params_step(
        self,
        step_id: str,
        user_input: dict[str, Any] | None = None,
        *,
        errors: dict[str, str] | None = None,
        description_placeholders: dict[str, str] | None = None,
    ) -> OptionsFlowResult:
        """Render or submit model parameters for any model_params step variant."""
        curr = {**self.config_entry.data, **self.config_entry.options}
        choice = getattr(self, "_pending_model_choice", {})
        tuned = getattr(self, "_pending_tuned_values", {})
        if user_input is not None:
            flat_input: dict[str, Any] = {}
            for key, val in user_input.items():
                if isinstance(val, dict):
                    flat_input.update(val)
                else:
                    flat_input[key] = val
            return self._save_merged_options({**choice, **flat_input})

        merged_ctx = {**curr, **choice, **tuned}
        active = merged_ctx.get(CONF_ACTIVE_MODEL, DEFAULT_ACTIVE_MODEL)
        shadows = merged_ctx.get(CONF_SHADOW_MODELS) or []
        use_gamma = active == MODEL_GAMMA_1D or MODEL_GAMMA_1D in shadows
        use_rc2 = active == MODEL_RC_2NODE or MODEL_RC_2NODE in shadows

        fields: dict[Any, Any] = {}

        if use_gamma:
            gamma_fields: dict[Any, Any] = {
                vol.Required(
                    CONF_HEAT_LOSS,
                    default=float(merged_ctx.get(CONF_HEAT_LOSS, DEFAULT_HEAT_LOSS)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1.0,
                        max=300.0,
                        step=0.1,
                        unit_of_measurement="W/K",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_THERMAL_CAPACITY,
                    default=float(
                        merged_ctx.get(CONF_THERMAL_CAPACITY, DEFAULT_THERMAL_CAPACITY_KWH_K)
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.5,
                        max=30.0,
                        step=0.1,
                        unit_of_measurement="kWh/K",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_DEAD_TIME,
                    default=float(merged_ctx.get(CONF_DEAD_TIME, DEFAULT_DEAD_TIME_HOURS)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.5,
                        max=10.0,
                        step=0.25,
                        unit_of_measurement="h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_KALATA_PROCESS_NOISE,
                    default=float(
                        merged_ctx.get(CONF_KALATA_PROCESS_NOISE, DEFAULT_KALATA_PROCESS_NOISE)
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.001,
                        max=0.100,
                        step=0.001,
                        unit_of_measurement="(°C/h)²/h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
            fields[vol.Required(MODEL_GAMMA_1D)] = section(
                vol.Schema(gamma_fields),
                {"collapsed": False},
            )

        if use_rc2:
            fields[vol.Required(MODEL_RC_2NODE)] = section(
                _build_rc2_schema(merged_ctx),
                {"collapsed": False},
            )

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_strategy_select(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 2 (Step 1/3): Choose active control strategy and passive shadow strategy."""
        curr = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            active = str(user_input.get(CONF_CONTROL_STRATEGY, DEFAULT_CONTROL_STRATEGY))
            selected_shadows = list(user_input.get("shadow_strategies") or [])
            other = STRATEGY_MPC if active == STRATEGY_HEURISTIC else STRATEGY_HEURISTIC
            shadow_enabled = other in selected_shadows
            choice = {
                CONF_CONTROL_STRATEGY: active,
                CONF_SHADOW_STRATEGY_ENABLED: shadow_enabled,
            }
            if active == STRATEGY_MPC or shadow_enabled:
                self._pending_strategy_choice = choice
                self._pending_mpc_tuned_values: dict[str, float] = {}
                self._pending_mpc_placeholders: dict[str, str] = {}
                return await self.async_step_strategy_action()
            return self._save_merged_options(choice)

        active_default = str(curr.get(CONF_CONTROL_STRATEGY, DEFAULT_CONTROL_STRATEGY))
        shadow_default: list[str] = []
        if bool(curr.get(CONF_SHADOW_STRATEGY_ENABLED, False)):
            other_default = (
                STRATEGY_MPC if active_default == STRATEGY_HEURISTIC else STRATEGY_HEURISTIC
            )
            shadow_default = [other_default]

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_CONTROL_STRATEGY,
                    default=active_default,
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_CONTROL_STRATEGIES,
                        translation_key="control_strategy",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    "shadow_strategies",
                    default=shadow_default,
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=AVAILABLE_CONTROL_STRATEGIES,
                        translation_key="control_strategy",
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="strategy_select", data_schema=schema)

    async def async_step_strategy_action(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 2 (Step 2/3): Choose manual MPC tuning or replay Auto-Tune profile."""
        return self.async_show_menu(
            step_id="strategy_action",
            menu_options=[
                "strategy_params",
                "auto_tune_mpc_comfort",
                "auto_tune_mpc_balanced",
                "auto_tune_mpc_eco",
            ],
        )

    async def async_step_auto_tune_mpc_comfort(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Run replay MPC Auto-Tune selecting the Comfort profile."""
        return await self._async_run_mpc_auto_tune(MPC_PROFILE_COMFORT)

    async def async_step_auto_tune_mpc_balanced(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Run replay MPC Auto-Tune selecting the Balanced profile."""
        return await self._async_run_mpc_auto_tune(MPC_PROFILE_BALANCED)

    async def async_step_auto_tune_mpc_eco(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Run replay MPC Auto-Tune selecting the Eco / Off-Peak profile."""
        return await self._async_run_mpc_auto_tune(MPC_PROFILE_ECO)

    @staticmethod
    def _build_mpc_tune_placeholders(result: MpcTuneResult) -> dict[str, str]:
        """Build language-neutral comparison summary for MPC Auto-Tune preview."""
        lines: list[str] = []
        if result.current_metrics is not None:
            cm = result.current_metrics
            lines.append(
                f"- **current**: HC `{cm.off_peak_share_pct}%`, deficit `{cm.deficit_deg_hours}°C·h`, "
                f"cycles `{cm.cycles_per_day}/d`, cost `{cm.rel_cost}`"
            )
        for key in (MPC_PROFILE_COMFORT, MPC_PROFILE_BALANCED, MPC_PROFILE_ECO):
            pm = result.profiles.get(key)
            if pm is None:
                continue
            mark = " ←" if key == result.selected_profile else ""
            lines.append(
                f"- **{key}**{mark}: HC `{pm.off_peak_share_pct}%`, deficit `{pm.deficit_deg_hours}°C·h`, "
                f"cycles `{pm.cycles_per_day}/d`, cost `{pm.rel_cost}` "
                f"(w=`{pm.params[CONF_MPC_ENERGY_WEIGHT]}`, ratio=`{pm.params[CONF_MPC_PEAK_TARIFF_RATIO]}`, "
                f"pen=`{pm.params[CONF_MPC_CYCLE_PENALTY]}`)"
            )
        return {
            "days": str(result.days_covered),
            "profile": result.selected_profile,
            "summary_table": "\n".join(lines),
        }

    async def _async_run_mpc_auto_tune(self, profile: str) -> OptionsFlowResult:
        """Load recorder history, replay candidate MPC weights, and preview selected profile."""
        curr = {**self.config_entry.data, **self.config_entry.options}
        choice = getattr(self, "_pending_strategy_choice", {})
        merged_ctx = {**curr, **choice}
        min_days = int(merged_ctx.get(CONF_AUTO_TUNE_MIN_DAYS, DEFAULT_AUTO_TUNE_MIN_DAYS))
        active_model_id = str(merged_ctx.get(CONF_ACTIVE_MODEL, DEFAULT_ACTIVE_MODEL))
        model_cls = MODEL_REGISTRY[active_model_id]

        observations = await async_load_history_observations(
            self.hass, merged_ctx, days=max(min_days, 7)
        )
        result = await self.hass.async_add_executor_job(
            tune_mpc_profiles,
            model_cls,
            merged_ctx,
            observations,
            min_days,
            profile,
        )
        self._pending_mpc_placeholders = self._build_mpc_tune_placeholders(result)
        if not result.eligible or result.selected_profile not in result.profiles:
            self._pending_mpc_tuned_values = {}
            return await self._render_strategy_params_step(
                "strategy_params",
                errors={"base": result.reason_key or "insufficient_days"},
            )
        self._pending_mpc_tuned_values = dict(result.profiles[result.selected_profile].params)
        return await self.async_step_strategy_params_tuned()

    async def async_step_strategy_params(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 2 (Step 3/3): Manual MPC parameters form."""
        return await self._render_strategy_params_step("strategy_params", user_input=user_input)

    async def async_step_strategy_params_tuned(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 2 (Step 3/3): MPC Auto-Tune Pareto comparison preview form."""
        return await self._render_strategy_params_step(
            "strategy_params_tuned",
            user_input=user_input,
            description_placeholders=getattr(self, "_pending_mpc_placeholders", {}),
        )

    async def _render_strategy_params_step(
        self,
        step_id: str,
        user_input: dict[str, Any] | None = None,
        *,
        errors: dict[str, str] | None = None,
        description_placeholders: dict[str, str] | None = None,
    ) -> OptionsFlowResult:
        """Render or submit MPC parameters for manual or Auto-Tune preview step."""
        curr = {**self.config_entry.data, **self.config_entry.options}
        choice = getattr(self, "_pending_strategy_choice", {})
        tuned = getattr(self, "_pending_mpc_tuned_values", {})
        if user_input is not None:
            flat_input: dict[str, Any] = {}
            for key, val in user_input.items():
                if isinstance(val, dict):
                    flat_input.update(val)
                else:
                    flat_input[key] = val
            return self._save_merged_options({**choice, **flat_input})

        merged_ctx = {**curr, **choice, **tuned}
        mpc_fields: dict[Any, Any] = {
            vol.Required(
                CONF_MPC_HORIZON_HOURS,
                default=float(merged_ctx.get(CONF_MPC_HORIZON_HOURS, DEFAULT_MPC_HORIZON_HOURS)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=6.0,
                    max=24.0,
                    step=1.0,
                    unit_of_measurement="h",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_MPC_ENERGY_WEIGHT,
                default=float(merged_ctx.get(CONF_MPC_ENERGY_WEIGHT, DEFAULT_MPC_ENERGY_WEIGHT)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.1,
                    max=20.0,
                    step=0.1,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_MPC_PEAK_TARIFF_RATIO,
                default=float(
                    merged_ctx.get(CONF_MPC_PEAK_TARIFF_RATIO, DEFAULT_MPC_PEAK_TARIFF_RATIO)
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1.0,
                    max=4.0,
                    step=0.1,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_MPC_CYCLE_PENALTY,
                default=float(merged_ctx.get(CONF_MPC_CYCLE_PENALTY, DEFAULT_MPC_CYCLE_PENALTY)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.0,
                    max=2.0,
                    step=0.05,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
        schema = vol.Schema(
            {
                vol.Required(STRATEGY_MPC): section(
                    vol.Schema(mpc_fields),
                    {"collapsed": False},
                )
            }
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_strategy(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 3: Comfort, Off-Peak Tariff, and Open-Window Presets."""
        if user_input is not None:
            return self._save_merged_options(user_input)

        curr = {**self.config_entry.data, **self.config_entry.options}
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_OFF_PEAK_START_ENTITY,
                    description={"suggested_value": curr.get(CONF_OFF_PEAK_START_ENTITY)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["input_datetime", "sensor"])
                ),
                vol.Optional(
                    CONF_OFF_PEAK_END_ENTITY,
                    description={"suggested_value": curr.get(CONF_OFF_PEAK_END_ENTITY)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["input_datetime", "sensor"])
                ),
                vol.Required(
                    CONF_OFF_PEAK_DURATION_HOURS,
                    default=float(
                        curr.get(CONF_OFF_PEAK_DURATION_HOURS, DEFAULT_OFF_PEAK_DURATION_HOURS)
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1.0,
                        max=16.0,
                        step=0.5,
                        unit_of_measurement="h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_OFF_PEAK_COMFORT_MARGIN,
                    default=float(
                        curr.get(CONF_OFF_PEAK_COMFORT_MARGIN, DEFAULT_OFF_PEAK_COMFORT_MARGIN)
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.0,
                        max=0.5,
                        step=0.05,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_OUTDOOR_PRECHARGE_MAX_TEMP,
                    default=float(
                        curr.get(
                            CONF_OUTDOOR_PRECHARGE_MAX_TEMP,
                            DEFAULT_OUTDOOR_PRECHARGE_MAX_TEMP,
                        )
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5.0,
                        max=20.0,
                        step=0.5,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_COMFORT_TEMP,
                    default=float(curr.get(CONF_COMFORT_TEMP, DEFAULT_TARGET_TEMP)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=15.0,
                        max=25.0,
                        step=0.5,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_ECO_TEMP,
                    default=float(curr.get(CONF_ECO_TEMP, DEFAULT_ECO_TEMP)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=10.0,
                        max=22.0,
                        step=0.5,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_SCHEDULE_ENTITY,
                    description={"suggested_value": curr.get(CONF_SCHEDULE_ENTITY)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="schedule")
                ),
                vol.Required(
                    CONF_AWAY_TEMP,
                    default=float(curr.get(CONF_AWAY_TEMP, DEFAULT_AWAY_TEMP)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5.0,
                        max=18.0,
                        step=0.5,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_COMFORT_SAFETY_DEFICIT,
                    default=float(
                        curr.get(CONF_COMFORT_SAFETY_DEFICIT, DEFAULT_COMFORT_SAFETY_DEFICIT)
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.3,
                        max=2.5,
                        step=0.1,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_RULE_B_MIN_THRESHOLD,
                    default=float(
                        curr.get(CONF_RULE_B_MIN_THRESHOLD, DEFAULT_RULE_B_MIN_THRESHOLD)
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.10,
                        max=1.00,
                        step=0.05,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_HARD_OVERSHOOT_MARGIN,
                    default=float(
                        curr.get(CONF_HARD_OVERSHOOT_MARGIN, DEFAULT_HARD_OVERSHOOT_MARGIN)
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.3,
                        max=2.5,
                        step=0.1,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_WINDOW_DETECTION,
                    default=bool(curr.get(CONF_WINDOW_DETECTION, DEFAULT_WINDOW_DETECTION)),
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_WINDOW_DETECTION_SENSOR,
                    description={"suggested_value": curr.get(CONF_WINDOW_DETECTION_SENSOR)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["binary_sensor", "input_boolean", "switch"])
                ),
                vol.Optional(
                    CONF_WINDOW_SENSOR,
                    description={"suggested_value": curr.get(CONF_WINDOW_SENSOR)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["binary_sensor", "input_boolean"])
                ),
                vol.Required(
                    CONF_POST_AIRING_RECOVERY_MINUTES,
                    default=int(
                        curr.get(
                            CONF_POST_AIRING_RECOVERY_MINUTES,
                            DEFAULT_POST_AIRING_RECOVERY_MINUTES,
                        )
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=180,
                        step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_POST_AIRING_RECOVERY_TOLERANCE,
                    default=float(
                        curr.get(
                            CONF_POST_AIRING_RECOVERY_TOLERANCE,
                            DEFAULT_POST_AIRING_RECOVERY_TOLERANCE,
                        )
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.0,
                        max=2.0,
                        step=0.1,
                        unit_of_measurement="°C",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="strategy", data_schema=schema)

    async def async_step_safeties(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 3: Compressor Mechanical Protections & Watchdogs."""
        if user_input is not None:
            return self._save_merged_options(user_input)

        curr = {**self.config_entry.data, **self.config_entry.options}
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_MIN_CYCLE_DURATION,
                    default=int(
                        curr.get(CONF_MIN_CYCLE_DURATION, 30)
                        if isinstance(curr.get(CONF_MIN_CYCLE_DURATION), (int, float))
                        else 30
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5,
                        max=120,
                        step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_MIN_OFF_CYCLE_DURATION,
                    default=int(
                        curr.get(CONF_MIN_OFF_CYCLE_DURATION, 15)
                        if isinstance(curr.get(CONF_MIN_OFF_CYCLE_DURATION), (int, float))
                        else 15
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5,
                        max=60,
                        step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_PEAK_MAX_RUN_DURATION,
                    default=int(
                        curr.get(CONF_PEAK_MAX_RUN_DURATION, 45)
                        if isinstance(curr.get(CONF_PEAK_MAX_RUN_DURATION), (int, float))
                        else 45
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=30,
                        max=180,
                        step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_MAX_CONTINUOUS_RUN_MINUTES,
                    default=int(
                        curr.get(
                            CONF_MAX_CONTINUOUS_RUN_MINUTES,
                            DEFAULT_MAX_CONTINUOUS_RUN_MINUTES,
                        )
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=30,
                        max=240,
                        step=15,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_MAX_CYCLES_PER_DAY,
                    default=int(curr.get(CONF_MAX_CYCLES_PER_DAY, DEFAULT_MAX_CYCLES)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=24,
                        step=1,
                        unit_of_measurement="cycles/day",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_THERMAL_RUNAWAY_DERIVATIVE,
                    default=float(
                        curr.get(
                            CONF_THERMAL_RUNAWAY_DERIVATIVE,
                            DEFAULT_THERMAL_RUNAWAY_DERIVATIVE,
                        )
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0.5,
                        max=3.0,
                        step=0.1,
                        unit_of_measurement="°C/h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_SENSOR_STALE_TIMEOUT_MINUTES,
                    default=int(
                        curr.get(
                            CONF_SENSOR_STALE_TIMEOUT_MINUTES,
                            DEFAULT_SENSOR_STALE_TIMEOUT_MINUTES,
                        )
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=360,
                        step=15,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="safeties", data_schema=schema)

    async def async_step_wiring(
        self, user_input: dict[str, Any] | None = None
    ) -> OptionsFlowResult:
        """Category 4: Sensors, Physical Actuator Wiring & Simulation Mode."""
        if user_input is not None:
            return self._save_merged_options(user_input)

        curr = {**self.config_entry.data, **self.config_entry.options}
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_WEATHER_ENTITY,
                    default=curr.get(CONF_WEATHER_ENTITY, ""),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["weather"])
                ),
                vol.Optional(
                    CONF_HEATER,
                    description={"suggested_value": curr.get(CONF_HEATER)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["switch", "climate", "input_boolean"])
                ),
                vol.Required(
                    CONF_POWER_WATTS,
                    default=float(curr.get(CONF_POWER_WATTS, DEFAULT_POWER_WATTS)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=500.0,
                        max=30000.0,
                        step=10.0,
                        unit_of_measurement="W",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_DRY_RUN,
                    default=bool(curr.get(CONF_DRY_RUN, DEFAULT_DRY_RUN)),
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_OBSERVED_HEATER,
                    description={"suggested_value": curr.get(CONF_OBSERVED_HEATER)},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=["switch", "climate", "input_boolean"])
                ),
                vol.Required(
                    CONF_AUTO_TUNE_MIN_DAYS,
                    default=int(curr.get(CONF_AUTO_TUNE_MIN_DAYS, DEFAULT_AUTO_TUNE_MIN_DAYS)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=3,
                        max=30,
                        step=1,
                        unit_of_measurement="d",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="wiring", data_schema=schema)
