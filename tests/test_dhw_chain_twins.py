"""Coverage checks for the hot-water tank (DHW chain) twin tests.

The per-step simulation runs are split by generator family across ``tests/test_dhw_chain_twins_*.py`` so Pants runs
them in parallel and caches each family strictly against its own YAML and component targets. This module checks that
every energy-system file with a hot-water tank is listed and assigned to a split module.
"""

import pytest

from tests.dhw_chain_twins_helper import (
    DhwTwins,
    check_circuits,
    check_file,
    check_tank_closure,
    every_file_with_a_tank_is_listed,
    partial_part_load_steps,
    record_histogram,
)

__all__ = [
    "DhwTwins",
    "check_circuits",
    "check_file",
    "check_tank_closure",
    "every_file_with_a_tank_is_listed",
    "partial_part_load_steps",
    "record_histogram",
]


@pytest.mark.base
def test_every_energy_system_file_with_a_tank_is_checked() -> None:
    """A new file with a hot-water tank cannot escape the per-step checks."""
    every_file_with_a_tank_is_listed()


@pytest.mark.base
def test_every_dhw_twin_belongs_to_exactly_one_split_module() -> None:
    """The split modules partition every recorded and derived DHW file without omission or overlap."""
    expected = set(DhwTwins.TWINS) | set(DhwTwins.derived_files())
    assigned = [name for names in DhwTwins.SPLIT_FILES.values() for name in names]
    assert len(assigned) == len(set(assigned)), "duplicate DHW file in DhwTwins.SPLIT_FILES"
    assert set(assigned) == expected, (sorted(expected - set(assigned)), sorted(set(assigned) - expected))
