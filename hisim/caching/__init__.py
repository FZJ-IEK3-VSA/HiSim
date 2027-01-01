"""Public API of the HiSim cache client (``roadmap/cache_service_spec.md`` §4).

Phase 1 of §10 is implemented: the local tier (``local``), the settings (``settings``), the key scheme
(``keys``) and a client with one tier behind it (``client``). The remote tier and
the dataset retrieval come with later phases and will be re-exported from here; the shared-directory tier
was dropped on 2026-11-25, since an ordered ``HISIM_CACHE_DIRECTORIES`` list covers it.

This package sits at the same layer as ``hisim/config/`` and is imported by components and by
``hisim/utils.py``. It therefore imports only the standard library and ``hisim.log`` -- never a component,
the simulator, the simulation parameters or the singleton repository. A test checks this in a fresh
interpreter. Names resolve lazily (PEP 562), so importing a pure submodule such as ``hisim.caching.keys``
does not load the client, locations or write guard through this initialiser.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List

if TYPE_CHECKING:
    from hisim.caching.client import CacheClient, CacheEntry
    from hisim.caching.keys import (
        CacheKey,
        CacheKeyError,
        CanonicalJson,
        Fingerprints,
        ImportClosure,
        KeyMaterial,
        ProducerLayering,
        ProducerLayeringError,
    )
    from hisim.caching.local import CacheEntryMetadata, atomic_cache_write
    from hisim.caching.locations import CacheLocations, CacheLocationsError
    from hisim.caching.settings import CacheNetworkMode, CacheSettings, CacheSettingsError

__all__ = [
    "CacheClient",
    "CacheEntry",
    "CacheEntryMetadata",
    "CacheKey",
    "CacheKeyError",
    "CacheLocations",
    "CacheLocationsError",
    "CacheNetworkMode",
    "CacheSettings",
    "CacheSettingsError",
    "CanonicalJson",
    "Fingerprints",
    "ImportClosure",
    "KeyMaterial",
    "ProducerLayering",
    "ProducerLayeringError",
    "atomic_cache_write",
]

#: Public names re-exported from one of the package's submodules, and where each lives.
_MODULE_PER_NAME: Dict[str, str] = {
    "CacheClient": "hisim.caching.client",
    "CacheEntry": "hisim.caching.client",
    "CacheEntryMetadata": "hisim.caching.local",
    "CacheKey": "hisim.caching.keys",
    "CacheKeyError": "hisim.caching.keys",
    "CacheLocations": "hisim.caching.locations",
    "CacheLocationsError": "hisim.caching.locations",
    "CacheNetworkMode": "hisim.caching.settings",
    "CacheSettings": "hisim.caching.settings",
    "CacheSettingsError": "hisim.caching.settings",
    "CanonicalJson": "hisim.caching.keys",
    "Fingerprints": "hisim.caching.keys",
    "ImportClosure": "hisim.caching.keys",
    "KeyMaterial": "hisim.caching.keys",
    "ProducerLayering": "hisim.caching.keys",
    "ProducerLayeringError": "hisim.caching.keys",
    "atomic_cache_write": "hisim.caching.local",
}


def __getattr__(name: str) -> Any:
    """Resolve a lazily re-exported public name on first access (PEP 562).

    Args:
        name: the attribute asked of this package.

    Returns:
        Any: the class or function of that name.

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
