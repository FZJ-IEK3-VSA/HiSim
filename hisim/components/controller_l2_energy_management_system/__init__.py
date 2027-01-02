"""The energy manager: it offers solar surplus to the loads and the battery of a house and publishes the balance with the grid.

The package's modules:

- ``energy_manager.py`` -- the L2 controller, its configuration and the state it keeps between steps.
- ``grid_shares.py`` -- how the key figures split the grid import over the loads, calculated after the run.

``energy_manager`` imports ``grid_shares``, never the other way round.

This ``__init__`` resolves the three names on first access (PEP 562), so importing a part of this folder does not load
:mod:`hisim.component`. ``hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem`` is the
path an energy-system file records.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Dict, List

    from hisim.components.controller_l2_energy_management_system.energy_manager import EMSConfig, EMSState, L2GenericEnergyManagementSystem

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "EMSConfig": "hisim.components.controller_l2_energy_management_system.energy_manager",
    "EMSState": "hisim.components.controller_l2_energy_management_system.energy_manager",
    "L2GenericEnergyManagementSystem": "hisim.components.controller_l2_energy_management_system.energy_manager",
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
    "EMSConfig",
    "EMSState",
    "L2GenericEnergyManagementSystem",
]
