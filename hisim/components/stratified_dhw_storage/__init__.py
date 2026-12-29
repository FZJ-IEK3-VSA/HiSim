"""Stratified domestic-hot-water cylinder package.

Holds the pure sub-stepped N-layer solver (:mod:`~.layers`) and the :class:`StratifiedDHWStorage` component built on
it (:mod:`~.storage`, ``roadmap/stratified_water_storage_spec.md``).
"""

from hisim.components.stratified_dhw_storage.layers import (
    CoilPorts,
    ConductionStabilityError,
    InvalidNumberOfLayersError,
    InvertedCoilPortsError,
    InvertedSensorPocketsError,
    LayerStep,
    LayerWeights,
    PortHeightOutOfRangeError,
    StratifiedLayers,
    StratifiedTankConfigError,
)
from hisim.components.stratified_dhw_storage.storage import StratifiedDHWStorage, StratifiedDHWStorageConfig, StratifiedTankState

__all__ = [
    "CoilPorts",
    "ConductionStabilityError",
    "InvalidNumberOfLayersError",
    "InvertedCoilPortsError",
    "InvertedSensorPocketsError",
    "LayerStep",
    "LayerWeights",
    "PortHeightOutOfRangeError",
    "StratifiedDHWStorage",
    "StratifiedDHWStorageConfig",
    "StratifiedLayers",
    "StratifiedTankConfigError",
    "StratifiedTankState",
]
