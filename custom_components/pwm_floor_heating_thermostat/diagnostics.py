"""Diagnostics support for PWM Floor Heating Thermostat."""

from __future__ import annotations

from typing import Any

try:
    from homeassistant.components.diagnostics import async_redact_data
except ImportError:
    def async_redact_data(data: dict[str, Any], to_redact: list[str]) -> dict[str, Any]:
        """Transparent fallback if components.diagnostics cannot be imported directly."""
        return data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN, MULTI_ZONE_STARTUP_COOLDOWN_SECONDS
from .coordinator import PwmThermostatCoordinator

TO_REDACT: list[str] = []


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostic data for a config entry."""
    diagnostics_data: dict[str, Any] = {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "data": dict(entry.data),
        "options": dict(entry.options),
    }

    # Retrieve live thermostat state if registered
    thermostats = hass.data.get(DOMAIN, {})
    thermostat = thermostats.get(entry.entry_id)
    if isinstance(thermostat, PwmThermostatCoordinator) and thermostat.thermostat is not None:
        thermostat = thermostat.thermostat

    if thermostat:
        stagger_sec = MULTI_ZONE_STARTUP_COOLDOWN_SECONDS
        peak_dur = getattr(thermostat, "_peak_max_run_duration", None)
        peak_dur_min = int(peak_dur.total_seconds() // 60) if peak_dur else None

        diagnostics_data["thermostat_live_state"] = {
            "name": getattr(thermostat, "_name", None),
            "unique_id": getattr(thermostat, "_unique_id", None),
            "fsm_state": getattr(thermostat, "_fsm_state", None),
            "hvac_mode": getattr(thermostat, "_hvac_mode", None),
            "preset_mode": getattr(thermostat, "_preset_mode", None),
            "target_temperature": getattr(thermostat, "_target_temp", None),
            "current_temperature": getattr(thermostat, "_cur_temp", None),
            "outdoor_temperature": getattr(thermostat, "_outdoor_temp", None),
            "decision_reason": getattr(thermostat, "_decision_reason", None),
            "temp_derivative_hourly": (
                getattr(thermostat, "_derivative_smooth", None)
                if isinstance(getattr(thermostat, "_derivative_smooth", None), int | float)
                else getattr(thermostat, "_temp_derivative", None)
            ),
            "temp_projected_ahead": getattr(thermostat, "_temp_projected", None),
            "temp_predicted_for_now": getattr(thermostat, "_temp_predicted_for_now", None),
            "dead_time_hours": getattr(thermostat, "_dead_time", None),
            "effective_dead_time_hours": getattr(thermostat, "_effective_dead_time", None),
            "dead_time_measured_hours": getattr(thermostat, "_dead_time_measured_hours", None),
            "dead_time_samples_count": getattr(thermostat, "_dead_time_samples_count", None),
            "auto_calibrate_dead_time": getattr(thermostat, "_auto_calibrate_dead_time", None),
            "model_error": getattr(thermostat, "_model_error", None),
            "heat_loss_factor_wk": getattr(thermostat, "_heat_loss", None),
            "effective_heat_loss_wk": getattr(thermostat, "_effective_heat_loss", None),
            "thermal_capacity_kwh_k": (
                thermostat._effective_thermal_capacity_kwh_k()
                if hasattr(thermostat, "_effective_thermal_capacity_kwh_k")
                else getattr(thermostat, "_thermal_capacity_kwh_k", None)
            ),
            "auto_calibrate_heat_loss": getattr(thermostat, "_auto_calibrate_heat_loss", None),
            "heat_loss_confidence_samples": getattr(thermostat, "_heat_loss_confidence_samples", None),
            "compressor_power_watts": getattr(thermostat, "_power_watts", None),
            "slab_power_w": getattr(thermostat, "_slab_power_w", None),
            "heat_loss_power_w": getattr(thermostat, "_heat_loss_power_w", None),
            "residual_power_w": getattr(thermostat, "_residual_power_w", None),
            "demand_curve_tier": getattr(thermostat, "_demand_curve_tier", None),
            "off_peak_comfort_margin": getattr(thermostat, "_off_peak_comfort_margin", None),
            "heating_hours_done_today": getattr(thermostat, "_hours_run_today", 0.0),
            "window_detection_active": getattr(thermostat, "_window_detection_enabled", None),
            "window_open_detected": getattr(thermostat, "_window_open", None),
            "heat_loss_measured_wk": getattr(thermostat, "_heat_loss_measured_wk", None),
            "heat_loss_samples_count": getattr(thermostat, "_heat_loss_samples_count", None),
            "dry_run": getattr(thermostat, "_dry_run", None),
            "simulated_heater_state": getattr(thermostat, "_simulated_heater_state", None),
            "stagger_delay_sec": stagger_sec,
            "weather_entity": getattr(thermostat, "_weather_entity", None),
            "forecast_outdoor_temp_24h": getattr(thermostat, "_forecast_outdoor_temp_24h", None),
            "weather_outage_fallback_active": getattr(thermostat, "_weather_outage_fallback_active", None),
            "peak_max_run_duration_min": peak_dur_min,
            "compressor_cycles_today": getattr(thermostat, "_cycles_today", None),
            "max_cycles_budget": getattr(thermostat, "_max_cycles", None),
            "fault_latched": getattr(thermostat, "_fault_latched", None),
            "consecutive_actuator_failures": getattr(thermostat, "_consecutive_actuator_failures", 0),
            "control_strategy": getattr(thermostat, "_control_strategy", None),
            "shadow_strategy_enabled": getattr(thermostat, "_shadow_strategy_enabled", False),
            "shadow_strategy_decision": getattr(thermostat, "_shadow_strategy_decision", None),
            "extra_state_attributes": getattr(thermostat, "extra_state_attributes", {}),
        }

    return async_redact_data(diagnostics_data, TO_REDACT)
