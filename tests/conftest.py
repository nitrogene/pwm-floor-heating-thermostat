"""pytest configuration and mocks for pwm_floor_heating_thermostat."""

import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

# Add project paths to sys.path
root_dir = Path(__file__).resolve().parent.parent
for p in [root_dir, root_dir / "custom_components", root_dir / "custom_components" / "pwm_floor_heating_thermostat"]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

# Mock Home Assistant modules if not present in the local environment
ha_modules = [
    "homeassistant",
    "homeassistant.core",
    "homeassistant.const",
    "homeassistant.helpers",
    "homeassistant.helpers.config_validation",
    "homeassistant.helpers.entity_platform",
    "homeassistant.helpers.event",
    "homeassistant.helpers.restore_state",
    "homeassistant.helpers.storage",
    "homeassistant.helpers.typing",
    "homeassistant.helpers.selector",
    "homeassistant.helpers.device_registry",
    "homeassistant.helpers.dispatcher",
    "homeassistant.helpers.update_coordinator",
    "homeassistant.components",
    "homeassistant.components.climate",
    "homeassistant.components.diagnostics",
    "homeassistant.components.sensor",
    "homeassistant.config_entries",
    "homeassistant.data_entry_flow",
    "homeassistant.util",
    "homeassistant.util.dt",
    "voluptuous",
]

for mod in ha_modules:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

# Link sub-modules to parent modules so 'from a.b import c' works seamlessly
for mod_name in ha_modules:
    parts = mod_name.split(".")
    for i in range(1, len(parts)):
        parent_name = ".".join(parts[:i])
        sub_name = ".".join(parts[: i + 1])
        child_attr = parts[i]
        setattr(sys.modules[parent_name], child_attr, sys.modules[sub_name])


# Core decorators
def mock_callback(func):
    """Transparent callback decorator."""
    return func


import homeassistant.core as ha_core  # noqa: E402

ha_core.callback = mock_callback
sys.modules["homeassistant.core"].callback = mock_callback
sys.modules["homeassistant"].core.callback = mock_callback

# Diagnostics mock
sys.modules["homeassistant.components.diagnostics"].async_redact_data.side_effect = lambda data, to_redact: data


# Base entity classes to avoid metaclass conflicts with MagicMock
class MockEntity:
    """Home Assistant mock Entity."""

    def __init__(self, *args, **kwargs):
        pass

    @property
    def unique_id(self) -> str | None:
        return getattr(self, "_attr_unique_id", None)

    @property
    def has_entity_name(self) -> bool:
        return getattr(self, "_attr_has_entity_name", False)

    def async_on_remove(self, func):
        pass

    async def async_added_to_hass(self):
        pass

    async def async_will_remove_from_hass(self):
        pass

    def async_write_ha_state(self):
        pass


class MockClimateEntity(MockEntity):
    """Mock ClimateEntity."""


class MockSensorEntity(MockEntity):
    """Mock SensorEntity."""


class MockDataUpdateCoordinator:
    """Mock DataUpdateCoordinator."""

    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, logger, name, update_interval=None):
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self._listeners = []
        self.data = None

    def async_add_listener(self, update_callback, context=None):
        self._listeners.append(update_callback)
        return lambda: self._listeners.remove(update_callback) if update_callback in self._listeners else None

    def async_update_listeners(self):
        for listener in list(self._listeners):
            listener()


class MockCoordinatorEntity(MockEntity):
    """Mock CoordinatorEntity."""

    def __class_getitem__(cls, item):
        return cls

    def __init__(self, coordinator, context=None):
        super().__init__()
        self.coordinator = coordinator

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if hasattr(self.coordinator, "async_add_listener"):
            self.coordinator.async_add_listener(self._handle_coordinator_update)

    def _handle_coordinator_update(self):
        self.async_write_ha_state()


class MockRestoreEntity(MockEntity):
    """Mock RestoreEntity."""

    async def async_get_last_state(self):
        return None


class MockStore:
    """In-memory mock of homeassistant.helpers.storage.Store."""

    _backing: dict[tuple[int, str], Any] = {}

    def __init__(self, hass, version: int, key: str):
        self.hass = hass
        self.version = version
        self.key = key

    def __class_getitem__(cls, item):
        return cls

    async def async_load(self) -> Any:
        return self._backing.get((id(self.hass), self.key))

    async def async_save(self, data: Any) -> None:
        self._backing[(id(self.hass), self.key)] = data

    def async_delay_save(self, data_func, delay: float = 0) -> None:
        self._backing[(id(self.hass), self.key)] = data_func()


