"""The solar thermal system: flat-plate collectors that heat the domestic hot water, their pump and its L1 controller.

The package's modules:

- ``solar_thermal_system.py`` -- the component, its L1 controller, their configurations, the collector's state and the
  pump's state (:class:`~.solar_thermal_system.SolarPumpState`).
- ``solar_collector_node.py`` -- the collector's efficiency curve (:class:`~.solar_collector_node.FlatPlateCollectorCurve`)
  and its water as a thermal node (:class:`~.solar_collector_node.SolarCollectorThermalNode`).

``solar_thermal_system`` imports ``solar_collector_node``, never the other way round.

This ``__init__`` re-exports the component classes, their configurations and their public nouns, so
``hisim.components.solar_thermal_system.SolarThermalSystem`` and
``hisim.components.solar_thermal_system.SolarThermalSystemController`` are the package paths an energy-system file records;
the other parts are imported from their own module.
"""

from hisim.components.solar_thermal_system.solar_thermal_system import (
    SolarPumpState,
    SolarThermalSystem,
    SolarThermalSystemConfig,
    SolarThermalSystemController,
    SolarThermalSystemControllerConfig,
    SolarThermalSystemState,
)

__all__ = [
    "SolarPumpState",
    "SolarThermalSystem",
    "SolarThermalSystemConfig",
    "SolarThermalSystemController",
    "SolarThermalSystemControllerConfig",
    "SolarThermalSystemState",
]
