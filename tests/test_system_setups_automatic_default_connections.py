"""Test for the automatic_default_connections energy system."""

import os
from pathlib import Path

import pytest
from tests import functions_for_testing as fft
from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import simulate_energy_system
from hisim import log
from hisim import utils


ENERGY_SYSTEM_YAML: Path = (
    Path(__file__).resolve().parents[1] / "energy_systems" / "automatic_default_connections.energy_system.yaml"
)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_basic_household_with_default_connections(tmp_path: Path) -> None:
    """Test basic household with automatic default connections.

    Runs a one-day simulation of the automatic default connections household
    configuration and verifies that the simulation actually completed and wrote
    output artifacts, rather than merely failing to raise. The simulator
    populates ``result_directory`` while preparing the run and writes a
    ``finished.flag`` file once all timesteps and post-processing are complete,
    so asserting on both confirms the run produced a valid result.
    """
    simulation_parameters = fft.SetupTestParameters.one_day_with_kpis()
    simulation_parameters.result_directory = str(tmp_path / "results")
    with CalculationScope.open(
        label=str(ENERGY_SYSTEM_YAML),
        run_directory=simulation_parameters.result_directory,
    ):
        simulate_energy_system(ENERGY_SYSTEM_YAML, simulation_parameters)
    log.information(os.getcwd())

    # The simulator populates ``result_directory`` while preparing the run and
    # writes a ``finished.flag`` file once all timesteps and post-processing are
    # complete. Asserting on both confirms the run actually produced outputs
    # rather than merely failing to raise.
    results_dir = Path(simulation_parameters.result_directory)
    assert results_dir.is_dir(), f"Result directory was not created: {results_dir}"
    assert (results_dir / "finished.flag").is_file(), (
        f"finished.flag was not written to {results_dir}"
    )
    assert any(results_dir.iterdir()), f"Results directory is empty: {results_dir}"
