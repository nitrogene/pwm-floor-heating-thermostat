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

__all__ = [
    "MODEL_REGISTRY",
    "Gamma1DModel",
    "ModelObservation",
    "ModelSnapshot",
    "Rc2NodeModel",
    "ThermalModelBase",
    "TunableParam",
    "expand_u_profile",
    "resolve_outdoor_series",
]
