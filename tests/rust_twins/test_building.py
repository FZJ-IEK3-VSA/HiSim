"""The component harness of the building, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case builds a ``Building``
(``hisim/components/building/building.py``) beside a real ``Weather`` that shares its simulation repository, prepares
both as a run does (the weather first), steps the building through a sequence of inputs and asserts that the
implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes
that trivial and exists for the physical assertions, which hold for every implementation.

The building is a whole component (D18) that reads prepared data (D19) and a value another component publishes (D20):
built from its configuration (its envelope from the TABULA table the configuration's building code names), the run's
parameters and the weather's key digest, which its hand-over carries as the simulation repository entry
``weather_series_artifact_key``, it computes the key of its solar gains through the windows
(:class:`hisim.components.building.solar_gains.SolarGainsInputs`, the weather's digest and the windows inside) and reads
that entry from the run's cache directories. Python fetches the gains at its first timestep and fills a missing entry
there; every case below finds its entry. A twin whose cache directories hold no entry refuses, naming the digest
Python files the gains under (:func:`test_a_missing_entry_is_refused_naming_its_key`), and so does one whose entry lacks
its metadata, or one handed another weather's digest.

The cases cover the building's configurations (:data:`CONFIGURATIONS`: the default single-family home at 900 s, 60 s
and 3600 s, a multi-family house of a heavy capacity class, a scaled house that airs and cools, a house that devices
release heat into, a house in Madrid in August, windows from 1 January and from later days, two cache directories of
which only the second holds the entry) and, for each, operating points (heating, cooling, outside temperatures,
internal gains, a raised set temperature), multi-step sequences with repeated and forced passes, and generated
sequences. Recorded traces (the directories ``HISIM_TWIN_TRACES`` names) are replayed in order from the run's first
timestep.
"""

import dataclasses
import datetime
import os
import random
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.building.building import Building, BuildingConfig
from hisim.components.weather.config import LocationEnum, WeatherConfig
from hisim.components.weather.weather import Weather
from hisim.config import SizingContext
from hisim.rust_engine import trace, twins
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "building"

#: The devices the ``devices_900s`` configuration's building receives heat from: (source component, output, weight).
DEVICE_SOURCES = (("Battery", "ThermalLossInWatt", 2), ("HotWaterStorage", "HeatLossInWatt", 1))


def window(start: datetime.date, days: int, seconds_per_timestep: int,
           cache_directories: Optional[Callable[[], Sequence[str]]] = None) -> Callable[[], SimulationParameters]:
    """The run's parameters: ``days`` days from ``start`` at the given step, and the cache directories when given."""

    def make() -> SimulationParameters:
        begin = datetime.datetime(start.year, start.month, start.day)
        return SimulationParameters(begin, begin + datetime.timedelta(days=days), seconds_per_timestep,
                                    cache_directories=None if cache_directories is None else list(cache_directories()))

    return make


def default_cache_directories() -> Tuple[str, ...]:
    """The cache directories a run without its own list reads: ``HISIM_CACHE_DIRECTORIES``, else the default one."""
    return SimulationParameters.one_day_only(2021, 900).cache_locations().directories


def empty_then_default() -> Tuple[str, ...]:
    """A new, empty temporary cache directory, then the default ones: Python finds the entry in the second (or, on a
    cold cache, files it in the first), and so must the twin."""
    return (tempfile.mkdtemp(prefix="building_harness_empty_cache_"), *default_cache_directories())


