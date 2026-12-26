#!/usr/bin/env python3
"""Compares two cached LoadProfileGenerator profiles of one household, for example a local one and one of the pylpg service.

Usage::

    python scripts/compare_lpg_profiles.py LOCAL/lpg_household_result_<key>.cache SERVICE/lpg_household_result_<key>.cache

It prints every place where the two differ and exits with 1, or says that they are equal and exits with 0. Two runs of one
request must be equal bit for bit: an entry holds none of the guids the LoadProfileGenerator draws anew in every run.
A run logs the cache file of every household it writes; both files have the same name, so the two runs need a cache
directory each.
"""
from __future__ import annotations

import argparse
import dataclasses
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

# Make the repo root importable whether invoked as ``python scripts/compare_lpg_profiles.py`` or imported as
# ``scripts.compare_lpg_profiles``.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hisim.lpg.store import LpgProfileStore  # pylint: disable=wrong-import-position


class ProfileComparison:
    """Finds the differences between two minute profiles that two runs of one request may not have."""

    @classmethod
    def differences(cls, first: Any, second: Any, path: str = "") -> List[str]:
        """Return the paths at which two values differ, each once, list positions written as ``[]``.

        Example: two profiles whose warm water differs in two minutes give ``["warm_water_per_minute_in_liter[]"]``; two whose
        second car drives another distance give ``["cars[].driven_distance_per_minute_in_meter[]"]``. An int and an equal float
        differ.

        Args:
            first: a value of the first profile, the whole result at the start.
            second: the value at the same place of the second.
            path: where the two are.

        Returns:
            List[str]: the paths, in the order met.
        """
        if type(first) is not type(second):
            return [f"{path} (type)"]
        if dataclasses.is_dataclass(first):
            found = []
            for name, value in vars(first).items():
                found += cls.differences(value, getattr(second, name), f"{path}.{name}" if path else name)
        elif isinstance(first, list):
            found = [] if len(first) == len(second) else [f"{path} (length {len(first)} and {len(second)})"]
            for one, other in zip(first, second, strict=False):
                # Equal numbers of one type are passed over at once, for a series has half a million of them. An equal list
                # or record is still looked into: 1 and 1.0 are equal to Python, also inside it.
                if one != other or type(one) is not type(other) or isinstance(one, list) or dataclasses.is_dataclass(one):
                    found += cls.differences(one, other, f"{path}[]")
        else:
            found = [] if first == second else [path]
        return list(dict.fromkeys(found))


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Compare the two files named on the command line and return the exit code."""
    parser = argparse.ArgumentParser(description="Compare two cached LoadProfileGenerator profiles of one household.")
    parser.add_argument("first", help="a cache entry lpg_household_result_<key>.cache")
    parser.add_argument("second", help="the cache entry to compare it with")
    arguments = parser.parse_args(argv)
    first, second = (LpgProfileStore.read_entry(path) for path in (arguments.first, arguments.second))
    differences = ProfileComparison.differences(first, second)
    print("\n".join(f"differs: {path}" for path in differences) if differences else "The two profiles are equal.")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
