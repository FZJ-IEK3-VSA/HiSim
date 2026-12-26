"""Test for the default_connections energy system."""

from pathlib import Path

import pytest

from tests import functions_for_testing as fft
from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import simulate_energy_system
from hisim import utils
from hisim.postprocessingoptions import PostProcessingOptions


ENERGY_SYSTEM_YAML: Path = (
    Path(__file__).resolve().parents[1] / "energy_systems" / "default_connections.energy_system.yaml"
)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_basic_household_with_default_connections(tmp_path: Path) -> None:
    """Test that the default_connections energy system runs with default component connections.

    Verifies that the energy system defined in ``energy_systems/default_connections.energy_system.yaml``
    executes successfully using default connection configurations for a one-day simulation
    with 60-second timesteps. Beyond merely running without raising, the test pins the
    concrete outcome: the simulator populates the result directory, writes its
    ``finished.flag`` marker after all timesteps and post-processing have completed, and
    exports the simulation results to a CSV file. Checking for the exported CSV (in addition
    to the ``finished.flag`` marker) confirms the run actually produced result data rather
    than only writing a completion flag, which distinguishes a real, completed run from a
    silent no-op.
    """
    # The shared helper switches on the KPI and cost options, so this exercises post-processing
    # rather than only the timestep loop. CSV export is added on top because this test also asserts
    # that result data was actually emitted, not just a ``finished.flag`` marker.
    simulation_parameters = fft.SetupTestParameters.one_day_with_kpis()
    simulation_parameters.result_directory = str(tmp_path / "results")
    simulation_parameters.post_processing_options.extend(
        [
            PostProcessingOptions.EXPORT_TO_CSV,
            PostProcessingOptions.EXPORT_RESULTS_IN_ONE_FILE,
        ]
    )
    with CalculationScope.open(
        label=str(ENERGY_SYSTEM_YAML),
        run_directory=simulation_parameters.result_directory,
    ):
        simulate_energy_system(ENERGY_SYSTEM_YAML, simulation_parameters)

    # The simulator populates ``result_directory`` while preparing the run (it mutates the
    # same SimulationParameters instance passed in above) and writes a ``finished.flag`` file
    # once all timesteps and post-processing are complete. Guard against an unset directory
    # first so a failure here produces a clear assertion error instead of a TypeError from
    # ``Path(None)``.
    assert simulation_parameters.result_directory, (
        "Simulation did not populate result_directory on the SimulationParameters instance."
    )
    results_dir = Path(simulation_parameters.result_directory)
    assert results_dir.is_dir(), f"Result directory was not created: {results_dir}"
    assert (results_dir / "finished.flag").is_file(), (
        f"finished.flag was not written to {results_dir}"
    )
    # EXPORT_TO_CSV together with EXPORT_RESULTS_IN_ONE_FILE writes a single
    # ``all_results.csv`` containing every component output for the simulated period. Its
    # presence is a stronger signal than ``finished.flag`` alone that post-processing
    # actually emitted result data.
    all_results_csv = results_dir / "all_results.csv"
    assert all_results_csv.is_file(), f"all_results.csv was not written to {results_dir}"