import homeassistant.components.climate as climate_mod  # noqa: E402
import homeassistant.components.sensor as sensor_mod  # noqa: E402
import homeassistant.helpers.restore_state as restore_mod  # noqa: E402
import homeassistant.helpers.storage as storage_mod  # noqa: E402

storage_mod.Store = MockStore

climate_mod.ClimateEntity = MockClimateEntity
climate_mod.PLATFORM_SCHEMA = MagicMock()
climate_mod.PLATFORM_SCHEMA.extend = MagicMock(return_value=MagicMock())
climate_mod.ClimateEntityFeature = MagicMock()
climate_mod.ClimateEntityFeature.TARGET_TEMPERATURE = 1
climate_mod.ClimateEntityFeature.PRESET_MODE = 2
climate_mod.HVACMode = MagicMock()
climate_mod.HVACMode.HEAT = "heat"
climate_mod.HVACMode.OFF = "off"
climate_mod.HVACAction = MagicMock()
climate_mod.HVACAction.HEATING = "heating"
climate_mod.HVACAction.IDLE = "idle"
climate_mod.HVACAction.OFF = "off"
climate_mod.PRESET_AWAY = "away"
climate_mod.PRESET_COMFORT = "comfort"
climate_mod.PRESET_ECO = "eco"
climate_mod.PRESET_NONE = "none"


@dataclass(frozen=True, kw_only=True)
class MockSensorEntityDescription:
    """Mock SensorEntityDescription."""

    key: str
    device_class: Any = None
    state_class: Any = None
    entity_category: Any = None
    native_unit_of_measurement: str | None = None
    translation_key: str | None = None
    options: list[str] | None = None


sensor_mod.SensorEntity = MockSensorEntity
sensor_mod.SensorEntityDescription = MockSensorEntityDescription
sensor_mod.SensorDeviceClass = MagicMock()
sensor_mod.SensorDeviceClass.TEMPERATURE = "temperature"
sensor_mod.SensorDeviceClass.ENERGY = "energy"
sensor_mod.SensorDeviceClass.DURATION = "duration"
sensor_mod.SensorDeviceClass.ENUM = "enum"
sensor_mod.SensorStateClass = MagicMock()
sensor_mod.SensorStateClass.MEASUREMENT = "measurement"

restore_mod.RestoreEntity = MockRestoreEntity

import homeassistant.helpers.update_coordinator as coord_mod  # noqa: E402

coord_mod.DataUpdateCoordinator = MockDataUpdateCoordinator
coord_mod.CoordinatorEntity = MockCoordinatorEntity

# Standard Home Assistant constants and types
import homeassistant.const as ha_const  # noqa: E402
import homeassistant.util.dt as dt_mock  # noqa: E402

dt_mock.DEFAULT_TIME_ZONE = UTC


def _mock_set_default_time_zone(tz):
    dt_mock.DEFAULT_TIME_ZONE = tz


def _mock_as_local(dattim: datetime) -> datetime:
    if dattim.tzinfo is None:
        return dattim.replace(tzinfo=dt_mock.DEFAULT_TIME_ZONE)
    return dattim.astimezone(dt_mock.DEFAULT_TIME_ZONE)


def _mock_as_utc(dattim: datetime) -> datetime:
    if dattim.tzinfo is None:
        dattim = dattim.replace(tzinfo=dt_mock.DEFAULT_TIME_ZONE)
    return dattim.astimezone(UTC)


dt_mock.set_default_time_zone = _mock_set_default_time_zone
dt_mock.as_local = _mock_as_local
dt_mock.as_utc = _mock_as_utc
dt_mock.utcnow.side_effect = lambda: datetime.now(UTC)
dt_mock.now.side_effect = lambda tz=None: datetime.now(tz or dt_mock.DEFAULT_TIME_ZONE)
dt_mock.parse_datetime.side_effect = lambda s: datetime.fromisoformat(s) if isinstance(s, str) else s

ha_const.Platform = MagicMock()
ha_const.Platform.CLIMATE = "climate"
ha_const.Platform.SENSOR = "sensor"
ha_const.EntityCategory = MagicMock()
ha_const.EntityCategory.DIAGNOSTIC = "diagnostic"
ha_const.CONF_NAME = "name"
ha_const.CONF_UNIQUE_ID = "unique_id"
ha_const.ATTR_TEMPERATURE = "temperature"
ha_const.EVENT_HOMEASSISTANT_START = "homeassistant_start"
ha_const.PRECISION_TENTHS = 0.1
ha_const.UnitOfTemperature = MagicMock()
ha_const.UnitOfTemperature.CELSIUS = "°C"
ha_const.UnitOfEnergy = MagicMock()
ha_const.UnitOfEnergy.KILO_WATT_HOUR = "kWh"
ha_const.UnitOfTime = MagicMock()
ha_const.UnitOfTime.HOURS = "h"

