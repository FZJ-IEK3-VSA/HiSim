"""The generic boiler: one machine for space heating and domestic hot water, its L1 controller and its burner.

The boiler burns natural gas, oil, pellets, wood chips or hydrogen, as a conventional or as a condensing boiler.

The package's modules:

- ``boiler.py`` -- the component, its L1 controller, their configurations and the controller's state.
- ``burner.py`` -- the boiler types (:class:`~.burner.BoilerType`), the efficiency curve and its sourced test points
  (:class:`~.burner.CombustionEfficiencyCurve`, :class:`~.burner.BoilerEfficiencySources`), the burner's modulation
  (:class:`~.burner.BurnerModulation`) and its minimum firing time and pause (:class:`~.burner.BurnerTimes`).

``boiler`` imports ``burner``, never the other way round.

This ``__init__`` re-exports the component classes, their configurations and their public nouns, so
``hisim.components.generic_boiler.GenericBoiler`` and ``hisim.components.generic_boiler.GenericBoilerController`` are the
package paths an energy-system file records; the burner's parts are imported from ``burner``.
"""

from hisim.components.generic_boiler.boiler import (
    GenericBoiler,
    GenericBoilerConfig,
    GenericBoilerController,
    GenericBoilerControllerConfig,
    GenericBoilerControllerState,
)
from hisim.components.generic_boiler.burner import BoilerType

__all__ = [
    "BoilerType",
    "GenericBoiler",
    "GenericBoilerConfig",
    "GenericBoilerController",
    "GenericBoilerControllerConfig",
    "GenericBoilerControllerState",
]
