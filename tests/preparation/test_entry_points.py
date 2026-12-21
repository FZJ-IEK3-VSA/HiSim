"""Tests for the two places the preparation phase runs: a Python setup's simulator and an energy-system file's configuration.

``Simulator.prepare_series`` prepares what a setup hands it and leaves prepared configurations alone, so the
simulator's own preparation before the run prepares only the rest; ``ConfigurationOutcome.prepare`` refuses a failed
phase as ``EF-4L`` at the entry of the configuration that failed (``roadmap/preparation_phase_spec.md`` §4.1).
"""

import pathlib

import pytest

from hisim.energy_system.configure import ConfigurationOutcome
from hisim.energy_system.errors import EnergySystemPreparationError
from hisim.preparation.phase import PreparationError
from hisim.preparation.plan import PreparationPlanError
from hisim.preparation.step import PreparedKind
from hisim.preparation.store import PreparedSeriesStore
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests.preparation.doubles import Configuration, Producer, Steps, configuration

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


def test_the_simulator_prepares_what_it_is_handed_once_and_refuses_without_parameters(tmp_path: pathlib.Path) -> None:
    """Catches a simulator preparing a configuration twice, which would compute a household again before the run."""
    producer = Producer()
    numbers = Configuration.with_steps(Steps.numbers(producer))
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    parameters.result_directory = str(tmp_path)
    simulator = Simulator(module_directory=str(tmp_path), module_filename="entry_points", my_simulation_parameters=None)
    with pytest.raises(ValueError, match="Simulation Parameters were not initialized"):
        simulator.prepare_series([configuration(numbers, "First", 1)])

    simulator.set_simulation_parameters(parameters)
    simulator.prepare_series([configuration(numbers, "First", 1)])
    simulator.prepare_series([configuration(numbers, "First", 1), configuration(numbers, "Second", 2)])

    assert producer.calls == [[1], [2]]
    assert simulator.prepared_series.results_for("Second", PreparedKind.LPG_HOUSEHOLD_RESULT) == (20,)


def test_a_failed_phase_is_refused_at_the_entry_of_the_configuration_that_failed() -> None:
    """Catches a preparation failure reported without its entry, or without the phase's error as its cause."""
    numbers = Configuration.with_steps(Steps.numbers(Producer(failing=(2,))))
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)

    with pytest.raises(EnergySystemPreparationError) as refusal:
        ConfigurationOutcome.prepare(
            [configuration(numbers, "First", 1), configuration(numbers, "Second", 2)], ["first", "second"], parameters, PreparedSeriesStore()
        )

    assert refusal.value.error_id.value == "EF-4L"
    assert refusal.value.location == "components.second"
    assert "Second: 2 failed" in str(refusal.value)
    assert isinstance(refusal.value.__cause__, PreparationError)


def test_steps_that_cannot_be_planned_are_refused_at_the_components() -> None:
    """Catches a plan error escaping as a bare exception: two configurations of one name cannot be told apart in the store."""
    numbers = Configuration.with_steps(Steps.numbers(Producer()))
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)

    with pytest.raises(EnergySystemPreparationError) as refusal:
        ConfigurationOutcome.prepare(
            [configuration(numbers, "Same", 1), configuration(numbers, "Same", 2)], ["first", "second"], parameters, PreparedSeriesStore()
        )

    assert refusal.value.error_id.value == "EF-4L"
    assert refusal.value.location == "components"
    assert isinstance(refusal.value.__cause__, PreparationPlanError)
