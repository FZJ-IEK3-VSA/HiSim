"""Every declared preparation step reads no sized field and makes requests that can be keyed (preparation spec §4.4).

The test walks every configuration class of ``hisim.components`` that declares ``PREPARATION_STEPS``, builds each of
its presets, or what its constructor builds, and calls each step's ``requests_of`` through the phase's :class:`UnsizedConfigView`, with stub results for
what the step reads. It fails for a step that raises, among others for one that reads a sized field, for a ``reads``
entry no class provides, and for a request that is not a frozen dataclass with a canonical JSON. A test double whose
step reads a sized field shows that the check fails it.
"""

import dataclasses
import inspect
from typing import Any, ClassVar, Dict, List, Set, Tuple

import pytest
from dataclasses_json import dataclass_json

from hisim.config import ComponentID, ConfigBase, Sizable, Size, preset, presets_of, sized_field
from hisim.lpg import household_result
from hisim.preparation.step import PreparationStep, PreparedKind, PreparedResult, UnsizedConfigView
from hisim.simulationparameters import SimulationParameters
from tests.component_sweep import ComponentSweep
from tests.functions_for_testing import LocalLpgStandIn, synthetic_weather_year

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class Declarations:
    """The check of one configuration class's steps, shared by the sweep and the test double."""

    #: The run the requests are made for.
    PARAMETERS: ClassVar[SimulationParameters] = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)

    #: The digest standing in for an upstream result's key.
    STUB_KEY: ClassVar[str] = "0" * 64

    @classmethod
    def stub_result_of(cls, kind: PreparedKind) -> Any:
        """Return what stands in for an upstream result: a weather over the run, or a household with the sweep's car."""
        if kind is PreparedKind.WEATHER_SERIES:
            return synthetic_weather_year(cls.PARAMETERS.timesteps, cls.PARAMETERS.seconds_per_timestep)
        household = LocalLpgStandIn.profile_of(1000.0)
        return dataclasses.replace(household, cars=[dataclasses.replace(household.cars[0], car_name="SweepCar")])

    @classmethod
    def problems_of(cls, config_class: type, provided: Set[PreparedKind]) -> List[str]:
        """Return what is wrong with the class's steps, for every preset; empty when nothing is.

        Args:
            config_class: the configuration class.
            provided: every kind some class provides.

        Returns:
            One line per problem, naming the class, the preset and the step.
        """
        problems: List[str] = []
        built = {preset_name: builder.build("Instance") for preset_name, builder in presets_of(config_class).items()}
        built.update({label: build("Instance") for label, build in ComponentSweep.CONSTRUCTED.get(config_class, ())})
        if not built:
            problems.append(f"{config_class.__name__} has no preset and no entry in ComponentSweep.CONSTRUCTED, so its steps are not checked")
        for preset_name, config in built.items():
            for step in PreparationStep.steps_of(config_class):
                where = f"{config_class.__name__}.{preset_name} {step.kind.name}"
                problems.extend(f"{where} reads {kind.name}, which no class provides" for kind in step.reads if kind not in provided)
                upstream = {kind: (PreparedResult(key=cls.STUB_KEY, result=cls.stub_result_of(kind)),) for kind in step.reads}
                try:
                    requests = step.requests_of(UnsizedConfigView(config, step.kind), cls.PARAMETERS, upstream)
                    for request in requests:
                        if (
                            not dataclasses.is_dataclass(request)
                            or not getattr(type(request), "__dataclass_params__").frozen  # noqa: B009  # internal dataclass metadata
                        ):
                            problems.append(f"{where} makes a request that is not a frozen dataclass: {request!r}")
                        else:
                            step.key_of(request)
                except Exception as error:  # pylint: disable=broad-except
                    problems.append(f"{where} raised {type(error).__name__}: {error}")
        return problems


def stated_threshold_of(config: Any, simulation_parameters: Any, upstream: Any) -> List[Any]:
    """A double's ``requests_of`` that reads its sized field."""
    del simulation_parameters, upstream
    return [config.threshold_in_watt]


@dataclass_json
@dataclasses.dataclass
class _SizedReaderConfig(ConfigBase):
    """A configuration double whose preparation step reads a sized field."""

    component_id: ComponentID
    threshold_in_watt: Sizable[float] = sized_field(rule=0.5 * Size.HEATING_LOAD_IN_WATT)

    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
        PreparationStep(
            kind=PreparedKind.LPG_HOUSEHOLD_RESULT, requests_of=stated_threshold_of, produce_missing=lambda requests, parameters: [], key_module=household_result
        ),
    )

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_preparation_declarations._SizedReaderConfig"

    @preset(note="the only preset")
    @classmethod
    def preset_only(cls, name: str) -> "_SizedReaderConfig":
        """The only preset, its threshold sized."""
        return cls(component_id=ComponentID(name=name))


@pytest.mark.base
def test_every_declared_step_reads_no_sized_field_and_makes_keyable_requests() -> None:
    """Catches a step that reads a sized field, raises on a preset, reads a kind nobody provides, or makes an unkeyable request."""
    declaring = [config_class for config_class in ComponentSweep.config_classes() if PreparationStep.steps_of(config_class)]
    assert declaring, "the household declares steps since the preparation phase came"
    provided = {step.kind for config_class in declaring for step in PreparationStep.steps_of(config_class)}
    problems: Dict[str, List[str]] = {config_class.__name__: Declarations.problems_of(config_class, provided) for config_class in declaring}
    assert not any(problems.values()), problems


@pytest.mark.base
def test_the_check_fails_a_step_that_reads_a_sized_field() -> None:
    """Catches a check that passes everything: the double's step reads its sized threshold and must be listed."""
    problems = Declarations.problems_of(_SizedReaderConfig, {PreparedKind.LPG_HOUSEHOLD_RESULT})
    assert len(problems) == 1, problems
    assert "PreparationReadsSizedFieldError" in problems[0] and "'threshold_in_watt'" in problems[0]


@pytest.mark.base
def test_no_declared_step_producer_or_component_handles_disk_cache_directly() -> None:
    """Catches any component or preparation producer calling CacheClient, lookup_producer, atomic_cache_write or flock directly.

    All disk-cache lookup, locking and atomic writing for prepared series lives once in
    :class:`hisim.preparation.disk_cache.PreparedDiskCache`.
    """
    forbidden = ("CacheClient", "lookup_producer", "atomic_cache_write", "fcntl.flock")
    checked_modules: Set[Any] = set()
    for config_class in ComponentSweep.config_classes():
        for step in PreparationStep.steps_of(config_class):
            for fn in (step.requests_of, step.produce_missing, step.read_entry, step.write_entry):
                if fn is not None:
                    module = inspect.getmodule(fn)
                    if module is not None:
                        checked_modules.add(module)
        config_module = inspect.getmodule(config_class)
        if config_module is not None:
            checked_modules.add(config_module)
    assert checked_modules
    offenders = [
        f"{module.__name__} mentions {token}"
        for module in sorted(checked_modules, key=lambda mod: mod.__name__)
        for token in forbidden
        if token in inspect.getsource(module)
    ]
    assert not offenders, offenders
