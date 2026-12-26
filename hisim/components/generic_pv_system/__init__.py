"""PV system module.

Simulates the electricity generation of a photovoltaic installation: the AC power of the array for
every timestep, computed from the weather series, the array's geometry, its pvlib module parameters
and either the generic PVWatts V5 inverter (sized from the array's peak power, :class:`GenericInverter`)
or a named microinverter row from a pvlib database, scaled by the installed peak power.

Note on the package layout:
    This package was split mechanically (zero behaviour change) from a single ``generic_pv_system.py``
    and the producer module beside it, following the ``hisim.components.weather`` and
    ``hisim.components.building`` precedent -- one component and its helpers, one directory:

    - ``calculation.py`` -- the static producer: the database readers, the two performance models and
      the plane-of-array irradiance, plus :class:`PVLibModuleAndInverterEnum`, which names the database
      and is therefore key material. It is a pure calculation with a deliberately tiny import closure,
      because that closure is hashed into the cache key (``roadmap/cache_service_spec.md`` §3); the
      layering rule that keeps it tiny is the reason the enum lives there and not in ``config.py``,
      whose ``hisim.config`` import reaches the component machinery a producer may not.
    - ``config.py`` -- :class:`PVSystemConfig`, its factories and the ``pv_peak_power_in_watt`` sizing
      fact.
    - ``preparation.py`` -- the array's step of the preparation phase: it looks the series up in the cache
      or has it computed, and holds the finished :class:`PvPowerRatioSeries`.
    - ``pv_system.py`` -- the :class:`PVSystem` component: inputs and outputs, the prepared series and
      the cost and KPI declarations.

    This ``__init__`` re-exports every public name, so ``hisim.components.generic_pv_system.PVSystem``
    and the other names keep resolving exactly as before, both for Python imports and for the
    fully-qualified class-name strings in the recorded energy-system files.

Note on ``PVSystem.__module__``:
    It is pinned to this package beside the class in ``pv_system.py``. ``get_full_classname`` derives a
    component's class path from ``__module__``, and the energy-system files and the generated JSON schema
    spell the PV system ``hisim.components.generic_pv_system.PVSystem``. Without the pin the split
    would rewrite all of them to ``hisim.components.generic_pv_system.pv_system.PVSystem`` -- a change
    of the public wire format for no gain, in a commit whose whole point is that nothing changes. The
    one cost is that ``inspect.getsourcelines(PVSystem)`` no longer finds the class body (the overview
    generator already handles that case and reports a zero line count); imports, pickling and
    ``describe`` are unaffected.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List

if TYPE_CHECKING:
    from hisim.components.generic_pv_system.calculation import (
        ARTIFACT_KIND,
        GenericInverter,
        PVLibModuleAndInverterEnum,
        PvSeriesColumn,
        PvSeriesInputs,
        PvWeatherSeries,
        content_hash,
        deserialize_pv_series,
        produce_pv_series,
        serialize_pv_series,
    )
    from hisim.components.generic_pv_system.config import PVSystemConfig
    from hisim.components.generic_pv_system.pv_system import PVSystem, read_pv_series, write_pv_series

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "ARTIFACT_KIND": "hisim.components.generic_pv_system.calculation",
    "GenericInverter": "hisim.components.generic_pv_system.calculation",
    "PVLibModuleAndInverterEnum": "hisim.components.generic_pv_system.calculation",
    "PVSystem": "hisim.components.generic_pv_system.pv_system",
    "PVSystemConfig": "hisim.components.generic_pv_system.config",
    "PvSeriesColumn": "hisim.components.generic_pv_system.calculation",
    "PvSeriesInputs": "hisim.components.generic_pv_system.calculation",
    "PvWeatherSeries": "hisim.components.generic_pv_system.calculation",
    "content_hash": "hisim.components.generic_pv_system.calculation",
    "deserialize_pv_series": "hisim.components.generic_pv_system.calculation",
    "produce_pv_series": "hisim.components.generic_pv_system.calculation",
    "read_pv_series": "hisim.components.generic_pv_system.pv_system",
    "serialize_pv_series": "hisim.components.generic_pv_system.calculation",
    "write_pv_series": "hisim.components.generic_pv_system.pv_system",
}


def __getattr__(name: str) -> Any:
    """Resolve a lazily re-exported public name on first access (PEP 562).

    Args:
        name: the attribute asked of this package.

    Returns:
        Any: the class, enum or function of that name.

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


__authors__ = "Vitor Hugo Bellotto Zago, Kristina Dabrock"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt", "Kristina Dabrock"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Kristina Dabrock"

__all__ = [
    "ARTIFACT_KIND",
    "GenericInverter",
    "PVLibModuleAndInverterEnum",
    "PVSystem",
    "PVSystemConfig",
    "PvSeriesColumn",
    "PvSeriesInputs",
    "PvWeatherSeries",
    "content_hash",
    "deserialize_pv_series",
    "produce_pv_series",
    "read_pv_series",
    "serialize_pv_series",
    "write_pv_series",
]
