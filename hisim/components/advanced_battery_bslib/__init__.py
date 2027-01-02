"""The stationary battery of a house, built on the ``bslib`` library.

The package's modules:

- ``battery.py`` -- the component, its configuration and its state.
- ``parameters.py`` -- the figures taken from ``bslib`` and from measurements: the charging and discharging powers and
  efficiencies (:class:`~.parameters.BslibChargingParameters`, :class:`~.parameters.BslibDischargingParameters`) and the
  idle losses (:class:`~.parameters.BslibMeasuredIdleLosses`).
- ``RECORD_Battery.md`` -- the component record.

``battery`` imports ``parameters``, never the other way round. The battery of a car,
:mod:`hisim.components.advanced_ev_battery_bslib`, is a component of its own that uses the same figures; the L1 controller is
:mod:`hisim.components.controller_l1_battery`.

This ``__init__`` resolves the component class, its configuration and its state on first access (PEP 562), so
importing :mod:`~.parameters` does not load :mod:`hisim.component` or ``battery``.
``hisim.components.advanced_battery_bslib.Battery`` is the package path an energy-system file records; the figures are
imported from ``parameters``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Dict, List

    from hisim.components.advanced_battery_bslib.battery import Battery, BatteryConfig, BatteryState

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "Battery": "hisim.components.advanced_battery_bslib.battery",
    "BatteryConfig": "hisim.components.advanced_battery_bslib.battery",
    "BatteryState": "hisim.components.advanced_battery_bslib.battery",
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


__all__ = ["Battery", "BatteryConfig", "BatteryState"]
