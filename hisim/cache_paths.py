"""The default location of HiSim's generated cache, and the refusal outside a checkout.

A checkout keeps its generated cache under the repository root, in ``.hisim-cache``, which is
git-ignored. That directory is shared state between calculations (AGENTS.md) and never lives
under ``hisim/inputs``, where the shipped reference data belongs. An installed HiSim has no
checkout root, so it must be configured explicitly with ``HISIM_CACHE_DIRECTORIES`` or
``SimulationParameters.cache_directories``; it never creates a cache inside its package directory.

This module belongs to the leaves group and imports only the standard library, so both
``hisim.utils`` (a leaf) and the parameters and caching layers may import it.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Tuple

#: Name of the generated cache directory at a checkout's repository root.
CACHE_DIRECTORY_NAME: str = ".hisim-cache"

#: The one environment variable naming cache directories, also read by ``CacheSettings``.
CACHE_DIRECTORIES_ENVIRONMENT_VARIABLE: str = "HISIM_CACHE_DIRECTORIES"

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


class DefaultCacheDirectoryError(RuntimeError):
    """Raised when an installed HiSim without a checkout has no configured cache directory."""


def parse_cache_directories(value: Optional[str]) -> Tuple[str, ...]:
    """Split a ``HISIM_CACHE_DIRECTORIES`` value into absolute directories, in their order.

    ``None`` gives ``()``. Empty entries from doubled or trailing separators are skipped. A
    value that names no directory or holds a relative entry raises ``ValueError`` naming the
    variable, so the one parser is shared by the cache settings and the path mapping.

    Args:
        value: The stripped value of ``HISIM_CACHE_DIRECTORIES``, or ``None`` when unset.

    Returns:
        Tuple[str, ...]: the directories in read order.

    Raises:
        ValueError: when the value names no directory or has a relative entry.
    """
    if value is None:
        return ()
    directories = tuple(entry for entry in value.split(os.pathsep) if entry)
    if not directories:
        raise ValueError(
            f"{CACHE_DIRECTORIES_ENVIRONMENT_VARIABLE} is {value!r}, which names no directory; unset it to use the "
            "default cache directory, or list at least one absolute path"
        )
    relative = [entry for entry in directories if not os.path.isabs(entry)]
    if relative:
        raise ValueError(
            f"{CACHE_DIRECTORIES_ENVIRONMENT_VARIABLE} holds relative path(s) {relative!r}; every cache directory has "
            "to be absolute, so two workers agree on where the cache is whatever their working directory is"
        )
    return directories


def checkout_root(hisim_package_directory: Optional[Path] = None) -> Optional[Path]:
    """Return the repository root when the running ``hisim`` package belongs to a checkout.

    A checkout root is the parent of the package directory and contains both ``setup.py`` and a
    ``hisim`` directory. An installed package under ``site-packages`` has neither, so the answer is
    ``None`` rather than a guess that would place a cache inside the installation.

    Args:
        hisim_package_directory: directory holding the running ``hisim`` package; the directory of
            this module when omitted.

    Returns:
        Optional[Path]: the repository root, or ``None`` when there is no checkout.
    """
    package_directory = (
        Path(__file__).resolve().parent if hisim_package_directory is None else Path(hisim_package_directory).resolve()
    )
    parent = package_directory.parent
    if (parent / "setup.py").is_file() and (parent / "hisim").is_dir():
        return parent
    return None


def checkout_cache_directory(hisim_package_directory: Optional[Path] = None) -> Optional[str]:
    """Return the checkout-root ``.hisim-cache`` path, or ``None`` outside a checkout.

    This never raises and never creates the directory; it is safe to call while importing a module
    that must also work from an installed package with a configured cache.

    Args:
        hisim_package_directory: directory holding the running ``hisim`` package; the directory of
            this module when omitted.

    Returns:
        Optional[str]: the cache directory path, or ``None`` when there is no checkout.
    """
    root = checkout_root(hisim_package_directory)
    if root is None:
        return None
    return str(root / CACHE_DIRECTORY_NAME)


def default_cache_directory(hisim_package_directory: Optional[Path] = None) -> str:
    """Return the default cache directory of a checkout, refusing when HiSim is not in one.

    Args:
        hisim_package_directory: directory holding the running ``hisim`` package; the directory of
            this module when omitted.

    Returns:
        str: ``<repository root>/.hisim-cache`` for a checkout.

    Raises:
        DefaultCacheDirectoryError: when the package is not inside a checkout, naming the
            environment variable and parameters field that configure the cache instead.
    """
    directory = checkout_cache_directory(hisim_package_directory)
    if directory is not None:
        return directory
    raise DefaultCacheDirectoryError(
        "HiSim is not running from a checkout, so it has no default cache directory and refuses to "
        f"create one inside its installed package. Configure it with {CACHE_DIRECTORIES_ENVIRONMENT_VARIABLE} "
        f"or SimulationParameters.cache_directories."
    )
