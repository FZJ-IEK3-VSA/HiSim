"""Every program that runs an energy-system file resolves the tariff contracts a file may name.

The energy-system package takes the resolver as an argument that may be left out, because it may not import the
economics. A driver that forgets it runs every file until somebody names a contract of the catalog in one.
"""

import ast
from pathlib import Path
from typing import ClassVar, FrozenSet, List, Set

import pytest

pytestmark = pytest.mark.base


class TestDriversResolveTariffs:
    """Reads the calls under `hisim/` and `scripts/` that build an energy system from a file."""

    REPOSITORY: ClassVar[Path] = Path(__file__).resolve().parents[1]

    ENTRY_POINTS: ClassVar[FrozenSet[str]] = frozenset({"build_energy_system", "run_energy_system", "simulate_energy_system"})

    def test_every_driver_hands_the_resolver_in(self) -> None:
        """No call leaves `tariff_resolver` out.

        The package `hisim/energy_system` is not read: its functions pass on what the driver gave them, which
        `tests/test_tariff_provider.py` covers with a run from the command line.
        """
        drivers: Set[str] = set()
        without: List[str] = []
        for path in [*(self.REPOSITORY / "hisim").rglob("*.py"), *(self.REPOSITORY / "scripts").rglob("*.py")]:
            source = path.read_text(encoding="utf-8")
            if "energy_system" in path.parts or not any(f"{name}(" in source for name in self.ENTRY_POINTS):
                continue
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in self.ENTRY_POINTS:
                    drivers.add(path.relative_to(self.REPOSITORY).as_posix())
                    if "tariff_resolver" not in {keyword.arg for keyword in node.keywords}:
                        without.append(f"{path.relative_to(self.REPOSITORY)}:{node.lineno}")
        assert {"hisim/cli.py", "hisim/hisim_main.py", "hisim/renovisor/run.py", "scripts/runner.py", "scripts/midyear_oracle.py"} <= drivers
        assert not without
