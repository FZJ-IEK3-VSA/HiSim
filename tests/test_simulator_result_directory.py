"""Tests for how :meth:`hisim.simulator.Simulator.prepare_simulation_directory` picks a directory.

The result path lives in a process-wide singleton, which is fine for the usual one-run-per-process
invocation and was not fine for anything that runs two simulations in one process — a reference
setup followed by a variant, as the economic examples do. The second run found the first run's
directory still configured in the singleton, adopted it as "set manually", and overwrote the first
run's artifacts; the comparison that followed then compared the variant against itself.

**Error class.** A failure here loses *results*, silently and after the expensive part is done, so
it is worse than a crash. The two directions below are the whole rule: a directory a caller chose
deliberately is still honoured, and a directory a previous simulator derived for itself is not.
"""

import os
from pathlib import Path

import pytest

from hisim.result_path_provider import ResultPathProviderSingleton, RunMode
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from hisim.setup_rules.kinds import SetupKind

pytestmark = pytest.mark.base


@pytest.fixture(name="clean_path_provider", autouse=True)
def fixture_clean_path_provider():
    """Gives each test a fresh path-provider singleton and leaves none behind.

    The singleton is exactly the state under test, so a test that inherited it from an earlier one
    would be testing the wrong thing, and one that leaked it would break whatever runs next.
    Autouse rather than requested per test: every test in this file needs it, and none of them has
    anything to say to it.
    """
    ResultPathProviderSingleton.reset()
    yield
    ResultPathProviderSingleton.reset()


def _simulator(directory: str, module_filename: str) -> Simulator:
    """A simulator for one setup module, with no result directory of its own yet.

    Nothing is imported and no component is added: `prepare_simulation_directory` only reads the
    module name, the module directory and the parameters' (empty) result directory, which is the
    whole input of the decision under test.

    Args:
        directory: Stands in for a setup module's directory; `results/` is created underneath it.
        module_filename: Stands in for the setup module's name, which names the run's directory.

    Returns:
        The simulator, before any component or result directory is attached.
    """
    # Annotated rather than returned directly: `Simulator.__init__` carries no annotations, so
    # mypy infers `Any` and the tests' profile rejects returning it from a typed function.
    simulator: Simulator = Simulator(
        module_directory=directory,
        module_filename=module_filename,
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600),
    )
    simulator.declare_setup_kind(SetupKind.DEMO)
    return simulator


class TestResultDirectorySelection:
    """Which directory a run ends up in, across two runs in one process."""

    def test_a_second_run_does_not_inherit_the_first_runs_directory(self, tmp_path):
        """The defect: gas reference then heat-pump variant, both writing into the gas directory."""
        reference = _simulator(str(tmp_path), "household_gas_building_sizer")
        reference.prepare_simulation_directory()
        first_directory = reference.simulation_parameters.result_directory

        variant = _simulator(str(tmp_path), "household_heatpump_building_sizer")
        variant.prepare_simulation_directory()
        second_directory = variant.simulation_parameters.result_directory

        assert "household_gas_building_sizer" in os.path.basename(first_directory)
        assert "household_heatpump_building_sizer" in os.path.basename(second_directory)
        assert first_directory != second_directory
        assert os.path.isdir(first_directory) and os.path.isdir(second_directory)

    def test_a_deliberately_configured_directory_is_still_honoured(self, tmp_path):
        """The other direction: a test, the HPC harness or RenoVisor choosing the path still wins."""
        ResultPathProviderSingleton().configure(
            run_mode=RunMode.TEST, test_name="chosen_by_the_caller", base_path=str(tmp_path)
        )
        chosen = ResultPathProviderSingleton().get_result_directory_name()

        simulator = _simulator(str(tmp_path), "household_gas_building_sizer")
        simulator.prepare_simulation_directory()

        assert simulator.simulation_parameters.result_directory == chosen

    def test_a_preset_result_directory_is_never_touched(self, tmp_path):
        """Parameters that already name a directory bypass the provider entirely, as before."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.result_directory = str(tmp_path / "explicit")
        simulator = Simulator(
            module_directory=str(tmp_path),
            module_filename="household_gas_building_sizer",
            my_simulation_parameters=parameters,
        )
        simulator.declare_setup_kind(SetupKind.DEMO)
        simulator.prepare_simulation_directory()

        assert simulator.simulation_parameters.result_directory == str(tmp_path / "explicit")


@pytest.mark.parametrize(("stated", "expected"), [("", "my_script"), ("Family in Aachen", "Family in Aachen")])
def test_a_run_nobody_named_is_named_after_its_module(tmp_path: Path, stated: str, expected: str) -> None:
    """Catches rows without a scenario name in the result tables, which nobody could tell from those of the next run."""
    simulator = _simulator(str(tmp_path), "my_script")
    simulator.setup_function = "none"
    simulator.scenario_name = stated
    steps = simulator.simulation_parameters.timesteps
    data = simulator.prepare_post_processing(all_result_lines=[[]] * steps, start_counter=0.0)
    assert data.scenario_name == expected
