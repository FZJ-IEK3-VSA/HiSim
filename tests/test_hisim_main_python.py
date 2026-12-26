"""Test for running main python execution in all possible ways.

Python
├── 1 input: module.py
├── 2 inputs: module.py + module_config
├── 2 inputs: module.py + simulation_params.json
└── 3 inputs: module.py + module_config + simulation_params.json
"""

from pathlib import Path
import argparse
import textwrap
import time
from typing import List, Optional

import numpy
import pytest

from hisim import hisim_main
from hisim.simulationparameters import SimulationParameters


REPO_ROOT = Path(__file__).resolve().parent.parent

MODULE_CONFIG = str(
    REPO_ROOT
    / "hisim"
    / "building_sizer_utils"
    / "interface_configs"
    / "example_modular_household_config.json"
)
SIMULATION_PARAMS_JSON = str(
    REPO_ROOT
    / "energy_systems"
    / "parameters"
    / "2021_15minutely_noplots_buildingsizer.simulation.json"
)
SIMULATION_PARAMS_OBJECT = SimulationParameters.one_day_only(2021, 60)

SYNTHETIC_SETUP_STEM = "synthetic_household_for_hisim_main"
SYNTHETIC_SETUP_DESCRIPTION = "Synthetic household setup. Tests initialize_from_python."


