"""Tests for network chart generation on the basic_household energy system."""
from pathlib import Path

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import simulate_energy_system
from hisim import utils
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters


ENERGY_SYSTEM_YAML: Path = (
    Path(__file__).resolve().parents[1] / "energy_systems" / "basic_household.energy_system.yaml"
)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_basic_household_network_chart(tmp_path: Path) -> None:
    """Verify that MAKE_NETWORK_CHARTS produces network chart files.

    Runs a one-day simulation of the basic household setup with only
    PostProcessingOptions.MAKE_NETWORK_CHARTS enabled and asserts that the
    expected Graphviz-rendered system network chart PNGs are written to the
    result directory.  Without these assertions the test would only check that
    nothing raised.
    """
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    simulation_parameters.result_directory = str(tmp_path / "results")
    simulation_parameters.post_processing_options.append(PostProcessingOptions.MAKE_NETWORK_CHARTS)
    with CalculationScope.open(
        label=str(ENERGY_SYSTEM_YAML),
        run_directory=simulation_parameters.result_directory,
    ):
        built = simulate_energy_system(ENERGY_SYSTEM_YAML, simulation_parameters)

    result_directory = built.simulator.get_simulation_parameters().result_directory
    results_dir = Path(result_directory)
    assert results_dir.is_dir(), f"result directory does not exist: {results_dir}"

    # MAKE_NETWORK_CHARTS renders one PNG per chart variant via Graphviz, all four
    # of them: the simulator computes the sums and means over the run that the
    # "and_results" variant labels its connections with whenever the option is set.
    for prefix in (
        "System_no_Edge_with_class_labels",
        "System_no_Edge_labels",
        "System_with_Edge_labels",
        "System_with_Edge_labels_and_results",
    ):
        matches = list(results_dir.glob(f"{prefix}*"))
        assert matches, (
            f"No network chart file matching '{prefix}*' was generated in {results_dir}"
        )
