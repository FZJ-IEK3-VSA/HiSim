"""Assembly test contracts for ``supply/district_heating_connection``."""

from __future__ import annotations

from tests.assemblies.library_contracts import (
    REAL_LIBRARY,
    fixture_runs,
    make_generate_tests,
    test_bounds,
    test_energy_balance,
    test_expect,
    test_finite,
    test_heat_delivered,
    test_library_check,
    test_member_contract,
    test_monotone,
    test_room_heated,
    test_run,
)

ASSEMBLY_LIBRARY = REAL_LIBRARY
ASSEMBLY_PATH = "supply/district_heating_connection"

pytest_generate_tests = make_generate_tests(ASSEMBLY_LIBRARY, ASSEMBLY_PATH)

__all__ = [
    "ASSEMBLY_LIBRARY",
    "ASSEMBLY_PATH",
    "fixture_runs",
    "pytest_generate_tests",
    "test_bounds",
    "test_energy_balance",
    "test_expect",
    "test_finite",
    "test_heat_delivered",
    "test_library_check",
    "test_member_contract",
    "test_monotone",
    "test_room_heated",
    "test_run",
]
