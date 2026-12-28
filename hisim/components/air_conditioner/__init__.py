"""The air conditioner: a split unit that cools and, with heating points, heats the room, and its room-air controller.

The package's modules:

- ``air_conditioner.py`` -- the component, its L1 controller, their configurations and the controller's modes and state.
- ``rating.py`` -- what a data sheet states about a unit (:class:`~.rating.AirConditionerRatingPoint`), the typical split
  units (:class:`~.rating.TypicalSplitUnits`) and the curve through the stated points (:class:`~.rating.RatingCurve`).
- ``refrigerant_cycle.py`` -- the Carnot law the unit's efficiency follows (:class:`~.refrigerant_cycle.RefrigerantCycle`).

``air_conditioner`` imports the other two, never the other way round.

This ``__init__`` re-exports the component classes, their configurations and their public nouns, so
``hisim.components.air_conditioner.AirConditioner`` and ``hisim.components.air_conditioner.AirConditionerController`` are
the package paths an energy-system file records; the other parts are imported from their own module.
"""

from hisim.components.air_conditioner.air_conditioner import (
    AirConditioner,
    AirConditionerConfig,
    AirConditionerController,
    AirConditionerControllerConfig,
    AirConditionerControllerMode,
    AirConditionerControllerState,
)
from hisim.components.air_conditioner.rating import AirConditionerRatingPoint

__all__ = [
    "AirConditioner",
    "AirConditionerConfig",
    "AirConditionerController",
    "AirConditionerControllerConfig",
    "AirConditionerControllerMode",
    "AirConditionerControllerState",
    "AirConditionerRatingPoint",
]
