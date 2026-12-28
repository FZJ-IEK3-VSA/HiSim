"""Test doubles of the preparation phase: configurations whose steps request integers and a producer that records calls.

The doubles are plain dataclasses, not configuration classes: the plan and the phase read only a configuration's
``component_id`` and its class's ``PREPARATION_STEPS``. Their keys are real producer keys over a small module of the
LPG package, :mod:`hisim.lpg.household_result`, which the producer layering accepts.
"""

import contextlib
import dataclasses
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Iterator, List, Mapping, Optional, Sequence, Tuple, Type, cast

from hisim.config import ComponentID
from hisim.lpg import household_result
from hisim.preparation.step import FailedRequest, PreparationStep, PreparedKind, PreparedResult
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@dataclass(frozen=True)
class NumberRequest:
    """A request for the result of one number."""

    number: int


@dataclass
class Producer:
    """Answers each request with ten times its number, or a failure for the numbers in :attr:`failing`, and records every call."""

    failing: Tuple[int, ...] = ()
    error: Optional[Exception] = None
    calls: List[List[int]] = field(default_factory=list)

    def __call__(self, requests: Sequence[NumberRequest], simulation_parameters: Any) -> List[Any]:
        """Answer the requests and record their numbers."""
        del simulation_parameters
        self.calls.append([request.number for request in requests])
        return [FailedRequest(f"{request.number} failed", self.error) if request.number in self.failing else request.number * 10 for request in requests]


def parameters_with_cache(*cache_directories: Path) -> SimulationParameters:
    """Return the parameters of a day whose cache is the directories given, read in their order."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.cache_directories = [str(directory) for directory in cache_directories]
    return parameters


def numbers_of(config: Any, simulation_parameters: Any, upstream: Mapping[PreparedKind, Tuple[PreparedResult, ...]]) -> List[NumberRequest]:
    """Request one result per number the configuration states."""
    del simulation_parameters, upstream
    return [NumberRequest(number) for number in config.numbers]


def sums_of(config: Any, simulation_parameters: Any, upstream: Mapping[PreparedKind, Tuple[PreparedResult, ...]]) -> List[NumberRequest]:
    """Request the result of the sum of the upstream results."""
    del config, simulation_parameters
    return [NumberRequest(sum(prepared.result for prepared in upstream[PreparedKind.LPG_HOUSEHOLD_RESULT]))]


class TimeLimit:
    """Fails a test that waits for a lock for ever; without it, pytest would hang until the CI job is stopped."""

    #: Far longer than any test here takes, in s.
    IN_SECONDS: ClassVar[float] = 90.0

    @classmethod
    @contextlib.contextmanager
    def on_the_block(cls) -> Iterator[None]:
        """Raise a ``TimeoutError`` in the block once the time is up, also while it waits for a lock."""

        def fail(_signal_number: int, _frame: Any) -> None:
            raise TimeoutError(f"still waiting after {cls.IN_SECONDS} s")

        before = signal.signal(signal.SIGALRM, fail)
        signal.setitimer(signal.ITIMER_REAL, cls.IN_SECONDS)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, before)


class Steps:
    """Builds the steps of the doubles: ``LPG_HOUSEHOLD_RESULT`` requests numbers, ``HOUSEHOLD_RUN_SERIES`` sums them."""

    @staticmethod
    def numbers(producer: Producer, reads: Tuple[PreparedKind, ...] = ()) -> PreparationStep:
        """The step of ``LPG_HOUSEHOLD_RESULT``."""
        return PreparationStep(
            kind=PreparedKind.LPG_HOUSEHOLD_RESULT, requests_of=numbers_of, produce_missing=producer, key_module=household_result, reads=reads
        )

    @classmethod
    def numbers_on_disk(cls, produce_missing: Any) -> PreparationStep:
        """The step of ``LPG_HOUSEHOLD_RESULT`` with a producer of the caller's, its results kept in the disk cache as plain text."""

        def read_entry(path: str, request: NumberRequest) -> int:
            del request
            return int(Path(path).read_text(encoding="utf-8"))

        def write_entry(path: str, number: int) -> None:
            Path(path).write_text(str(number), encoding="utf-8")

        return dataclasses.replace(cls.numbers(produce_missing), read_entry=read_entry, write_entry=write_entry)

    @staticmethod
    def sums(producer: Producer, reads: Tuple[PreparedKind, ...] = (PreparedKind.LPG_HOUSEHOLD_RESULT,)) -> PreparationStep:
        """The step of ``HOUSEHOLD_RUN_SERIES``."""
        return PreparationStep(
            kind=PreparedKind.HOUSEHOLD_RUN_SERIES, requests_of=sums_of, produce_missing=producer, key_module=household_result, reads=reads
        )


@dataclass
class Configuration:
    """A configuration double; a subclass states its steps in ``PREPARATION_STEPS``."""

    component_id: ComponentID
    numbers: Tuple[int, ...] = ()

    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = ()

    @classmethod
    def with_steps(cls, *steps: PreparationStep) -> Type["Configuration"]:
        """Return a subclass declaring the steps given."""
        return cast(Type[Configuration], type("ConfigurationWithSteps", (cls,), {"PREPARATION_STEPS": steps}))


def configuration(configuration_class: type, name: str, *numbers: int) -> Any:
    """Return a configuration of the class, named and stating the numbers."""
    return configuration_class(component_id=ComponentID(name=name), numbers=numbers)
