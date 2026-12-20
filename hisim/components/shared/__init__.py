"""Types and pure helpers that two or more components share.

This package sits in the module graph's ``shared_code`` group: it may import the leaves and the configuration layer,
but no component or subcomponent module. Public names resolve lazily through PEP 562 so that importing a pure module
such as :mod:`hisim.components.shared.lpg_local_time` does not load the LPG-to-car handover, which imports the
simulation repository.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from hisim.components.shared.lpg_car_information import (
        CarDataProvider,
        CarProfileHandover,
        CarProfileKey,
        CarProfileNotPublishedError,
        GenericCarInformation,
    )
    from hisim.components.shared.lpg_local_time import LpgLocalTime

__all__ = [
    "CarDataProvider",
    "CarProfileHandover",
    "CarProfileKey",
    "CarProfileNotPublishedError",
    "GenericCarInformation",
    "HouseholdWarmWaterDemandConfig",
    "LpgLocalTime",
    "SetTemperatureConfig",
]

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "CarDataProvider": "hisim.components.shared.lpg_car_information",
    "CarProfileHandover": "hisim.components.shared.lpg_car_information",
    "CarProfileKey": "hisim.components.shared.lpg_car_information",
    "CarProfileNotPublishedError": "hisim.components.shared.lpg_car_information",
    "GenericCarInformation": "hisim.components.shared.lpg_car_information",
    "LpgLocalTime": "hisim.components.shared.lpg_local_time",
}


@dataclass
class SetTemperatureConfig:
    """Configuration of set temperatures.

    All temperatures and the hysteresis offset are expressed in degrees Celsius
    (for an offset, degrees Celsius and kelvin are interchangeable).
    """

    set_temperature_space_heating_in_celsius: float
    set_temperature_dhw_in_celsius: Optional[float]
    hysteresis_water_temperature_offset_in_celsius: Optional[float]


class HouseholdWarmWaterDemandConfig:
    """Household warm water demand config."""

    freshwater_temperature = 10  # [°C]
    ww_temperature_demand = 45  # [°C]
    # german --> Grädigkeit
    # difference between T1_in and T2_out
    temperature_difference_hot = 5  # [°C]
    temperature_difference_cold = 6  # [°C]

    heat_exchanger_losses = 0

    kwh_per_year = 2000
    demand_factor = kwh_per_year / 1000


def __getattr__(name: str) -> Any:
    """Resolve a lazily re-exported public name on first access (PEP 562).

    Args:
        name: the attribute asked of this package.

    Returns:
        Any: the class or helper of that name.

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