# Home Assistant selectors
import homeassistant.helpers.selector as selector  # noqa: E402


class MockSelector:
    """Generic mock for Home Assistant UI selectors."""

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs


selector.EntitySelector = MockSelector
selector.EntitySelectorConfig = MockSelector
selector.NumberSelector = MockSelector
selector.NumberSelectorConfig = MockSelector
selector.NumberSelectorMode = MagicMock()
selector.NumberSelectorMode.BOX = "box"
selector.NumberSelectorMode.SLIDER = "slider"
selector.BooleanSelector = MockSelector
selector.TextSelector = MockSelector

# Config validation mock
import homeassistant.helpers.config_validation as cv_mock  # noqa: E402


def mock_time_period(val):
    """Mock Home Assistant cv.time_period."""
    if isinstance(val, timedelta):
        return val
    if isinstance(val, str):
        parts = val.split(":")
        if len(parts) == 3:
            return timedelta(hours=int(parts[0]), minutes=int(parts[1]), seconds=int(parts[2]))
        if len(parts) == 2:
            return timedelta(minutes=int(parts[0]), seconds=int(parts[1]))
    if isinstance(val, (int, float)):
        return timedelta(seconds=val)
    return timedelta(seconds=0)


cv_mock.time_period.side_effect = mock_time_period

# Device Registry
import homeassistant.helpers.device_registry as dr  # noqa: E402

dr.DeviceInfo = MagicMock

# Config Entries Mocks
import homeassistant.config_entries as ce  # noqa: E402


class MockConfigFlow:
    """Mock ConfigFlow for unit testing."""

    def __init_subclass__(cls, domain=None, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.domain = domain

    def __init__(self):
        self.unique_id = None
        self._configured_ids = set()

    async def async_set_unique_id(self, unique_id: str):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self):
        if self.unique_id in self._configured_ids:
            raise Exception("already_configured")

    def async_create_entry(self, *, title: str, data: dict):
        return {"type": "create_entry", "title": title, "data": data}

    def async_show_form(
        self,
        *,
        step_id: str,
        data_schema=None,
        errors=None,
        description_placeholders=None,
    ):
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": errors or {},
            "description_placeholders": description_placeholders or {},
        }

    def async_show_menu(
        self,
        *,
        step_id: str,
        menu_options: list[str] | dict[str, str],
        description_placeholders=None,
    ):
        return {
            "type": "menu",
            "step_id": step_id,
            "menu_options": menu_options,
            "description_placeholders": description_placeholders,
        }


class MockOptionsFlow:
    """Mock OptionsFlow for unit testing."""

    def __init__(self, config_entry=None):
        self.config_entry = config_entry

    def async_create_entry(self, *, title: str = "", data: dict):
        return {"type": "create_entry", "title": title, "data": data}

    def async_show_form(
        self,
        *,
        step_id: str,
        data_schema=None,
        errors=None,
        description_placeholders=None,
    ):
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": errors or {},
            "description_placeholders": description_placeholders or {},
        }

    def async_show_menu(
        self,
        *,
        step_id: str,
        menu_options: list[str] | dict[str, str],
        description_placeholders=None,
    ):
        return {
            "type": "menu",
            "step_id": step_id,
            "menu_options": menu_options,
            "description_placeholders": description_placeholders,
        }


class MockConfigEntry:
    """Mock ConfigEntry representing a configured integration instance."""

    def __init__(self, entry_id: str, title: str, data: dict, options: dict | None = None):
        self.entry_id = entry_id
        self.title = title
        self.data = dict(data)
        self.options = dict(options) if options else {}
        self.update_listeners = []

    def add_update_listener(self, listener):
        self.update_listeners.append(listener)
        return lambda: self.update_listeners.remove(listener)

    def async_on_unload(self, callback):
        pass


ce.ConfigFlow = MockConfigFlow
ce.OptionsFlow = MockOptionsFlow
ce.ConfigEntry = MockConfigEntry
ce.MockConfigEntry = MockConfigEntry
sys.modules["homeassistant.config_entries"].ConfigEntry = MockConfigEntry
sys.modules["homeassistant.config_entries"].MockConfigEntry = MockConfigEntry
sys.modules["homeassistant"].config_entries.ConfigEntry = MockConfigEntry
sys.modules["homeassistant"].config_entries.MockConfigEntry = MockConfigEntry
