"""Stratified domestic-hot-water cylinder package.

The package holds the pure sub-stepped N-layer solver (:mod:`~.layers`) and, in the following pull request, the
``StratifiedDHWStorage`` component built on it (``roadmap/stratified_water_storage_spec.md``).
"""

from hisim.components.stratified_dhw_storage.layers import (
    CoilPorts,
    ConductionStabilityError,
    InvalidNumberOfLayersError,
    InvertedCoilPortsError,
    LayerStep,
    PortHeightOutOfRangeError,
    StratifiedLayers,
    StratifiedTankConfigError,
)

__all__ = [
    "CoilPorts",
    "ConductionStabilityError",
    "InvalidNumberOfLayersError",
    "InvertedCoilPortsError",
    "LayerStep",
    "PortHeightOutOfRangeError",
    "StratifiedLayers",
    "StratifiedTankConfigError",
]
