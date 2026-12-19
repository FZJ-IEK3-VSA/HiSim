"""Temporary compatibility shim for the forbidden occupancy connector.

The LPG-to-car handover types live in :mod:`hisim.components.shared.lpg_car_information`. The
``loadprofilegenerator_utsp_connector`` is a forbidden path for this bead, so it still imports them here;
every other caller imports from :mod:`hisim.components.shared`. Remove this module once the connector may be
edited and its imports migrated.
"""

import warnings as _warnings
from typing import Any as _Any

_NAMES = frozenset(
    {
        "CarDataProvider",
        "CarProfileHandover",
        "CarProfileKey",
        "CarProfileNotPublishedError",
        "GenericCarInformation",
    }
)


def __getattr__(name: str) -> _Any:
    """Return a moved handover type and warn that the old path is deprecated.

    Args:
        name: the attribute asked of this module.

    Returns:
        Any: the requested handover type.

    Raises:
        AttributeError: if this module has no such name.
    """
    if name not in _NAMES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    _warnings.warn(
        f"hisim.components.lpg_car_information.{name} is only a compatibility shim for "
        "loadprofilegenerator_utsp_connector.py; import it from hisim.components.shared instead. "
        "Remove the shim once the connector may be edited.",
        DeprecationWarning,
        stacklevel=2,
    )
    from hisim.components import shared

    return getattr(shared, name)


def __dir__() -> list:
    """List the shimmed names beside the module's own attributes.

    Returns:
        list: the module's attribute names.
    """
    return sorted(set(globals()) | _NAMES)
