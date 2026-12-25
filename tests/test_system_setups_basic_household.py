"""Tests for the basic_household energy system."""
from pathlib import Path

import pytest

from tests import functions_for_testing as fft
from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import simulate_energy_system
from hisim import log
from hisim import utils


ENERGY_SYSTEM_YAML: Path = (
    Path(__file__).resolve().parents[1] / "energy_systems" / "basic_household.energy_system.yaml"
)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_basic_household(tmp_path: Path) -> None:
    """Test basic household energy system for a single day simulation.

    Runs a simulation of the basic household configuration for one day
    using 60-second timesteps and verifies the simulation completes
    without errors by checking that the result directory was created and
    that the ``finished.flag`` marker file was written at the end of the
    run.
    """
    mysimpar = fft.SetupTestParameters.one_day_with_kpis()
    mysimpar.result_directory = str(tmp_path / "results")
    with CalculationScope.open(label=str(ENERGY_SYSTEM_YAML), run_directory=mysimpar.result_directory):
        simulate_energy_system(ENERGY_SYSTEM_YAML, mysimpar)
    log.information(str(Path.cwd()))

    # The simulator populates ``result_directory`` while preparing the run and
    # writes a ``finished.flag`` file once all timesteps and post-processing are
    # complete. Asserting on both confirms the run actually produced outputs
    # rather than merely failing to raise.
    results_dir = Path(mysimpar.result_directory)
    assert results_dir.is_dir(), f"Result directory was not created: {results_dir}"
    assert (results_dir / "finished.flag").is_file(), (
        f"finished.flag was not written to {results_dir}"
    )