def building_factory(
    parameters: Callable[[], SimulationParameters],
    *,
    location: LocationEnum = LocationEnum.AACHEN,
    building_code: str = "DE.N.SFH.05.Gen.ReEx.001.002",
    heat_capacity_class: str = "medium",
    floor_area_in_m2: float = 121.2,
    airing_and_cooling: bool = False,
    devices: bool = False,
) -> Callable[[], Building]:
    """A factory of buildings of one configuration, a fresh one per call, beside a weather of the same run whose
    preparation has published its key digest and series into the repository the two share."""

    def make() -> Building:
        run = parameters()
        repository = SimRepository()
        weather = Weather(run, WeatherConfig.for_location("Weather", location, heating_reference_temperature_in_celsius=-7.0))
        weather.set_sim_repo(repository)
        weather.i_prepare_simulation()
        config = BuildingConfig.preset_german_single_family_home("Building")
        config.weather_identity = location.name
        config.heating_reference_temperature_in_celsius = -7.0
        config = dataclasses.replace(
            config,
            building_code=building_code,
            building_heat_capacity_class=heat_capacity_class,
            absolute_conditioned_floor_area_in_m2=floor_area_in_m2,
        )
        if airing_and_cooling:
            # The airing and the cooling side of the theoretical demand need a cooling set temperature a winter house
            # reaches, above the initial temperature an aired room falls back to.
            config = dataclasses.replace(
                config,
                enable_opening_windows=True,
                initial_internal_temperature_in_celsius=20.0,
                set_heating_temperature_in_celsius=19.0,
                set_cooling_temperature_in_celsius=20.5,
            )
        config = config.resolve(SizingContext())
        building: Building = Building(my_simulation_parameters=run, config=config)
        building.set_sim_repo(repository)
        if devices:
            for source, output, weight in DEVICE_SOURCES:
                building.add_component_input_and_connect(
                    source_component_output=output,
                    source_object_name=source,
                    source_load_type=lt.LoadTypes.HEATING,
                    source_unit=lt.Units.WATT,
                    source_tags=[lt.InandOutputType.HEAT_TO_BUILDING],
                    source_weight=weight,
                )
        return building

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Building]] = {
    "sfh_jan_1_900s": building_factory(window(datetime.date(2021, 1, 1), 1, 900)),
    "sfh_jan_1_60s": building_factory(window(datetime.date(2021, 1, 1), 1, 60)),
    "sfh_jul_week_3600s": building_factory(window(datetime.date(2021, 7, 5), 7, 3600)),
    "mfh_heavy_feb_2days_900s": building_factory(window(datetime.date(2021, 2, 8), 2, 900), building_code="DE.N.MFH.05.Gen.ReEx.001.001",
                                                 heat_capacity_class="heavy", floor_area_in_m2=850.0),
    "scaled_airing_cooling_jan_1_900s": building_factory(window(datetime.date(2021, 1, 1), 1, 900), floor_area_in_m2=400.0,
                                                         airing_and_cooling=True),
    "devices_mar_15_900s": building_factory(window(datetime.date(2021, 3, 15), 1, 900), devices=True),
    "madrid_aug_900s": building_factory(window(datetime.date(2021, 8, 2), 1, 900), location=LocationEnum.MADRID),
    "second_cache_directory_900s": building_factory(window(datetime.date(2021, 1, 1), 1, 900, cache_directories=empty_then_default)),
}


def device_inputs(make: Callable[[], Building]) -> List[str]:
    """The names of a configuration's device-heat inputs."""
    building = make()
    return [port.field_name for port in building.get_channel_inputs(Building.DEVICE_HEAT_CHANNEL)]


DEVICE_INPUTS = {name: device_inputs(make) for name, make in CONFIGURATIONS.items()}


def window_length(configuration: str) -> int:
    """The run's timesteps in a configuration."""
    return int(CONFIGURATIONS[configuration]().my_simulation_parameters.timesteps)


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step: heat delivered or removed, the weather and the gains around it."""
    point = {
        Building.ThermalPowerDelivered: rng.choice([0.0, 0.0, 3000.0, 9000.0, -4000.0, rng.uniform(-6000.0, 15000.0)]),
        Building.ThermalPowerCHP: rng.choice([0.0, 0.0, 1500.0, rng.uniform(0.0, 5000.0)]),
        Building.TemperatureOutside: rng.choice([-14.0, -7.0, 0.0, 10.0, 28.0, rng.uniform(-20.0, 36.0)]),
        Building.HeatingByResidents: rng.choice([0.0, 120.0, rng.uniform(0.0, 600.0)]),
        Building.HeatingByDevices: rng.choice([0.0, 250.0, rng.uniform(0.0, 900.0)]),
        Building.BuildingTemperatureModifierInKelvin: rng.choice([0.0, 0.0, 0.0, 1.0, 2.5]),
    }
    for name in (Building.Altitude, Building.Azimuth, Building.ApparentZenith, Building.DirectNormalIrradiance,
                 Building.DirectNormalIrradianceExtra, Building.DiffuseHorizontalIrradiance, Building.GlobalHorizontalIrradiance):
        point[name] = rng.uniform(0.0, 800.0)
    for name in DEVICE_INPUTS[configuration]:
        point[name] = rng.choice([0.0, 35.0, rng.uniform(0.0, 300.0)])
    return point


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            for name in rng.sample(sorted(point), 2):
                point[name] = operating_point(rng, configuration)[name]
        else:
            point = operating_point(rng, configuration)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.1, passes=rng.choice([1, 1, 2, 3])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(2))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 10 operating points per seed, each from a fresh building."""
    rng = random.Random(1000 * seed + 11)
    for _ in range(10):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """The whole window (a day at most): the thermal mass and the indoor air carried from step to step, the solar
    gains indexed by timestep."""
    length = min(window_length(configuration), 96)
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, length, configuration))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_demand_splits_into_heating_and_cooling(implementation: str, configuration: str) -> None:
    """The theoretical demand is its heating part (never negative) plus its cooling part (never positive)."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(99, 48, configuration))
    for outputs in result.outputs:
        heating, cooling = outputs[Building.TheoreticalHeatingDemand], outputs[Building.TheoreticalCoolingDemand]
        assert heating >= 0.0 >= cooling
        assert outputs[Building.TheoreticalThermalBuildingDemand] == heating + cooling


@pytest.mark.parametrize("configuration", ["sfh_jan_1_900s", "devices_mar_15_900s"])
def test_unconnected_optional_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A setup that wires no heat delivery, no CHP, no gains and no modifier: the building reads them as absent."""
    unconnected = (Building.ThermalPowerDelivered, Building.ThermalPowerCHP, Building.HeatingByResidents,
                   Building.HeatingByDevices, Building.BuildingTemperatureModifierInKelvin)
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(17, 48, configuration), unconnected=unconnected)


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 24 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=15, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 24))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def rust_module() -> object:
    """The Rust twin's module; the case is skipped when it is not built, unless ``HISIM_TWIN_REQUIRED`` is set."""
    if os.environ.get(harness.TWIN_REQUIRED_VARIABLE):
        return __import__(twins.TWINS[TWIN].module)
    return pytest.importorskip(twins.TWINS[TWIN].module)


