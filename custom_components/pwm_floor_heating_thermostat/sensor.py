"""Diagnostic sensor platform support for PWM Floor Heating Thermostat."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTR_EARLIEST_TRANSITION_TIME,
    ATTR_NEXT_TRANSITION_REASON,
    ATTR_NEXT_TRANSITION_TYPE,
    CONF_ACTIVE_MODEL,
    CONF_SHADOW_MODELS,
    DECISION_OPTIONS,
    DEFAULT_ACTIVE_MODEL,
    DOMAIN,
    FSM_IDLE,
    FSM_RUNNING_MIN_LOCK,
    FSM_RUNNING_NORMAL,
    FSM_WAITING_MIN_OFF,
    INTEGRATION_VERSION,
)
from .coordinator import PwmThermostatCoordinator
from .models import get_model_class

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class PwmSensorEntityDescription(SensorEntityDescription):
    """Detailed description of a PWM diagnostic sensor."""

    value_fn: Callable[[Any], Any] = lambda x: None
    display_name: str | None = None


SENSOR_TYPES: tuple[PwmSensorEntityDescription, ...] = (
    PwmSensorEntityDescription(
        key="temp_projected_ahead",
        translation_key="temp_projected_ahead",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._temp_projected, 2)
        if hasattr(t, "_temp_projected") and t._temp_projected is not None
        else None,
    ),
    PwmSensorEntityDescription(
        key="temp_predicted_for_now",
        translation_key="temp_predicted_for_now",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._temp_predicted_for_now, 2)
        if hasattr(t, "_temp_predicted_for_now") and t._temp_predicted_for_now is not None
        else None,
    ),
    PwmSensorEntityDescription(
        key="temp_derivative_hourly",
        translation_key="temp_derivative_hourly",
        native_unit_of_measurement=f"{UnitOfTemperature.CELSIUS}/h",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._derivative_smooth, 3)
        if hasattr(t, "_derivative_smooth") and isinstance(t._derivative_smooth, int | float)
        else (
            round(t._temp_derivative, 3)
            if hasattr(t, "_temp_derivative") and isinstance(t._temp_derivative, int | float)
            else None
        ),
    ),
    PwmSensorEntityDescription(
        key="model_error",
        translation_key="model_error",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: t._model_error if hasattr(t, "_model_error") else None,
    ),
    PwmSensorEntityDescription(
        key="model_error_rms",
        translation_key="model_error_rms",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: t._model_error_rms if hasattr(t, "_model_error_rms") else None,
    ),
    PwmSensorEntityDescription(
        key="forecast_energy_need_24h_kwh",
        translation_key="forecast_energy_need_24h_kwh",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._forecast_energy_need_24h_kwh, 2)
        if hasattr(t, "_forecast_energy_need_24h_kwh") and t._forecast_energy_need_24h_kwh is not None
        else None,
    ),
    PwmSensorEntityDescription(
        key="slab_energy_in_transit_kwh",
        translation_key="slab_energy_in_transit_kwh",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._slab_energy_in_transit_kwh, 2)
        if hasattr(t, "_slab_energy_in_transit_kwh") and t._slab_energy_in_transit_kwh is not None
        else None,
    ),
    PwmSensorEntityDescription(
        key="planned_heating_hours",
        translation_key="planned_heating_hours",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._planned_heating_hours, 2)
        if hasattr(t, "_planned_heating_hours") and t._planned_heating_hours is not None
        else None,
    ),
    PwmSensorEntityDescription(
        key="heat_loss_measured_wk",
        translation_key="heat_loss_measured_wk",
        native_unit_of_measurement="W/K",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: t._heat_loss_measured_wk if hasattr(t, "_heat_loss_measured_wk") else None,
    ),
    PwmSensorEntityDescription(
        key="fsm_state",
        translation_key="fsm_state",
        device_class=SensorDeviceClass.ENUM,
        options=[FSM_IDLE, FSM_RUNNING_MIN_LOCK, FSM_RUNNING_NORMAL, FSM_WAITING_MIN_OFF],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: t._fsm_state if hasattr(t, "_fsm_state") else None,
    ),
    PwmSensorEntityDescription(
        key="next_transition_time",
        translation_key="next_transition_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: t._next_transition_time if hasattr(t, "_next_transition_time") else None,
    ),
    PwmSensorEntityDescription(
        key="decision",
        translation_key="decision",
        device_class=SensorDeviceClass.ENUM,
        options=DECISION_OPTIONS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: t._decision_key if hasattr(t, "_decision_key") else None,
    ),
    PwmSensorEntityDescription(
        key="slab_power_w",
        translation_key="slab_power_w",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._slab_power_w, 1)
        if hasattr(t, "_slab_power_w") and t._slab_power_w is not None
        else None,
    ),
    PwmSensorEntityDescription(
        key="heat_loss_power_w",
        translation_key="heat_loss_power_w",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._heat_loss_power_w, 1)
        if hasattr(t, "_heat_loss_power_w") and t._heat_loss_power_w is not None
        else None,
    ),
    PwmSensorEntityDescription(
        key="residual_power_w",
        translation_key="residual_power_w",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda t: round(t._residual_power_w, 1)
        if hasattr(t, "_residual_power_w") and t._residual_power_w is not None
        else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up diagnostic sensors for a PWM thermostat entry."""
    data = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not data:
        _LOGGER.warning("Coordinator not found in hass.data for entry %s", entry.entry_id)
        return

    if isinstance(data, PwmThermostatCoordinator):
        coordinator = data
    else:
        # Wrap legacy thermostat mock into coordinator for compatibility
        coordinator = PwmThermostatCoordinator(hass, entry)
        coordinator.register_thermostat(data)

    entities = [
        PwmDiagnosticSensor(coordinator, description, entry)
        for description in SENSOR_TYPES
    ]

    active_model = entry.options.get(
        CONF_ACTIVE_MODEL, entry.data.get(CONF_ACTIVE_MODEL, DEFAULT_ACTIVE_MODEL)
    )
    shadow_models = entry.options.get(CONF_SHADOW_MODELS, entry.data.get(CONF_SHADOW_MODELS, [])) or []
    for mid in dict.fromkeys(str(m) for m in shadow_models if str(m) != active_model):
        entities.extend(_build_shadow_sensors(coordinator, entry, mid))

    async_add_entities(entities)


