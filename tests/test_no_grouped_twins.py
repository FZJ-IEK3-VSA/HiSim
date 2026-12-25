"""Guard tests asserting that the retired grouped twins and grouping artefacts stay gone."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, FrozenSet, List, Tuple

import pytest

pytestmark = pytest.mark.base


class GroupedTwinGuard:
    """Repository paths and retired suffixes checked by the grouped-twin guard."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    ENERGY_SYSTEMS: ClassVar[Path] = ROOT / "energy_systems"
    RETIRED_PATTERNS: ClassVar[Tuple[str, ...]] = (
        "*.grouped.energy_system.yaml",
        "*.grouping.yaml",
        "*.probes.yaml",
    )
    #: The comparison of the translator's two kinds of base file, which still reads the old kind's names.
    ALLOWED_SWITCH_FILES: ClassVar[FrozenSet[str]] = frozenset(
        {"hisim/renovisor/roles.py", "scripts/renovisor_switch_compare.py"}
    )


def test_no_retired_grouped_twin_files_exist_in_energy_systems() -> None:
    """Catches a regenerated grouped twin, grouping decision, or probe list re-entering energy_systems/."""
    found: List[str] = [
        path.name
        for pattern in GroupedTwinGuard.RETIRED_PATTERNS
        for path in sorted(GroupedTwinGuard.ENERGY_SYSTEMS.glob(pattern))
    ]
    assert not found, f"Retired grouped-twin artefacts found in energy_systems/: {found}"


def test_no_production_module_or_script_names_a_grouped_twin_file() -> None:
    """Catches a module in hisim/ or scripts/ referencing a retired *.grouped.energy_system.yaml file."""
    offenders: List[str] = []
    for directory in ("hisim", "scripts"):
        for path in sorted((GroupedTwinGuard.ROOT / directory).rglob("*.py")):
            rel = path.relative_to(GroupedTwinGuard.ROOT).as_posix()
            if rel in GroupedTwinGuard.ALLOWED_SWITCH_FILES:
                continue
            if ".grouped.energy_system.yaml" in path.read_text(encoding="utf-8"):
                offenders.append(rel)
    assert not offenders, f"Modules still naming a *.grouped.energy_system.yaml file: {offenders}"