def python_digest(building: Building) -> str:
    """The digest of the key Python files the building's solar gains under, from the file name of its entry."""
    name = Path(building.cache_entry(building.build_solar_gains_inputs()).path).name
    return name[: -len(".cache")].rsplit("_", 1)[1]


def unprepared_building(configuration: str, cache_directory: Path) -> Building:
    """A building of a configuration whose run reads only ``cache_directory`` from now on (its weather prepared before
    with the run's own directories), its gains not fetched, so nothing fills it."""
    building = CONFIGURATIONS[configuration]()
    building.my_simulation_parameters.cache_directories = [str(cache_directory)]
    return building


def refusal_of(building: Building) -> str:
    """The message of the Rust twin's refusal to be built from the building's hand-over."""
    module = rust_module()
    with pytest.raises(ValueError) as refusal:
        module.Twin(twins.handover_json(twins.TWINS[TWIN].handover(building)))  # type: ignore[attr-defined]
    return str(refusal.value)


@pytest.mark.parametrize("configuration", ["sfh_jan_1_900s", "mfh_heavy_feb_2days_900s", "madrid_aug_900s"])
def test_a_missing_entry_is_refused_naming_its_key(implementation: str, configuration: str, tmp_path: Path) -> None:
    """A twin whose cache directories hold no entry of its solar gains refuses, naming the digest of the key Python
    files the gains under: the twin computes Python's key. Python and the stand-in compute the gains instead."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in compute missing solar gains")
    building = unprepared_building(configuration, tmp_path)
    assert python_digest(building) in refusal_of(building)


def test_another_weathers_digest_is_another_key(implementation: str, tmp_path: Path) -> None:
    """D20: the key holds the weather's digest the hand-over carries. Handed another digest, the twin looks for
    another entry and refuses, naming the digest Python computes with that weather digest."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in compute missing solar gains")
    building = unprepared_building("sfh_jan_1_900s", tmp_path)
    building.simulation_repository.set_entry(Weather.SERIES_ARTIFACT_KEY, "0" * 64)
    assert python_digest(building) in refusal_of(building)


def test_an_entry_without_its_metadata_is_refused(implementation: str, tmp_path: Path) -> None:
    """An entry whose ``.meta`` companion is missing is not shown to belong to its key: Python discards and recomputes
    it, the twin refuses it as missing, deleting nothing."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in recompute an entry they cannot validate")
    prepared = CONFIGURATIONS["sfh_jan_1_900s"]()
    prepared.fetch_solar_heat_gains_through_windows()
    digest = python_digest(prepared)
    source = next(Path(directory) / f"building_solar_gains_{digest}.cache" for directory in default_cache_directories()
                  if (Path(directory) / f"building_solar_gains_{digest}.cache").is_file())
    shutil.copy(source, tmp_path / source.name)
    building = unprepared_building("sfh_jan_1_900s", tmp_path)
    assert digest in refusal_of(building)
    assert (tmp_path / source.name).is_file()


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/building/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """A recorded run, replayed in order from its first timestep on the building built from its hand-over, gives the
    recorded outputs."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
