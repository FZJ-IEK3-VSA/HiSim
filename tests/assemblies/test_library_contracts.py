"""Custom-library runner and catch-all for the assembly library test contracts (``assemblies_spec.md`` §9.4).

Every committed assembly in the mock library and ``energy_systems/assemblies/`` has its own
``test_library_contract_<family>_<name>.py`` module so per-file test runners (Pants, pytest-xdist)
parallelize across assemblies. This module:

1. Runs all assemblies of a custom directory passed via ``--assembly-library DIR``.
2. Automatically covers any assembly in the mock or real library that does not yet have a dedicated
   ``test_library_contract_*.py`` file, so newly added assemblies are never skipped silently.
3. Verifies that every dedicated ``test_library_contract_*.py`` file points to a unique, existing
   assembly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Set, Tuple

import pytest

from tests.assemblies.library_contracts import (
    REAL_LIBRARY,
    Case,
    ContractLibrary,
    RunCache,
    Sweep,
    cached_contract_library,
    default_libraries,
    discover_dedicated_contract_modules,
    fixture_runs,
    generate_contract_tests,
    library_context,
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

__all__ = [
    "Case",
    "ContractLibrary",
    "REAL_LIBRARY",
    "RunCache",
    "Sweep",
    "fixture_runs",
    "pytest_generate_tests",
    "test_bounds",
    "test_dedicated_contract_files_are_valid",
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


def _uncovered_libraries(config: pytest.Config) -> List[ContractLibrary]:
    """Libraries for ``--assembly-library`` (all its assemblies) or any default-library assembly without a file."""
    size = config.getoption("--samples")
    seed = config.getoption("--seed")
    chosen = config.getoption("--assembly-library")
    if chosen:
        return [cached_contract_library(str(chosen), None, size, seed)]

    covered: Set[Tuple[Path, str]] = {
        (library_dir.resolve(), assembly_path)
        for _, library_dir, assembly_path in discover_dedicated_contract_modules()
    }
    libraries: List[ContractLibrary] = []
    for library_dir in default_libraries():
        resolver, _ = library_context(str(library_dir))
        uncovered = tuple(
            path
            for path in sorted(resolver.available())
            if (library_dir.resolve(), path) not in covered
        )
        if uncovered:
            libraries.append(cached_contract_library(str(library_dir), uncovered, size, seed))
    return libraries


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrizes contract tests for ``--assembly-library`` or any uncovered default-library assemblies."""
    generate_contract_tests(metafunc, _uncovered_libraries(metafunc.config))


def test_dedicated_contract_files_are_valid(request: pytest.FixtureRequest) -> None:
    """Every ``test_library_contract_*.py`` file targets a unique existing assembly in the default libraries."""
    if request.config.getoption("--assembly-library"):
        pytest.skip("custom --assembly-library run")
    available: Dict[Path, Set[str]] = {}
    for library_dir in default_libraries():
        resolver, _ = library_context(str(library_dir))
        available[library_dir.resolve()] = set(resolver.available())

    seen: Dict[Tuple[Path, str], Path] = {}
    modules = discover_dedicated_contract_modules()
    assert modules, "expected per-assembly test_library_contract_*.py files"
    for file_path, library_dir, assembly_path in modules:
        resolved_lib = library_dir.resolve()
        assert resolved_lib in available, f"{file_path.name} references unknown library {library_dir}"
        assert assembly_path in available[resolved_lib], (
            f"{file_path.name} references missing assembly {assembly_path!r} in {library_dir}"
        )
        key = (resolved_lib, assembly_path)
        assert key not in seen, f"{file_path.name} duplicates {seen[key].name} for {assembly_path!r}"
        seen[key] = file_path