@pytest.fixture(name="python_setup", scope="module")
def fixture_python_setup(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Write a minimal synthetic Python setup module for exercising ``initialize_from_python``."""
    setup_file = tmp_path_factory.mktemp("hisim_main_python") / f"{SYNTHETIC_SETUP_STEM}.py"
    setup_file.write_text(
        textwrap.dedent(
            f'''\
            """{SYNTHETIC_SETUP_DESCRIPTION}"""
            from typing import Optional

            from hisim.components import random_numbers
            from hisim.config import ComponentID
            from hisim.setup_rules.kinds import SetupKind
            from hisim.simulator import SimulationParameters, Simulator


            def setup_function(
                my_sim: Simulator,
                my_simulation_parameters: Optional[SimulationParameters] = None,
            ) -> None:
                """Build a minimal demo system with one RandomNumbers source."""
                my_sim.declare_setup_kind(SetupKind.DEMO)
                if my_simulation_parameters is None:
                    my_simulation_parameters = SimulationParameters.one_day_only(
                        year=2021, seconds_per_timestep=900
                    )
                my_sim.set_simulation_parameters(my_simulation_parameters)
                my_sim.add_component(
                    random_numbers.RandomNumbers(
                        config=random_numbers.RandomNumbersConfig(
                            component_id=ComponentID(name="RandomNumbers"),
                            minimum=10.0,
                            maximum=20.0,
                            seed=1,
                        ),
                        my_simulation_parameters=my_simulation_parameters,
                    )
                )
            '''
        ),
        encoding="utf-8",
    )
    return str(setup_file)


# ---------------------------------------------------------------------------
# initialize_from_python
# ---------------------------------------------------------------------------
# The six initialize_from_python tests below exercise the legacy Python entry point against a
# minimal synthetic setup module. They stay in `extendedbase2` while the Python entry point
# remains; the two argument-validation tests further down stay `base`. See pytest.ini.
@pytest.mark.extendedbase2
def test_initialize_from_python_without_optional_arguments(python_setup: str) -> None:
    """Initialize from python with only python module."""
    simulator = hisim_main.initialize_from_python(python_setup)

    assert simulator is not None


@pytest.mark.extendedbase2
def test_the_scenario_name_and_the_description_reach_post_processing(
    tmp_path: Path, python_setup: str
) -> None:
    """The run's two pieces of metadata travel on the simulator, not through a global.

    The description is written by this entry point, from the first line of the setup file, and
    the scenario name by the setup function — the building-sizer setups hash their configuration
    into one. The synthetic setup names no scenario at all, which is the second thing pinned
    here: a run nobody named is named after its module file, so that its rows do not reach a
    scenario evaluation anonymous. Post-processing reads both off the transfer object: the
    scenario name becomes the pyam "scenario" column and the ``name`` of ``scenario.json``, the
    description the ``description`` beside it.

    Both values are written out rather than compared with the simulator's own attributes, which
    ``prepare_post_processing`` copies: such a comparison holds whatever the two carry.
    """
    parameters = SimulationParameters.one_day_only(2021, 60)
    parameters.result_directory = str(tmp_path / "results")
    simulator = hisim_main.initialize_from_python(python_setup, my_simulation_parameters=parameters)

    assert simulator.description == SYNTHETIC_SETUP_DESCRIPTION
    assert simulator.scenario_name == "", "this setup is the one that names no scenario"

    empty_line = numpy.zeros(len(simulator.all_outputs))
    ppdt = simulator.prepare_post_processing(
        all_result_lines=[empty_line] * parameters.timesteps,
        start_counter=time.perf_counter(),
    )

    assert ppdt.scenario_name == SYNTHETIC_SETUP_STEM
    assert ppdt.description == SYNTHETIC_SETUP_DESCRIPTION


@pytest.mark.extendedbase2
def test_initialize_from_python_with_module_config(python_setup: str) -> None:
    """Initialize from python with python module and module config.

    Catches initialization with a supplied module-config path failing to return a simulator;
    initialization runs no timestep and reads no load profile.
    """
    simulator = hisim_main.initialize_from_python(
        python_setup,
        my_module_config=MODULE_CONFIG,
    )

    assert simulator is not None


@pytest.mark.extendedbase2
def test_initialize_from_python_with_simulation_parameters(python_setup: str) -> None:
    """Initialize from python with python module and simulation parameters object."""
    simulator = hisim_main.initialize_from_python(
        python_setup,
        my_simulation_parameters=SIMULATION_PARAMS_OBJECT,
    )

    assert simulator.get_simulation_parameters() is SIMULATION_PARAMS_OBJECT


@pytest.mark.extendedbase2
def test_initialize_from_python_with_simulation_parameters_json(python_setup: str) -> None:
    """Initialize from python with python module and simulation parameters json."""
    simulator = hisim_main.initialize_from_python(
        python_setup,
        my_simulation_parameters=SIMULATION_PARAMS_JSON,
    )

    simulation_parameters = simulator.get_simulation_parameters()

    assert simulation_parameters.start_date is not None
    assert simulation_parameters.end_date is not None


@pytest.mark.extendedbase2
def test_initialize_from_python_with_all_inputs(python_setup: str) -> None:
    """Initialize from python with all input arguments."""
    simulator = hisim_main.initialize_from_python(
        path_to_module=python_setup,
        my_simulation_parameters=SIMULATION_PARAMS_JSON,
        my_module_config=MODULE_CONFIG,
    )

    assert simulator is not None


@pytest.mark.base
def test_initialize_from_python_rejects_invalid_simulation_parameters(python_setup: str) -> None:
    """Initialize from python with invalid argument."""
    with pytest.raises(TypeError, match="not recognized"):
        hisim_main.initialize_from_python(
            python_setup,
            my_simulation_parameters=123,  # type: ignore[arg-type]
        )


# ---------------------------------------------------------------------------
# validate_args - Python mode
# ---------------------------------------------------------------------------
@pytest.mark.base
@pytest.mark.parametrize(
    "extra_inputs, expected_module_config, expected_simulation_parameters",
    [
        ([], None, None),
        ([MODULE_CONFIG], MODULE_CONFIG, None),
        ([MODULE_CONFIG, SIMULATION_PARAMS_JSON], MODULE_CONFIG, SIMULATION_PARAMS_JSON),
    ],
    ids=["the setup alone", "with a module configuration", "with simulation parameters too"],
)
def test_validate_python_arguments(
    python_setup: str,
    extra_inputs: List[str],
    expected_module_config: Optional[str],
    expected_simulation_parameters: Optional[str],
) -> None:
    """Validate python arguments."""
    args = argparse.Namespace(inputs=[python_setup, *extra_inputs])

    assert hisim_main.validate_args(args) == {
        "mode": "python",
        "module_file": python_setup,
        "module_config": expected_module_config,
        "my_simulation_parameters": expected_simulation_parameters,
    }


@pytest.mark.base
def test_validate_python_arguments_rejects_four_files(python_setup: str) -> None:
    """Validate four arguments rejection."""
    args = argparse.Namespace(
        inputs=[
            python_setup,
            MODULE_CONFIG,
            SIMULATION_PARAMS_JSON,
            "another.json",
        ]
    )

    with pytest.raises(ValueError, match="at most 3 arguments"):
        hisim_main.validate_args(args)
