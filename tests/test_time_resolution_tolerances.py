"""The ratchet on the relaxed time-resolution tolerances (``tests/time_resolution_tolerances.py``).

Every accepted tolerance wider than the 1 % coarse-step target names the open bead that tracks narrowing or
removing it. Closing or deleting that bead without removing the relaxation from ``RELAXED_TOLERANCES`` fails
here, so a resolved entry cannot linger in the test suite. The baseline itself is pinned to the modelling guide's
1 %, and the time-resolution test modules are scanned so a wider literal tolerance cannot bypass the registry.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Iterable, List, Set

import pytest

from scripts.check_criteria import OPEN_BEAD_STATUSES
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE, RELAXED_TOLERANCES

pytestmark = pytest.mark.base

ROOT: Path = Path(__file__).resolve().parents[1]
ISSUES_PATH: Path = ROOT / ".beads" / "issues.jsonl"

#: The test modules whose tolerances the registry covers; a wider literal in any of them is an unregistered relaxation.
TIME_RESOLUTION_TEST_FILES: tuple[str, ...] = (
    "tests/test_air_conditioner_time_resolution.py",
    "tests/test_battery_round_trip_band.py",
    "tests/test_dhw_chain_time_resolution.py",
    "tests/test_electric_heaters_time_resolution.py",
    "tests/test_fuel_cell_time_resolution.py",
    "tests/test_heat_distribution_mixing.py",
    "tests/test_heat_pump_cooling_into_buffer.py",
    "tests/test_heat_pump_defrost_season.py",
    "tests/test_heat_pump_start_up_profile.py",
    "tests/test_heat_pump_time_resolution.py",
    "tests/test_space_heating_time_resolution.py",
    "tests/test_time_resolution.py",
)


def open_bead_ids(issues_path: Path = ISSUES_PATH) -> Set[str]:
    """Return the ids of the open or in-progress beads in an issues ledger."""
    assert issues_path.is_file(), f"the beads ledger is missing: {issues_path}"
    ids: Set[str] = set()
    for line in issues_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        issue = json.loads(line)
        if issue.get("status") in OPEN_BEAD_STATUSES:
            ids.add(str(issue["id"]))
    return ids


def _names(node: ast.AST) -> Iterable[str]:
    """Yield the identifier names of a simple assignment target, or nothing for an unsupported target."""
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.Attribute):
        yield node.attr
    elif isinstance(node, (ast.Tuple, ast.List)):
        for child in node.elts:
            yield from _names(child)


def _is_relative_tolerance_name(name: str) -> bool:
    """Whether ``name`` is a dimensionless relative tolerance, not an absolute or unit-bearing bound."""
    lowered = name.lower()
    if "tolerance" not in lowered:
        return False
    if "_in_" in lowered:
        return False
    tokens = lowered.split("_")
    return "abs" not in tokens and "absolute" not in tokens


def _defaults_by_parameter(node: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterable[tuple[str, ast.expr]]:
    """Yield each parameter with a default paired with its own default expression."""
    positional = [*node.args.posonlyargs, *node.args.args]
    if node.args.defaults:
        offset = len(positional) - len(node.args.defaults)
        for argument, default in zip(positional[offset:], node.args.defaults, strict=True):
            yield argument.arg, default
    for argument, keyword_default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True):
        if keyword_default is not None:
            yield argument.arg, keyword_default


def _wider_numeric_literals(node: ast.AST) -> Iterable[int | float]:
    """Yield numeric literals above the 1 % baseline directly in ``node`` or inside a dict/tuple/list value."""
    if isinstance(node, ast.Constant):
        if (
            isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)
            and node.value > COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
        ):
            yield node.value
    elif isinstance(node, ast.Dict):
        for value in node.values:
            if value is not None:
                yield from _wider_numeric_literals(value)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for element in node.elts:
            yield from _wider_numeric_literals(element)


def _wider_relative_literals(path: Path) -> List[str]:
    """Return a description of every literal relative tolerance above the 1 % baseline in ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    faults: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg in {"rel", "rel_tol"}:
                    relative = keyword.value
                    if (
                        isinstance(relative, ast.Constant)
                        and isinstance(relative.value, (int, float))
                        and not isinstance(relative.value, bool)
                        and relative.value > COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
                    ):
                        faults.append(f"{path}:{node.lineno}: literal {keyword.arg}={relative.value!r}")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            assigned = node.value
            if assigned is None:
                continue
            wider_values = list(_wider_numeric_literals(assigned))
            if not wider_values:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for name in _names(target):
                    if _is_relative_tolerance_name(name):
                        for value in wider_values:
                            faults.append(f"{path}:{node.lineno}: literal {name}={value!r}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for argument_name, default in _defaults_by_parameter(node):
                if not (
                    isinstance(default, ast.Constant)
                    and isinstance(default.value, (int, float))
                    and not isinstance(default.value, bool)
                    and default.value > COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
                ):
                    continue
                if _is_relative_tolerance_name(argument_name):
                    faults.append(
                        f"{path}:{node.lineno}: literal default {argument_name}={default.value!r}"
                    )
    return faults


def test_open_bead_ids_counts_in_progress_beads_as_open(tmp_path: Path) -> None:
    """Catches a claiming workflow (``br update --status=in_progress``) that would make its tracking bead look closed."""
    ledger = tmp_path / "issues.jsonl"
    ledger.write_text(
        "\n".join(
            json.dumps({"id": bead_id, "status": status})
            for bead_id, status in (
                ("hisim-open", "open"),
                ("hisim-progress", "in_progress"),
                ("hisim-closed", "closed"),
                ("hisim-deferred", "deferred"),
            )
        ),
        encoding="utf-8",
    )
    assert open_bead_ids(ledger) == {"hisim-open", "hisim-progress"}


def test_the_coarse_step_energy_baseline_is_the_modelling_guide_1_percent() -> None:
    """Catches a one-token widening of the shared baseline that would loosen every coarse-step energy assertion."""
    assert COARSE_STEP_ENERGY_RELATIVE_TOLERANCE == 0.01


def test_every_relaxed_resolution_tolerance_names_an_open_tracking_bead() -> None:
    """Catches a relaxation whose tracking bead is missing or already closed, so it can no longer be justified."""
    open_ids = open_bead_ids()
    assert open_ids, f"no open bead found in {ISSUES_PATH}"
    for name, relaxation in RELAXED_TOLERANCES.items():
        if relaxation.is_relative_tolerance:
            assert relaxation.tolerance > COARSE_STEP_ENERGY_RELATIVE_TOLERANCE, (
                f"{name}: tolerance {relaxation.tolerance} is not wider than the "
                f"{COARSE_STEP_ENERGY_RELATIVE_TOLERANCE} baseline; remove the registry entry"
            )
        else:
            assert relaxation.tolerance > 0.0, name
        assert relaxation.measured_drift >= 0.0, name
        assert relaxation.reason.strip(), f"{name}: the registry entry needs a reason"
        assert relaxation.bead_id in open_ids, (
            f"{name}: tracking bead {relaxation.bead_id!r} is missing or no longer open in {ISSUES_PATH}; "
            "remove the relaxation from RELAXED_TOLERANCES once its bead is resolved"
        )


def test_every_time_resolution_test_imports_its_wider_tolerances_from_the_registry() -> None:
    """Catches a time-resolution test that spells a tolerance wider than 1 % as a literal instead of registering it."""
    faults: List[str] = []
    for relative_path in TIME_RESOLUTION_TEST_FILES:
        path = ROOT / relative_path
        assert path.is_file(), f"time-resolution test file is missing: {path}"
        faults.extend(_wider_relative_literals(path))
    assert not faults, "unregistered time-resolution tolerances:\n" + "\n".join(faults)


def test_the_literal_tolerance_scan_finds_an_unregistered_wider_bound(tmp_path: Path) -> None:
    """Catches a scan that would let a wider literal tolerance bypass the registry."""
    module = tmp_path / "test_sample.py"
    module.write_text(
        "import pytest\n\n"
        "TOLERANCE = 0.06\n\n"
        "def test_bound():\n"
        "    assert 1.0 == pytest.approx(1.0, rel=0.06)\n"
        "def helper(relative_tolerance=0.02):\n"
        "    return relative_tolerance\n",
        encoding="utf-8",
    )
    faults = _wider_relative_literals(module)
    assert len(faults) == 3, faults


def test_the_literal_tolerance_scan_accepts_the_1_percent_baseline(tmp_path: Path) -> None:
    """Catches a scan that flags the modelling guide's own 1 % tolerance."""
    module = tmp_path / "test_sample.py"
    module.write_text(
        "import pytest\n\n"
        "BASELINE = 0.01\n\n"
        "def test_bound():\n"
        "    assert 1.0 == pytest.approx(1.0, rel=0.01)\n",
        encoding="utf-8",
    )
    assert not _wider_relative_literals(module)


def test_the_literal_tolerance_scan_pairs_each_default_with_its_own_parameter(tmp_path: Path) -> None:
    """Catches a scan that attributes a wide non-tolerance default to a tolerance parameter."""
    module = tmp_path / "test_sample.py"
    module.write_text(
        "def helper(timeout_in_seconds=30.0, relative_tolerance=0.02):\n"
        "    return timeout_in_seconds, relative_tolerance\n"
        "def kw_only(*, timeout_in_seconds=30.0, relative_tolerance=0.02):\n"
        "    return timeout_in_seconds, relative_tolerance\n",
        encoding="utf-8",
    )
    faults = _wider_relative_literals(module)
    assert len(faults) == 2, faults
    assert all("relative_tolerance=0.02" in fault for fault in faults), faults


def test_the_literal_tolerance_scan_ignores_absolute_and_unit_bearing_tolerances(tmp_path: Path) -> None:
    """Catches a scan that treats an absolute or unit-bearing tolerance as a relative fraction."""
    module = tmp_path / "test_sample.py"
    module.write_text(
        "RELATIVE_TOLERANCE = 0.06\n"
        "ABSOLUTE_TOLERANCE = 0.5\n"
        "TOLERANCE_IN_KELVIN = 5.0\n"
        "def helper(tolerance_in_kelvin=5.0, relative_tolerance=0.02):\n"
        "    return tolerance_in_kelvin, relative_tolerance\n",
        encoding="utf-8",
    )
    faults = _wider_relative_literals(module)
    assert len(faults) == 2, faults
    assert {fault.split("literal ", 1)[1] for fault in faults} == {
        "RELATIVE_TOLERANCE=0.06",
        "default relative_tolerance=0.02",
    }, faults


def test_the_literal_tolerance_scan_finds_wider_literals_in_containers(tmp_path: Path) -> None:
    """Catches a wider literal tolerance hidden inside a dict, tuple or list assignment."""
    module = tmp_path / "test_sample.py"
    module.write_text(
        "GENERATOR_RELATIVE_TOLERANCE = {900: 0.01, 3600: 0.05}\n"
        "BAND_TOLERANCE = (0.01, 0.03)\n"
        "LIST_TOLERANCE = [0.04]\n",
        encoding="utf-8",
    )
    faults = _wider_relative_literals(module)
    assert {fault.split("literal ", 1)[1] for fault in faults} == {
        "GENERATOR_RELATIVE_TOLERANCE=0.05",
        "BAND_TOLERANCE=0.03",
        "LIST_TOLERANCE=0.04",
    }, faults
