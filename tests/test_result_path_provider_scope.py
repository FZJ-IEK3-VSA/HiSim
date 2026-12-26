"""Tests that every calculation has a result path provider and a logger of its own."""

from __future__ import annotations

import contextvars
import threading
from pathlib import Path
from typing import Callable, Iterator

import pytest

from hisim import log
from hisim.calculation_scope import CalculationScope
from hisim.result_path_provider import ResultPathProvider, RunMode
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from hisim.write_guard import GuardMode

pytestmark = pytest.mark.base


@pytest.fixture(autouse=True)
def _clean_ambient() -> Iterator[None]:
    """Start and end each test with a new provider and logger outside every calculation."""
    ResultPathProvider.reset_ambient()
    log.current_logger().reset()
    yield
    ResultPathProvider.reset_ambient()
    log.current_logger().reset()


def test_distinct_instances_are_independent() -> None:
    """Setting up one provider leaves another one alone."""
    first = ResultPathProvider()
    second = ResultPathProvider()

    assert first is not second
    first.configure(run_mode=RunMode.TEST, test_name="first_only")
    assert first.test_name == "first_only"
    assert second.test_name is None


def test_sequential_calculation_scopes_bind_fresh_provider_and_logger_instances(tmp_path: Path) -> None:
    """Each top-level CalculationScope binds fresh provider and logger instances that do not leak."""
    seen_providers = []
    seen_loggers = []

    with CalculationScope.open("first", run_directory=tmp_path / "run1", mode=GuardMode.ENFORCE):
        provider1 = ResultPathProvider.current()
        logger1 = log.current_logger()
        logger1.setup(str(tmp_path / "run1"))
        log.information("message from run1")
        seen_providers.append(provider1)
        seen_loggers.append(logger1)
        assert provider1.get_result_directory_name() == str(tmp_path / "run1")

    with CalculationScope.open("second", run_directory=tmp_path / "run2", mode=GuardMode.ENFORCE):
        provider2 = ResultPathProvider.current()
        logger2 = log.current_logger()
        seen_providers.append(provider2)
        seen_loggers.append(logger2)
        assert provider2 is not provider1
        assert logger2 is not logger1
        assert logger2.before_result_dir_created is True
        assert logger2.logging_path is None
        assert provider2.get_result_directory_name() == str(tmp_path / "run2")

    # Outside both scopes neither scoped object remains bound.
    assert ResultPathProvider.current() not in seen_providers
    assert log.current_logger() not in seen_loggers


def test_unconsumed_ambient_configuration_is_adopted_once_by_next_scope(tmp_path: Path) -> None:
    """A caller configuring ResultPathProvider.current() before CalculationScope.open is honoured once."""
    ResultPathProvider.current().configure(run_mode=RunMode.TEST, test_name="preconfigured", base_path=tmp_path)

    with CalculationScope.open("first", mode=GuardMode.ENFORCE):
        assert ResultPathProvider.current().get_result_directory_name() == str(tmp_path / "test" / "preconfigured")

    with CalculationScope.open("second", mode=GuardMode.ENFORCE):
        assert ResultPathProvider.current().get_result_directory_name() is None


def set_up_by_a_simulator(provider: ResultPathProvider, directory: Path) -> None:
    """Leave the provider as a simulator without a calculation does before it claims its directory."""
    provider.configure_for_simulator_run(module_directory=str(directory), model_name="earlier_house")


def used_by_an_earlier_run(provider: ResultPathProvider, directory: Path) -> None:
    """Leave the provider as a run does whose directory a caller chose."""
    provider.configure(run_mode=RunMode.TEST, test_name="earlier_run", base_path=directory)
    provider.claim_fresh_directory("an earlier simulator")


@pytest.mark.parametrize("leave", [set_up_by_a_simulator, used_by_an_earlier_run])
def test_a_calculation_does_not_take_over_the_directory_of_an_earlier_run(tmp_path: Path, leave: Callable[[ResultPathProvider, Path], None]) -> None:
    """Catches a calculation that writes over the results of a run before it in the same process."""
    earlier = ResultPathProvider.current()
    leave(earlier, tmp_path)
    directory = earlier.get_result_directory_name()
    assert directory is not None

    with CalculationScope.open("later", mode=GuardMode.ENFORCE):
        assert ResultPathProvider.current() is not earlier
        assert ResultPathProvider.current().get_result_directory_name() is None
    assert ResultPathProvider.current() is not earlier
    assert ResultPathProvider.current().get_result_directory_name() is None


