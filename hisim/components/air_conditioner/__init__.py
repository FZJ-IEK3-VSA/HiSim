"""The air conditioner: a split unit that cools and, with heating points, heats the room, and its room-air controller.

The package's modules:

- ``air_conditioner.py`` -- the component, its L1 controller, their configurations and the controller's modes and state.
- ``rating.py`` -- what a data sheet states about a unit (:class:`~.rating.AirConditionerRatingPoint`), the typical split
  units (:class:`~.rating.TypicalSplitUnits`) and the curve through the stated points (:class:`~.rating.RatingCurve`).
- ``refrigerant_cycle.py`` -- the Carnot law the unit's efficiency follows (:class:`~.refrigerant_cycle.RefrigerantCycle`).

``air_conditioner`` imports the other two, never the other way round.

This ``__init__`` resolves the component classes, their configurations and their public nouns on first access (PEP 562),
so importing :mod:`~.rating` or :mod:`~.refrigerant_cycle` does not load :mod:`hisim.component` or ``air_conditioner``.
``hisim.components.air_conditioner.AirConditioner`` and ``hisim.components.air_conditioner.AirConditionerController`` are
the package paths an energy-system file records; the other parts are imported from their own module.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Dict, List

    from hisim.components.air_conditioner.air_conditioner import (
        AirConditioner,
        AirConditionerConfig,
        AirConditionerController,
        AirConditionerControllerConfig,
        AirConditionerControllerMode,
        AirConditionerControllerState,
    )
    from hisim.components.air_conditioner.rating import AirConditionerRatingPoint, TypicalSplitUnits

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "AirConditioner": "hisim.components.air_conditioner.air_conditioner",
    "AirConditionerConfig": "hisim.components.air_conditioner.air_conditioner",
    "AirConditionerController": "hisim.components.air_conditioner.air_conditioner",
    "AirConditionerControllerConfig": "hisim.components.air_conditioner.air_conditioner",
    "AirConditionerControllerMode": "hisim.components.air_conditioner.air_conditioner",
    "AirConditionerControllerState": "hisim.components.air_conditioner.air_conditioner",
    "AirConditionerRatingPoint": "hisim.components.air_conditioner.rating",
    "TypicalSplitUnits": "hisim.components.air_conditioner.rating",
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
    "AirConditioner",
    "AirConditionerConfig",
    "AirConditionerController",
    "AirConditionerControllerConfig",
    "AirConditionerControllerMode",
    "AirConditionerControllerState",
    "AirConditionerRatingPoint",
    "TypicalSplitUnits",
]
