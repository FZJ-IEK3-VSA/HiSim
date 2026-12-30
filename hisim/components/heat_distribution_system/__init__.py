"""The heat distribution system: the emitters and pipes that heat or cool a building with water, and its L1 controller.

The package's modules:

- ``heat_distribution_system.py`` -- the component, its L1 controller, their configurations and states, and the law of the
  emitters' heat (:class:`~.heat_distribution_system.EmitterLaw`).
- ``pipe_water_node.py`` -- the water in the pipes as a thermal node (:class:`~.pipe_water_node.PipeWaterNode`).

``heat_distribution_system`` imports ``pipe_water_node``, never the other way round.

This ``__init__`` resolves the component classes, their configurations and their public nouns on first access (PEP 562),
so importing :mod:`~.pipe_water_node` does not load :mod:`hisim.component` or ``heat_distribution_system``.
``hisim.components.heat_distribution_system.HeatDistribution`` and
``hisim.components.heat_distribution_system.HeatDistributionController`` are the package paths an energy-system file
records; the other parts are imported from their own module.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Dict, List

    from hisim.components.heat_distribution_system.heat_distribution_system import (
        HeatDistribution,
        HeatDistributionConfig,
        HeatDistributionController,
        HeatDistributionControllerConfig,
        HeatDistributionControllerInformation,
    )

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "HeatDistribution": "hisim.components.heat_distribution_system.heat_distribution_system",
    "HeatDistributionConfig": "hisim.components.heat_distribution_system.heat_distribution_system",
    "HeatDistributionController": "hisim.components.heat_distribution_system.heat_distribution_system",
    "HeatDistributionControllerConfig": "hisim.components.heat_distribution_system.heat_distribution_system",
    "HeatDistributionControllerInformation": "hisim.components.heat_distribution_system.heat_distribution_system",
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
    "HeatDistribution",
    "HeatDistributionConfig",
    "HeatDistributionController",
    "HeatDistributionControllerConfig",
    "HeatDistributionControllerInformation",
]
