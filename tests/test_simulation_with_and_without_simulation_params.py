"""Tests for running a Python system setup with explicit simulation parameters and without."""
from pathlib import Path
import shutil
import textwrap

import pytest

from hisim import hisim_main
from hisim.simulationparameters import SimulationParameters
from hisim import log
from hisim import utils
from tests.testing_utils import TestingUtils


@pytest.fixture(name="synthetic_setup_path", scope="module")
def fixture_synthetic_setup_path(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Write a minimal Python setup that falls back to ``full_year_with_only_plots`` when no parameters are given."""
    setup_file = tmp_path_factory.mktemp("simu_params_setup") / "synthetic_setup_for_simu_params.py"
    setup_file.write_text(
        textwrap.dedent(
            '''\
            """Synthetic household setup. Tests running with and without SimulationParameters."""
            from typing import Optional

            from hisim.components import random_numbers, sumbuilder
            from hisim.config import ComponentID
            from hisim.setup_rules.kinds import SetupKind
            from hisim.simulator import SimulationParameters, Simulator


            def setup_function(
                my_sim: Simulator,
                my_simulation_parameters: Optional[SimulationParameters] = None,
            ) -> None:
                """Build a minimal demo system, falling back to default parameters when none are passed."""
                my_sim.declare_setup_kind(SetupKind.DEMO)
                if my_simulation_parameters is None:
                    my_simulation_parameters = SimulationParameters.full_year_with_only_plots(
                        year=2021, seconds_per_timestep=60
                    )
                my_sim.set_simulation_parameters(my_simulation_parameters)
                first = random_numbers.RandomNumbers(
                    config=random_numbers.RandomNumbersConfig(
                        component_id=ComponentID(name="RandomNumbers1"),
                        minimum=10.0,
                        maximum=20.0,
                        seed=1,
                    ),
                    my_simulation_parameters=my_simulation_parameters,
                )
                second = random_numbers.RandomNumbers(
                    config=random_numbers.RandomNumbersConfig(
                        component_id=ComponentID(name="RandomNumbers2"),
                        minimum=100.0,
                        maximum=200.0,
                        seed=2,
                    ),
                    my_simulation_parameters=my_simulation_parameters,
                )
                total = sumbuilder.SumBuilderForTwoInputs(
                    config=sumbuilder.SumBuilderConfig.preset_standard("Sum"),
                    my_simulation_parameters=my_simulation_parameters,
                )
                total.connect_input(total.SumInput1, first.component_name, first.RandomOutput)
                total.connect_input(total.SumInput2, second.component_name, second.RandomOutput)
                my_sim.add_component(first)
                my_sim.add_component(second)
                my_sim.add_component(total)
            '''
        ),
        encoding="utf-8",
    )
    return str(setup_file)


@pytest.mark.extendedbase
@utils.measure_execution_time
def test_basic_household_with_simu_params(synthetic_setup_path: str) -> None:
    """Run a setup for a single day with explicit SimulationParameters.

    Verifies that HiSim creates the result directory and writes the expected
    artifacts (finished.flag, component_connections.json, hisim_simulation.log)
    when called with a one-day SimulationParameters instance.
    """
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 60)
    simulation_parameters.result_directory = TestingUtils.get_result_directory()
    shutil.rmtree(simulation_parameters.result_directory, ignore_errors=True)
    # hisim_main.main runs the simulation for its side effects and returns the result directory.
    hisim_main.main(synthetic_setup_path, simulation_parameters)
    result_directory = Path(simulation_parameters.result_directory)
    # The simulation should have (re)created its result directory.
    assert result_directory.is_dir()
    # HiSim writes "finished.flag" at the end of a successful run as the canonical
    # completion marker, and "component_connections.json" while wiring up components.
    assert (result_directory / "finished.flag").is_file()
    # "component_connections.json" is written while wiring up components; pinning
    # the specific file is more precise than globbing for any *.json.
    assert (result_directory / "component_connections.json").is_file()
    # The run should have produced at least one log artifact.
    assert (result_directory / "hisim_simulation.log").is_file()
    log.information(str(Path.cwd()))


@pytest.mark.extendedbase
@utils.measure_execution_time
def test_basic_household_without_simu_params(
    synthetic_setup_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run a setup without explicit SimulationParameters.

    Invokes HiSim with ``simulation_parameters=None`` so the default factory
    path is exercised. ``SimulationParameters.full_year_with_only_plots`` is
    monkeypatched to a fast one-day configuration, then the test verifies that
    the result directory is (re)created and the expected artifacts
    (finished.flag, component_connections.json, hisim_simulation.log) are
    written.

    Args:
        synthetic_setup_path: Path to the minimal synthetic Python setup module.
        monkeypatch: Pytest fixture used to patch the default
            SimulationParameters factory onto a short one-day run.
    """

    # Capture the result directory that the patched factory hands to HiSim so the
    # assertions below can verify the artifacts landed where the test expects.
    captured_result_directory: list[str] = []

    def fast_default_parameters(
        cls: type[SimulationParameters],
        year: int,
        seconds_per_timestep: int,
    ) -> SimulationParameters:
        """Return a short simulation for this test while still exercising the no-params call path."""
        simulation_parameters = cls.one_day_only(year=year, seconds_per_timestep=max(seconds_per_timestep, 60 * 60))
        simulation_parameters.result_directory = TestingUtils.get_result_directory()
        captured_result_directory.append(simulation_parameters.result_directory)
        return simulation_parameters

    monkeypatch.setattr(
        SimulationParameters,
        "full_year_with_only_plots",
        classmethod(fast_default_parameters),
    )
    # A previous run's directory is cleared here, before the calculation starts: inside
    # hisim_main.main the write guard allows nothing but the run's own directories, and the
    # factory above runs before this one is admitted.
    shutil.rmtree(TestingUtils.get_result_directory(), ignore_errors=True)
    simulation_parameters = None
    # hisim_main.main runs the simulation for its side effects and returns the result directory.
    hisim_main.main(synthetic_setup_path, simulation_parameters)
    assert captured_result_directory, "Patched SimulationParameters factory was never called."
    result_directory = Path(captured_result_directory[-1])
    # The simulation should have (re)created its result directory.
    assert result_directory.is_dir()
    # HiSim writes "finished.flag" at the end of a successful run as the canonical
    # completion marker, and "component_connections.json" while wiring up components.
    assert (result_directory / "finished.flag").is_file()
    # "component_connections.json" is written while wiring up components; pinning
    # the specific file is more precise than globbing for any *.json.
    assert (result_directory / "component_connections.json").is_file()
    # The run should have produced at least one log artifact.
    assert (result_directory / "hisim_simulation.log").is_file()
    log.information(str(Path.cwd()))
