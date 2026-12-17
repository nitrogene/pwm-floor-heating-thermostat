"""Pluggable thermal models package for PWM Floor Heating Thermostat."""

from .base import (
    ModelObservation,
    ModelSnapshot,
    ThermalModelBase,
    TunableParam,
    expand_u_profile,
    resolve_outdoor_series,
)
from .gamma_1d import Gamma1DModel
from .rc_2node import Rc2NodeModel

MODEL_REGISTRY: dict[str, type[ThermalModelBase]] = {
    Gamma1DModel.model_id: Gamma1DModel,
    Rc2NodeModel.model_id: Rc2NodeModel,
}


def get_model_class(model_id: str) -> type[ThermalModelBase]:
    """Return the registered ThermalModelBase subclass for model_id (fallback: Gamma1DModel)."""
    return MODEL_REGISTRY.get(model_id, Gamma1DModel)


def create_thermal_model(model_id: str, config: dict[str, object]) -> ThermalModelBase:
    """Instantiate a pluggable thermal model polymorphically from entry configuration."""
    return get_model_class(model_id).from_config(config)  # type: ignore[arg-type]


__all__ = [
    "MODEL_REGISTRY",
    "Gamma1DModel",
    "ModelObservation",
    "ModelSnapshot",
    "Rc2NodeModel",
    "ThermalModelBase",
    "TunableParam",
    "create_thermal_model",
    "expand_u_profile",
    "get_model_class",
    "resolve_outdoor_series",
]