def _build_shadow_sensors(
    coordinator: PwmThermostatCoordinator,
    entry: ConfigEntry,
    model_id: str,
) -> list[PwmDiagnosticSensor]:
    """Create diagnostic sensors for a passive shadow model."""
    model_cls = get_model_class(model_id)
    label = model_cls.short_label or model_cls.display_name or model_id

    def _snap(t: Any) -> Any:
        snaps = getattr(t, "_shadow_snapshots", None)
        return snaps.get(model_id) if isinstance(snaps, dict) else None

    specs: list[PwmSensorEntityDescription] = [
        PwmSensorEntityDescription(
            key=f"shadow_{model_id}_projected_temp",
            display_name=f"Shadow {label} projected temperature",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda t, _s=_snap: getattr(_s(t), "projected_temp", None),
        ),
        PwmSensorEntityDescription(
            key=f"shadow_{model_id}_predicted_for_now",
            display_name=f"Shadow {label} predicted for now",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda t, _s=_snap: getattr(_s(t), "predicted_for_now", None),
        ),
        PwmSensorEntityDescription(
            key=f"shadow_{model_id}_model_error_rms",
            display_name=f"Shadow {label} model error RMS (24h)",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda t, _s=_snap: getattr(_s(t), "model_error_rms", None),
        ),
    ]
    if model_cls.supports_slab_temp:
        specs.append(
            PwmSensorEntityDescription(
                key=f"shadow_{model_id}_slab_temp_est",
                display_name=f"Shadow {label} slab temperature",
                native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                device_class=SensorDeviceClass.TEMPERATURE,
                state_class=SensorStateClass.MEASUREMENT,
                entity_category=EntityCategory.DIAGNOSTIC,
                value_fn=lambda t, _s=_snap: getattr(_s(t), "slab_temp_est", None),
            )
        )
    return [PwmDiagnosticSensor(coordinator, desc, entry) for desc in specs]


class PwmDiagnosticSensor(CoordinatorEntity[PwmThermostatCoordinator], SensorEntity):
    """Diagnostic companion sensor for PWM thermostat."""

    _attr_has_entity_name = True
    entity_description: PwmSensorEntityDescription

    def __init__(
        self,
        coordinator: PwmThermostatCoordinator,
        description: PwmSensorEntityDescription,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the companion sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._entry = entry
        self._unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_unique_id = self._unique_id
        if description.display_name is not None:
            self._attr_name = description.display_name

    @property
    def native_value(self) -> Any:
        """Return native value computed from master thermostat."""
        t = self.coordinator.thermostat
        if t is None:
            return None
        return self.entity_description.value_fn(t)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes for diagnostic sensors."""
        t = self.coordinator.thermostat
        if t is None:
            return {}
        if self.entity_description.key == "decision":
            return {
                "detail": getattr(t, "_decision_reason", None),
            }
        if self.entity_description.key == "next_transition_time":
            earliest = getattr(t, "_earliest_transition_time", None)
            return {
                ATTR_NEXT_TRANSITION_TYPE: getattr(t, "_next_transition_type", "none"),
                ATTR_NEXT_TRANSITION_REASON: getattr(t, "_next_transition_reason", "none"),
                ATTR_EARLIEST_TRANSITION_TIME: (
                    earliest.isoformat() if isinstance(earliest, datetime) else None
                ),
            }
        return {}

    @property
    def device_info(self) -> DeviceInfo | None:
        """Attach to the same device as the master thermostat."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name=self._entry.title,
            manufacturer="Nitrogene",
            model="PWM Thermodynamic Underfloor Thermostat",
            sw_version=INTEGRATION_VERSION,
        )
