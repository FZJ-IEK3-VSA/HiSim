"""The composed household gates: every canonical composed file builds, simulates one day, and closes its balance.

Each row of :data:`~hisim.energy_system.assemblies.twins.COMPOSED_TWINS` is a canonical composed energy-system file
in ``energy_systems/``, the site plus imports of ``energy_systems/assemblies/``. Each file runs for one day through the declarative executor,
verifying clean expansion, finite result columns, a closed energy balance, and KPI address renaming without unmapped
members.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Tuple

import numpy as np
import pytest

from hisim.energy_system.assemblies.twins import COMPOSED_TWINS, ComposedTwin, rename_address
from hisim.energy_system.executor import BuiltEnergySystem, run_energy_system
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder

ENERGY_SYSTEMS = Path(__file__).resolve().parents[2] / "energy_systems"
PARAMETERS = Path(__file__).resolve().parent / "one_day_balance.simulation.yaml"


@pytest.fixture(scope="module", name="composed_entry", params=sorted(COMPOSED_TWINS))
def fixture_composed_entry(request: pytest.FixtureRequest) -> ComposedTwin:
    """One composed household system per row of COMPOSED_TWINS."""
    return COMPOSED_TWINS[request.param]


@pytest.fixture(scope="module", name="composed_run")
def fixture_composed_run(
    composed_entry: ComposedTwin, tmp_path_factory: pytest.TempPathFactory
) -> Tuple[ComposedTwin, BuiltEnergySystem, Path]:
    """Run the composed system for one day in a temporary directory and return its entry, build, and result directory."""
    result_dir = tmp_path_factory.mktemp(composed_entry.stem) / "composed"
    built = run_energy_system(ENERGY_SYSTEMS / composed_entry.composed, PARAMETERS, result_directory=str(result_dir))
    return composed_entry, built, result_dir


@pytest.mark.assemblies
def test_the_composed_file_simulates_with_closed_energy_balance_and_finite_columns(
    composed_run: Tuple[ComposedTwin, BuiltEnergySystem, Path]
) -> None:
    """Catches an expansion, wiring, simulation, or energy-balance regression on any canonical composed household."""
    entry, built, result_dir = composed_run
    balance = json.loads((result_dir / "balance_report.json").read_text(encoding="utf-8"))
    assert balance["verdict"] == "closes", (entry.stem, balance)
    results = built.simulator.results_data_frame
    assert not results.empty, entry.stem
    numeric = results.select_dtypes(include=[np.number])
    assert np.isfinite(numeric.to_numpy()).all(), f"{entry.stem}: non-finite values in simulation results"


@pytest.mark.assemblies
def test_every_kpi_of_the_composed_file_maps_cleanly_through_its_table_entry(
    composed_run: Tuple[ComposedTwin, BuiltEnergySystem, Path]
) -> None:
    """Catches a new assembly member whose KPI is missing from COMPOSED_TWINS.rename."""
    entry, _, result_dir = composed_run
    raw: Dict[str, Any] = json.loads((result_dir / "all_kpis.json").read_text(encoding="utf-8"))
    kpis = list(KpiFinder(raw).entries())
    assert kpis, entry.stem
    for address, _ in kpis:
        rename_address(address, entry.rename)
