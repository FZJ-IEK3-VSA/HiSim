"""The solar thermal system: flat-plate collectors that heat the domestic hot water, their pump and its L1 controller.

The package's modules:

- ``solar_thermal_system.py`` -- the component, its L1 controller, their configurations, the collector's state and the
  pump's state (:class:`~.solar_thermal_system.SolarPumpState`).
- ``solar_collector_node.py`` -- the collector's efficiency curve (:class:`~.solar_collector_node.FlatPlateCollectorCurve`)
  and its water as a thermal node (:class:`~.solar_collector_node.SolarCollectorThermalNode`).

``solar_thermal_system`` imports ``solar_collector_node``, never the other way round.

This ``__init__`` resolves the component classes, their configurations and their public nouns on first access (PEP 562),
so importing :mod:`~.solar_collector_node` does not load :mod:`hisim.component` or ``solar_thermal_system``.
``hisim.components.solar_thermal_system.SolarThermalSystem`` and
``hisim.components.solar_thermal_system.SolarThermalSystemController`` are the package paths an energy-system file records;
the other parts are imported from their own module.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Dict, List

    from hisim.components.solar_thermal_system.solar_thermal_system import (
        SolarPumpState,
        SolarThermalSystem,
        SolarThermalSystemConfig,
        SolarThermalSystemController,
        SolarThermalSystemControllerConfig,
        SolarThermalSystemState,
    )

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "SolarPumpState": "hisim.components.solar_thermal_system.solar_thermal_system",
    "SolarThermalSystem": "hisim.components.solar_thermal_system.solar_thermal_system",
    "SolarThermalSystemConfig": "hisim.components.solar_thermal_system.solar_thermal_system",
    "SolarThermalSystemController": "hisim.components.solar_thermal_system.solar_thermal_system",
    "SolarThermalSystemControllerConfig": "hisim.components.solar_thermal_system.solar_thermal_system",
    "SolarThermalSystemState": "hisim.components.solar_thermal_system.solar_thermal_system",
}


def __getattr__(name: str) -> Any:
    """Resolve a lazily re-exported public name on first access (PEP 562).

    Args:
        name: the attribute asked of this package.

    Returns:
        Any: the class of that name.

    Raises:
        AttributeError: if this package has no such name.
    """
    module_name = _MODULE_PER_NAME.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    """List the lazy names beside the ones already bound.

    Returns:
        List[str]: the package's attribute names.
    """
    return sorted(set(globals()) | set(_MODULE_PER_NAME))


__all__ = [
    "SolarPumpState",
    "SolarThermalSystem",
    "SolarThermalSystemConfig",
    "SolarThermalSystemController",
    "SolarThermalSystemControllerConfig",
    "SolarThermalSystemState",
]
