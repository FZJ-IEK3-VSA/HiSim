"""The car, electric or diesel, and where it is and how far it drives.

The package's modules:

- ``car.py`` -- the car (:class:`~.car.Car`) and its configuration.
- ``driving.py`` -- the data source of one car's location and distance (:class:`~.driving.CarDriving`), its configuration
  and its step of the preparation phase.
- ``profile.py`` -- the producer of that series: a pure calculation, whose source and imports are hashed into the key of
  the cached series.

``driving`` imports ``profile``, never the other way round; ``car`` imports neither. The charging controller
(:mod:`hisim.components.controller_l1_generic_ev_charge`) and the car's battery
(:mod:`hisim.components.advanced_ev_battery_bslib`) are components of their own.

The names below resolve on first access (PEP 562), as in :mod:`hisim.components.weather`: ``profile`` may not load the
component base class (:class:`hisim.caching.keys.ProducerLayering`), and importing it runs this ``__init__`` first.
``hisim.components.generic_car.Car`` and ``hisim.components.generic_car.CarDriving`` are the package paths an energy-system
file records; the other parts are imported from their own module.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Dict, List

    from hisim.components.generic_car.car import Car, CarConfig
    from hisim.components.generic_car.driving import CarDriving, CarDrivingConfig

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "Car": "hisim.components.generic_car.car",
    "CarConfig": "hisim.components.generic_car.car",
    "CarDriving": "hisim.components.generic_car.driving",
    "CarDrivingConfig": "hisim.components.generic_car.driving",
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


__all__ = ["Car", "CarConfig", "CarDriving", "CarDrivingConfig"]
