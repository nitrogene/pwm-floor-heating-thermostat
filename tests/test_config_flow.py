"""Tests for configuration flow (Config Flow) and options flow (Options Flow)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import MockConfigEntry
from homeassistant.const import CONF_NAME

from custom_components.pwm_floor_heating_thermostat import (
    async_reload_entry,
)
from custom_components.pwm_floor_heating_thermostat import (
    async_setup_entry as init_async_setup_entry,
)
from custom_components.pwm_floor_heating_thermostat import (
    async_unload_entry as init_async_unload_entry,
)
from custom_components.pwm_floor_heating_thermostat import (
    config_flow as config_flow_mod,
)
from custom_components.pwm_floor_heating_thermostat.climate import (
    PwmFloorHeatingThermostat,
)
from custom_components.pwm_floor_heating_thermostat.climate import (
    async_setup_entry as climate_async_setup_entry,
)
from custom_components.pwm_floor_heating_thermostat.config_flow import (
    PwmFloorHeatingConfigFlow,
    PwmFloorHeatingOptionsFlowHandler,
)
from custom_components.pwm_floor_heating_thermostat.const import (
    CONF_ACTIVE_MODEL,
    CONF_DEAD_TIME,
    CONF_DRY_RUN,
    CONF_HEAT_LOSS,
    CONF_HEATER,
    CONF_OUTDOOR_SENSOR,
    CONF_POWER_WATTS,
    CONF_RC2_P_CHAUFFE,
    CONF_SHADOW_MODELS,
    CONF_TARGET_SENSOR,
    CONF_THERMAL_CAPACITY,
    DOMAIN,
    MODEL_GAMMA_1D,
    MODEL_RC_2NODE,
)


def test_config_flow_shows_form():
    """Verify that user step without input displays the configuration form."""

    async def _test():
        flow = PwmFloorHeatingConfigFlow()
        result = await flow.async_step_user(user_input=None)

        assert result["type"] == "form"
        assert result["step_id"] == "user"
        assert result["errors"] == {}

    asyncio.run(_test())


def test_config_flow_missing_sensors():
    """Verify rejection with errors if required sensors are missing."""

    async def _test():
        flow = PwmFloorHeatingConfigFlow()

        # No sensors provided
        result = await flow.async_step_user(user_input={CONF_NAME: "Salon"})
        assert result["type"] == "form"
        assert result["errors"][CONF_TARGET_SENSOR] == "missing_target_sensor"
        assert result["errors"][CONF_OUTDOOR_SENSOR] == "missing_outdoor_sensor"

        # Outdoor sensor missing
        result2 = await flow.async_step_user(
            user_input={
                CONF_NAME: "Salon",
                CONF_TARGET_SENSOR: "sensor.temperature_salon",
            }
        )
        assert result2["type"] == "form"
        assert CONF_TARGET_SENSOR not in result2["errors"]
        assert result2["errors"][CONF_OUTDOOR_SENSOR] == "missing_outdoor_sensor"

    asyncio.run(_test())


def test_config_flow_heater_required_when_not_dry_run():
    """Verify error if heater switch is missing when dry_run is False."""

    async def _test():
        flow = PwmFloorHeatingConfigFlow()
        user_input = {
            CONF_NAME: "Salon Thermostat",
            CONF_TARGET_SENSOR: "sensor.temp_salon",
            CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
            CONF_DRY_RUN: False,
            CONF_HEATER: None,
        }

        result = await flow.async_step_user(user_input=user_input)
        assert result["type"] == "form"
        assert result["errors"][CONF_HEATER] == "heater_required_unless_dry_run"

    asyncio.run(_test())


def test_config_flow_success():
    """Verify successful entry creation with unique identifier."""

    async def _test():
        flow = PwmFloorHeatingConfigFlow()
        user_input = {
            CONF_NAME: "Salon Thermostat",
            CONF_TARGET_SENSOR: "sensor.temp_salon",
            CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
            "weather_entity": "weather.home",
            CONF_HEATER: "switch.relais_salon",
            CONF_HEAT_LOSS: 35.0,
            CONF_POWER_WATTS: 6500.0,
            CONF_THERMAL_CAPACITY: 15.0,
            CONF_DEAD_TIME: 2.25,
            CONF_DRY_RUN: True,
        }

        result = await flow.async_step_user(user_input=user_input)

        assert result["type"] == "create_entry"
        assert result["title"] == "Salon Thermostat"
        assert result["data"] == user_input
        assert flow.unique_id == "sensor.temp_salon_switch.relais_salon"

    asyncio.run(_test())


def test_config_flow_abort_if_already_configured():
    """Verify abort if unique_id is already configured."""

    async def _test():
        flow = PwmFloorHeatingConfigFlow()
        flow._configured_ids.add("sensor.temp_salon_switch.relais_salon")

        user_input = {
            CONF_NAME: "Salon Thermostat",
            CONF_TARGET_SENSOR: "sensor.temp_salon",
            CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
            "weather_entity": "weather.home",
            CONF_HEATER: "switch.relais_salon",
        }

        with pytest.raises(Exception, match="already_configured"):
            await flow.async_step_user(user_input=user_input)

    asyncio.run(_test())


def test_options_flow_shows_form():
    """Verify prefilled options form display."""

    async def _test():
        entry = MockConfigEntry(
            entry_id="test_entry_123",
            title="Salon Thermostat",
            data={
                CONF_NAME: "Salon Thermostat",
                CONF_TARGET_SENSOR: "sensor.temp_salon",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
                CONF_HEAT_LOSS: 40.0,
                CONF_DRY_RUN: True,
            },
        )

        handler = PwmFloorHeatingConfigFlow.async_get_options_flow(entry)
        assert isinstance(handler, PwmFloorHeatingOptionsFlowHandler)

        result = await handler.async_step_init(user_input=None)
        assert result["type"] == "menu"
        assert result["step_id"] == "init"
        assert result["menu_options"] == [
            "model_select",
            "strategy_select",
            "strategy",
            "safeties",
            "wiring",
        ]

    asyncio.run(_test())


def test_options_flow_update_settings():
    """Verify options update across menu categories preserves existing options."""

    async def _test():
        entry = MockConfigEntry(
            entry_id="test_entry_123",
            title="Salon Thermostat",
            data={
                CONF_NAME: "Salon Thermostat",
                CONF_TARGET_SENSOR: "sensor.temp_salon",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
                CONF_HEAT_LOSS: 40.0,
                CONF_DRY_RUN: True,
            },
            options={
                CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                CONF_SHADOW_MODELS: [],
                CONF_DRY_RUN: True,
            },
        )

        handler = PwmFloorHeatingOptionsFlowHandler(entry)

        # Update wiring category (dry_run -> False, power_watts -> 6500.0)
        result_wiring = await handler.async_step_wiring(
            user_input={CONF_DRY_RUN: False, CONF_POWER_WATTS: 6500.0}
        )
        assert result_wiring["type"] == "create_entry"
        assert result_wiring["data"][CONF_DRY_RUN] is False
        assert result_wiring["data"][CONF_POWER_WATTS] == 6500.0
        assert result_wiring["data"][CONF_ACTIVE_MODEL] == MODEL_GAMMA_1D

        # Update model_select -> model_params
        with (
            patch.object(
                config_flow_mod.vol,
                "Schema",
                side_effect=lambda d: type("S", (), {"schema": d})(),
            ),
            patch.object(
                config_flow_mod.vol,
                "Optional",
                side_effect=lambda k, **kw: type("K", (), {"schema": k})(),
            ),
            patch.object(
                config_flow_mod.vol,
                "Required",
                side_effect=lambda k, **kw: type("K", (), {"schema": k})(),
            ),
        ):
            result_wiring_form = await handler.async_step_wiring(user_input=None)
            wiring_keys = {k.schema for k in result_wiring_form["data_schema"].schema}
            assert CONF_POWER_WATTS in wiring_keys

            result_select = await handler.async_step_model_select(
                user_input={
                    CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                    CONF_SHADOW_MODELS: [MODEL_RC_2NODE],
                }
            )
            assert result_select["type"] == "menu"
            assert result_select["step_id"] == "model_action"
            assert result_select["menu_options"] == [
                "model_params",
                "auto_tune_gamma_1d",
                "auto_tune_rc_2node",
            ]

            result_params_form = await handler.async_step_model_params()
            assert result_params_form["type"] == "form"
            assert result_params_form["step_id"] == "model_params"

            schema_keys = {k.schema for k in result_params_form["data_schema"].schema}
            assert MODEL_GAMMA_1D in schema_keys
            assert MODEL_RC_2NODE in schema_keys
            assert CONF_POWER_WATTS not in schema_keys
            assert "rc2_lookahead_hours" not in schema_keys

        new_model_options = {
            MODEL_GAMMA_1D: {
                CONF_HEAT_LOSS: 35.0,
                CONF_THERMAL_CAPACITY: 16.0,
                CONF_DEAD_TIME: 2.5,
            },
            MODEL_RC_2NODE: {
                CONF_RC2_P_CHAUFFE: 0.85,
            },
        }
        result_params = await handler.async_step_model_params(
            user_input=new_model_options
        )
        assert result_params["type"] == "create_entry"
        assert result_params["data"][CONF_HEAT_LOSS] == 35.0
        assert result_params["data"][CONF_RC2_P_CHAUFFE] == 0.85
        assert result_params["data"][CONF_SHADOW_MODELS] == [MODEL_RC_2NODE]
        assert result_params["data"][CONF_DRY_RUN] is True

    asyncio.run(_test())


def test_options_flow_model_params_filtering():
    """Verify model_params hides RC2 fields when rc_2node is not selected."""

    async def _test():
        entry = MockConfigEntry(
            entry_id="test_entry_456",
            title="Chambre Thermostat",
            data={
                CONF_NAME: "Chambre Thermostat",
                CONF_TARGET_SENSOR: "sensor.temp_chambre",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
            },
        )
        handler = PwmFloorHeatingOptionsFlowHandler(entry)
        with (
            patch.object(
                config_flow_mod.vol,
                "Schema",
                side_effect=lambda d: type("S", (), {"schema": d})(),
            ),
            patch.object(
                config_flow_mod.vol,
                "Optional",
                side_effect=lambda k, **kw: type("K", (), {"schema": k})(),
            ),
            patch.object(
                config_flow_mod.vol,
                "Required",
                side_effect=lambda k, **kw: type("K", (), {"schema": k})(),
            ),
        ):
            result_action = await handler.async_step_model_select(
                user_input={
                    CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                    CONF_SHADOW_MODELS: [],
                }
            )
            assert result_action["type"] == "menu"
            assert result_action["menu_options"] == ["model_params", "auto_tune_gamma_1d"]

            result = await handler.async_step_model_params()
            assert result["type"] == "form"
            assert result["step_id"] == "model_params"
            schema_keys = {k.schema for k in result["data_schema"].schema}
            assert MODEL_GAMMA_1D in schema_keys
            assert MODEL_RC_2NODE not in schema_keys

    asyncio.run(_test())


def test_options_flow_auto_tune_preview_not_saved_until_submit():
    """Verify Auto-Tune previews before/after values without saving until user submits."""
    from custom_components.pwm_floor_heating_thermostat.models.tuner import (
        EligibilityReport,
        TuneResult,
    )

    async def _test():
        entry = MockConfigEntry(
            entry_id="test_entry_tune",
            title="Salon Thermostat",
            data={
                CONF_NAME: "Salon Thermostat",
                CONF_TARGET_SENSOR: "sensor.temp_salon",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
            },
            options={
                CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                CONF_SHADOW_MODELS: [MODEL_RC_2NODE],
                CONF_RC2_P_CHAUFFE: 0.5,
            },
        )
        handler = PwmFloorHeatingOptionsFlowHandler(entry)
        handler.hass = MagicMock()
        handler.hass.async_add_executor_job = AsyncMock(
            return_value=TuneResult(
                model_id=MODEL_RC_2NODE,
                before_params={CONF_RC2_P_CHAUFFE: 0.5},
                after_params={CONF_RC2_P_CHAUFFE: 0.88685},
                rms_before=0.45,
                rms_after=0.22,
                improved=True,
                eligibility=EligibilityReport(
                    eligible=True,
                    reason_key=None,
                    days_covered=7.0,
                    cycle_count=10,
                    heating_hours=18.0,
                    mean_delta_t=14.0,
                    sample_count=2016,
                ),
            )
        )

        await handler.async_step_model_select(
            user_input={
                CONF_ACTIVE_MODEL: MODEL_GAMMA_1D,
                CONF_SHADOW_MODELS: [MODEL_RC_2NODE],
            }
        )
        with patch.object(
            config_flow_mod,
            "async_load_history_observations",
            new=AsyncMock(return_value=[]),
        ):
            preview = await handler.async_step_auto_tune_rc_2node()

        assert preview["type"] == "form"
        assert preview["step_id"] == "model_params_tuned"
        placeholders = preview["description_placeholders"]
        assert placeholders["rms_before"] == "0.45"
        assert placeholders["rms_after"] == "0.22"
        assert "0.88685" in placeholders["params_diff"]
        # Options must remain unchanged until user explicitly submits
        assert entry.options[CONF_RC2_P_CHAUFFE] == 0.5

    asyncio.run(_test())


def test_climate_async_setup_entry():
    """Verify that climate.async_setup_entry instantiates entity with merged options."""

    async def _test():
        hass = MagicMock()
        entry = MockConfigEntry(
            entry_id="entry_456",
            title="Chambre Thermostat",
            data={
                CONF_NAME: "Chambre Thermostat",
                CONF_TARGET_SENSOR: "sensor.temp_chambre",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
                CONF_HEAT_LOSS: 25.0,
                CONF_DRY_RUN: True,
            },
            options={
                CONF_HEAT_LOSS: 20.0,
            },
        )

        added_entities = []

        def mock_add_entities(entities):
            added_entities.extend(entities)

        await climate_async_setup_entry(hass, entry, mock_add_entities)

        assert len(added_entities) == 1
        thermostat = added_entities[0]
        assert isinstance(thermostat, PwmFloorHeatingThermostat)
        assert thermostat._heat_loss == 20.0
        assert thermostat.unique_id == "entry_456"
        assert thermostat.name == "Chambre Thermostat"
        assert thermostat.device_info is not None

    asyncio.run(_test())


def test_init_setup_and_unload_entry():
    """Verify entry setup and unloading lifecycle in Home Assistant."""

    async def _test():
        hass = MagicMock()
        hass.data = {}
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock(return_value=True)
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        hass.config_entries.async_reload = AsyncMock()

        entry = MockConfigEntry(
            entry_id="entry_789",
            title="Bureau",
            data={
                CONF_NAME: "Bureau",
                CONF_TARGET_SENSOR: "sensor.temp_bureau",
                CONF_OUTDOOR_SENSOR: "sensor.temp_ext",
            },
        )

        # Setup entry
        setup_result = await init_async_setup_entry(hass, entry)
        assert setup_result is True
        assert DOMAIN in hass.data
        hass.config_entries.async_forward_entry_setups.assert_awaited_once()

        # Reload entry
        await async_reload_entry(hass, entry)
        hass.config_entries.async_reload.assert_awaited_once_with("entry_789")

        # Unload entry
        unload_result = await init_async_unload_entry(hass, entry)
        assert unload_result is True
        hass.config_entries.async_unload_platforms.assert_awaited_once()

    asyncio.run(_test())