def test_a_simulator_after_a_calculation_does_not_write_into_the_directory_of_the_one_before_it(tmp_path: Path) -> None:
    """Catches a script whose second simulator writes over the results of its first when a calculation ran in between."""

    def directory_of_a_simulator() -> str:
        simulator = Simulator(
            module_directory=str(tmp_path), module_filename="house",
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        )
        simulator.prepare_simulation_directory()
        result_directory: str = simulator.simulation_parameters.result_directory
        return result_directory

    ResultPathProvider.current().configure(run_mode=RunMode.MASS, model_name="chosen", scenario_hash_string="abc", base_path=tmp_path)
    first = directory_of_a_simulator()
    with CalculationScope.open("between", run_directory=tmp_path / "between", mode=GuardMode.ENFORCE):
        pass
    second = directory_of_a_simulator()

    assert Path(first).is_dir() and Path(second).is_dir()
    assert first != second


@pytest.mark.parametrize("given", ["to the constructor", "afterwards"])
def test_a_simulator_sets_the_level_of_its_calculations_log(tmp_path: Path, given: str) -> None:
    """Catches a simulator that sets the level of the logger outside, so its own log lacks the lines the caller asked for."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    parameters.logging_level = log.LogPrio.TRACE
    with CalculationScope.open("detailed", run_directory=tmp_path / "run", mode=GuardMode.ENFORCE):
        log.current_logger().setup(str(tmp_path / "run"))
        simulator = Simulator(
            module_directory=str(tmp_path), module_filename="house",
            my_simulation_parameters=parameters if given == "to the constructor" else None,
        )
        if given == "afterwards":
            simulator.set_simulation_parameters(parameters)
        log.trace("a detail")

    assert "a detail" in (tmp_path / "run" / "hisim_simulation.log").read_text(encoding="utf-8")
    assert log.current_logger().logging_level == log.LOGGING_DEFAULT_LEVEL


def test_a_reset_inside_a_calculation_leaves_the_provider_outside_alone(tmp_path: Path) -> None:
    """Catches a simulator inside a calculation that throws away what a caller set up for later."""
    with ResultPathProvider.scoped() as inside:
        outside = contextvars.Context().run(ResultPathProvider.current)
        outside.configure(run_mode=RunMode.TEST, test_name="for_later", base_path=tmp_path)

        assert ResultPathProvider.reset_current() is ResultPathProvider.current()
        assert ResultPathProvider.current() not in (inside, outside)
    assert ResultPathProvider.current() is outside
    renewed = ResultPathProvider.reset_current()
    assert renewed is not outside
    assert ResultPathProvider.current() is renewed


def test_only_the_next_calculation_takes_over_what_was_logged_and_set_before_it(tmp_path: Path) -> None:
    """Catches a level a caller set for one calculation that stays for all later ones, and lines that stand in no log or in two."""
    log.current_logger().logging_level = log.LogPrio.PROFILE
    log.information("while reading the parameters")
    log.profile("reading took 1 s")
    levels = []
    for name in ("first", "second"):
        with CalculationScope.open(name, run_directory=tmp_path / name, mode=GuardMode.ENFORCE):
            levels.append(log.current_logger().logging_level)
            log.current_logger().setup(str(tmp_path / name))

    assert levels == [log.LogPrio.PROFILE, log.LOGGING_DEFAULT_LEVEL]
    texts = [[(tmp_path / name / file).read_text(encoding="utf-8") for file in ("hisim_simulation.log", "profiling_timeuse.log")] for name in ("first", "second")]
    assert "while reading the parameters" in texts[0][0] and texts[0][1] == "reading took 1 s\n"
    assert texts[1] == ["", ""]


def test_a_calculation_takes_nothing_from_an_earlier_run_and_frees_the_logger_outside(tmp_path: Path) -> None:
    """Catches lines logged after a simulator without a calculation that go into that run's log for ever."""
    log.current_logger().setup(str(tmp_path / "earlier"))
    log.current_logger().logging_level = log.LogPrio.TRACE

    with CalculationScope.open("later", run_directory=tmp_path / "later", mode=GuardMode.ENFORCE):
        assert log.current_logger().logging_level == log.LOGGING_DEFAULT_LEVEL
    log.information("after both")

    assert log.current_logger().logging_path is None and "after both" in log.current_logger().log_buffer
    assert "after both" not in (tmp_path / "earlier" / "hisim_simulation.log").read_text(encoding="utf-8")


def test_a_thread_started_with_a_copy_of_the_context_logs_into_its_calculation(tmp_path: Path) -> None:
    """The way a calculation has to start a thread: its line is in the calculation's log, and its directory is known."""
    seen = []

    def work() -> None:
        log.information("from the thread")
        seen.append(ResultPathProvider.current().get_result_directory_name())

    with CalculationScope.open("threaded", run_directory=tmp_path / "run", mode=GuardMode.ENFORCE):
        log.current_logger().setup(str(tmp_path / "run"))
        thread = threading.Thread(target=contextvars.copy_context().run, args=(work,))
        thread.start()
        thread.join()

    assert "from the thread" in (tmp_path / "run" / "hisim_simulation.log").read_text(encoding="utf-8")
    assert seen == [str(tmp_path / "run")]
