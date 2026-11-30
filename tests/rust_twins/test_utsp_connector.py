"""The component harness of the occupancy, the LoadProfileGenerator connector, run as Python, as the stand-in of its twin
and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case builds a
``UtspLpgConnector`` (``hisim/components/loadprofilegenerator_utsp_connector.py``) of a real household, steps it through
a sequence of inputs and asserts that the implementation gives Python's outputs bit for bit
(:func:`harness.assert_same_as_python`).

The occupancy is a whole component (D18) that reads prepared data (D19). Built from its configuration and the run's
parameters, it reads its households' minute profiles and cuts the run's five series from them: in
``USE_PREDEFINED_PROFILE`` mode, the one RenoVisor runs, from the shipped profile's files below the run's inputs
directory (or an external directory the configuration names); in the generator's modes from the cache entries named by
its legacy key (the configuration's key view, the entry's content, version and the run's year), one entry per request,
a list of households with duplicates being requested one by one under varied guids. Python's preparation fills a missing
entry by running the LoadProfileGenerator before the twin is built; the cases here use the one household and year the
cache holds (CHR01 in 2021), and a twin whose entries are missing refuses, naming the digest of every key Python would
file them under (:func:`test_missing_entries_are_refused_naming_their_keys`), which checks the key, the guid variation
and the cache directories without running the generator.

The step publishes its five series' values of the timestep, the electricity's energy over the step and the appliance
electricity not released indoors. Where ``WarmWaterMassInput`` is wired it also runs its warm-water branch, which
publishes nothing but divides by the difference between the storage's supply temperature and the return, and so
raises ``ZeroDivisionError`` where they are equal. The configurations (:data:`CONFIGURATIONS`): the shipped CHR01
profile with and without its washing machine and dishwasher, from the inputs directory and from an external directory,
and the generator's cached CHR01, at 60 s, 900 s and 3600 s, from 1 January, later days and the year's last day, a leap
day, and two cache directories of which only the second holds the entry. The cases: every timestep with warm water,
the warm-water inputs wired, half wired and unwired, non-finite supplies and flows, the supply at the return's
temperature (refused), a timestep past the series (refused), a forecasting occupancy (refused by the twin), and the
missing entries. Recorded traces (the directories ``HISIM_TWIN_TRACES`` names) are replayed in order from the run's
first timestep.
"""

import dataclasses
import datetime
import functools
import math
import os
import random
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim import utils
from hisim.caching.local import CacheEntryMetadata
from hisim.components.loadprofilegenerator_utsp_connector import (
    LpgDataAcquisitionMode as Mode,
    UtspLpgConnector as Occupancy,
    UtspLpgConnectorConfig,
)
from hisim.rust_engine import trace, twins
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "utsp_connector"

#: The return temperature of the warm-water branch, the fresh water's 10 °C plus 6 K: a supply at it is refused.
RETURN_TEMPERATURE_IN_CELSIUS = 16.0

#: The name the cached generator entry was filed under: an entry's file name starts with the instance's name.
CACHED_NAME = "UTSPConnector"

#: The year the cache holds the generator's CHR01 profile for.
CACHED_YEAR = 2021


def default_cache_directories() -> Tuple[str, ...]:
    """The cache directories a run without its own list reads: ``HISIM_CACHE_DIRECTORIES``, else the default one."""
    return SimulationParameters.one_day_only(2021, 900).cache_locations().directories


def empty_then_default() -> Tuple[str, ...]:
    """A new, empty temporary cache directory, then the default ones: the entry is found in the second."""
    return (tempfile.mkdtemp(prefix="occupancy_harness_empty_cache_"), *default_cache_directories())


@functools.lru_cache(maxsize=None)
def external_profile_directory() -> str:
    """A copy of the shipped CHR01 files in a directory named after the profile, as an external profile is given."""
    shipped = os.path.dirname(utils.HISIMPATH["occupancy"]["CHR01 Couple both at Work"]["water_consumption"])
    directory = os.path.join(tempfile.mkdtemp(prefix="occupancy_harness_external_"), "CHR01_Couple_both_at_Work")
    shutil.copytree(shipped, directory)
    return directory


def window(start: datetime.date, days: int, seconds_per_timestep: int,
           cache_directories: Optional[Callable[[], Sequence[str]]] = None) -> Callable[[], SimulationParameters]:
    """The run's parameters: ``days`` days from ``start`` at the given step, and the cache directories when given."""

    def make() -> SimulationParameters:
        begin = datetime.datetime(start.year, start.month, start.day)
        return SimulationParameters(begin, begin + datetime.timedelta(days=days), seconds_per_timestep,
                                    cache_directories=None if cache_directories is None else list(cache_directories()))

    return make


def predefined(**changes: object) -> Callable[[], UtspLpgConnectorConfig]:
    """The shipped CHR01 profile, RenoVisor's occupancy, with the given fields changed."""
    return lambda: dataclasses.replace(UtspLpgConnectorConfig.preset_couple_both_at_work("Occupancy"), **changes)  # type: ignore[arg-type]


def generator(mode: Mode = Mode.USE_LOCAL_LPG, name: str = CACHED_NAME, **changes: object) -> Callable[[], UtspLpgConnectorConfig]:
    """CHR01 as the LoadProfileGenerator computes it, under the name its cached entry was filed with."""
    return lambda: dataclasses.replace(UtspLpgConnectorConfig.preset_couple_both_at_work(name), data_acquisition_mode=mode, **changes)  # type: ignore[arg-type]


def occupancy_factory(config: Callable[[], UtspLpgConnectorConfig], parameters: Callable[[], SimulationParameters],
                      predictive_control: bool = False) -> Callable[[], Occupancy]:
    """A factory of occupancies of one configuration, a fresh one per call; building one reads its profiles."""

    def make() -> Occupancy:
        occupancy_config = config()
        if predictive_control:
            occupancy_config = dataclasses.replace(occupancy_config, predictive_control=True)
        occupancy: Occupancy = Occupancy(parameters(), occupancy_config)
        occupancy.set_sim_repo(SimRepository())
        return occupancy

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Occupancy]] = {
    "chr01_jan_1_900s": occupancy_factory(predefined(), window(datetime.date(2021, 1, 1), 1, 900)),
    "chr01_jan_1_60s": occupancy_factory(predefined(), window(datetime.date(2021, 1, 1), 1, 60)),
    "chr01_jul_week_3600s": occupancy_factory(predefined(), window(datetime.date(2021, 7, 5), 7, 3600)),
    "chr01_dec_31_900s": occupancy_factory(predefined(), window(datetime.date(2021, 12, 31), 1, 900)),
    "chr01_leap_day_900s": occupancy_factory(predefined(), window(datetime.date(2024, 2, 29), 1, 900)),
    "chr01_no_washing_machine_mar_15_900s": occupancy_factory(
        predefined(profile_with_washing_machine_and_dishwasher=False), window(datetime.date(2021, 3, 15), 2, 900)),
    "chr01_external_directory_jan_1_900s": occupancy_factory(
        # The lambda defers copying the external directory to the first build, not the import.
        lambda: predefined(predefined_loadprofile_filepaths=external_profile_directory())(),  # pylint: disable=unnecessary-lambda
        window(datetime.date(2021, 1, 1), 1, 900)),
    "lpg_chr01_jan_1_900s": occupancy_factory(generator(), window(datetime.date(CACHED_YEAR, 1, 1), 1, 900)),
    "lpg_chr01_jun_14_60s": occupancy_factory(generator(), window(datetime.date(CACHED_YEAR, 6, 14), 1, 60)),
    "lpg_chr01_dec_31_3600s": occupancy_factory(generator(), window(datetime.date(CACHED_YEAR, 12, 31), 1, 3600)),
    "lpg_chr01_second_cache_directory_900s": occupancy_factory(
        generator(), window(datetime.date(CACHED_YEAR, 3, 1), 1, 900, cache_directories=empty_then_default)),
}

#: The configurations the warm-water cases run in: the step does not depend on where the series came from.
WARM_WATER_CONFIGURATIONS = ["chr01_jan_1_900s", "chr01_jan_1_60s", "lpg_chr01_jun_14_60s", "chr01_jul_week_3600s"]


def length_of(configuration: str) -> int:
    """The run's timesteps in a configuration."""
    return int(CONFIGURATIONS[configuration]().my_simulation_parameters.timesteps)


def warm_water(rng: random.Random) -> Dict[str, float]:
    """The storage's supply: before it has published (zeros), a usual one, or an unusual one, never at the return's
    temperature."""
    return {
        Occupancy.WW_MassInput: rng.choice([0.0, 0.0, 0.05, rng.uniform(0.0, 0.3)]),
        Occupancy.WW_TemperatureInput: rng.choice([0.0, 0.0, 50.0, 45.0, rng.uniform(17.0, 70.0), rng.uniform(0.0, 15.9)]),
    }


def steps_of(configuration: str, seed: int) -> List[Step]:
    """Every timestep with a warm-water supply, repeated and forced passes; the same for a seed."""
    rng = random.Random(seed)
    return [Step(warm_water(rng), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3]))
            for _ in range(length_of(configuration))]


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(2))
def test_every_timestep_agrees_with_python(implementation: str, configuration: str, seed: int) -> None:
    """The whole window with the warm water wired: each output is its series' value, the energy and the difference
    derived from them."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps_of(configuration, seed))
    occupancy = CONFIGURATIONS[configuration]()
    for timestep, outputs in enumerate(result.outputs):
        electricity = occupancy.electricity_consumption[timestep]
        if outputs[Occupancy.ElectricalPowerConsumption] != outputs[Occupancy.ElectricalPowerConsumption]:
            continue  # a repeated or forced pass sets nothing
        assert outputs[Occupancy.ElectricalPowerConsumption] == electricity
        assert outputs[Occupancy.ApplianceElectricityNotReleasedIndoorsInWatt] == electricity - occupancy.heating_by_devices[timestep]


@pytest.mark.parametrize("configuration", WARM_WATER_CONFIGURATIONS)
@pytest.mark.parametrize("unconnected", [(Occupancy.WW_MassInput, Occupancy.WW_TemperatureInput), (Occupancy.WW_MassInput,),
                                         (Occupancy.WW_TemperatureInput,)], ids=["unwired", "temperature_only", "mass_only"])
def test_warm_water_wired_in_part_or_not_agrees_with_python(implementation: str, configuration: str, unconnected: tuple) -> None:
    """Without the mass input the branch is not run; with it but without the temperature, the temperature reads 0."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps_of(configuration, 7), unconnected=unconnected)


@pytest.mark.parametrize("configuration", WARM_WATER_CONFIGURATIONS)
@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, 1.7e308, -1.7e308, 5e-324, -0.0])
@pytest.mark.parametrize("name", [Occupancy.WW_MassInput, Occupancy.WW_TemperatureInput])
def test_extreme_warm_water_inputs_agree_with_python(implementation: str, configuration: str, value: float, name: str) -> None:
    """A non-finite, huge, subnormal or negative-zero supply or flow is carried as Python carries it."""
    steps = steps_of(configuration, 9)
    for step in steps:
        step.inputs[name] = value
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", WARM_WATER_CONFIGURATIONS)
@pytest.mark.parametrize("supply", [RETURN_TEMPERATURE_IN_CELSIUS, math.nextafter(RETURN_TEMPERATURE_IN_CELSIUS, 0.0),
                                    math.nextafter(RETURN_TEMPERATURE_IN_CELSIUS, 99.0)])
def test_a_supply_at_the_return_temperature_is_refused(implementation: str, configuration: str, supply: float) -> None:
    """A supply at exactly the return's temperature raises ZeroDivisionError at the first step that draws warm water,
    in every implementation; one a bit above or below does not."""
    steps = [Step({Occupancy.WW_MassInput: 0.1, Occupancy.WW_TemperatureInput: supply}) for _ in range(length_of(configuration))]
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    occupancy = CONFIGURATIONS[configuration]()
    draws = any(value > 0 for value in occupancy.water_consumption)
    assert (result.raised == "ZeroDivisionError") == (draws and supply == RETURN_TEMPERATURE_IN_CELSIUS)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_timestep_past_the_series_is_refused(implementation: str, configuration: str) -> None:
    """A step past the series' end raises, as Python's indexing does, with the warm water wired or not."""
    steps = steps_of(configuration, 11) + [Step({Occupancy.WW_MassInput: 0.1, Occupancy.WW_TemperatureInput: 50.0})]
    assert harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps).raised == "IndexError"
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps,
                                           unconnected=(Occupancy.WW_MassInput, Occupancy.WW_TemperatureInput))
    assert result.raised == "IndexError"


def test_a_forecasting_occupancy_is_refused(implementation: str) -> None:
    """An occupancy that writes the 24 h electricity forecast into the simulation repository has no twin: the twin
    refuses its hand-over with NotImplementedError. Python and the stand-in, which is Python, run it."""
    make = occupancy_factory(predefined(), window(datetime.date(2021, 1, 1), 1, 900), predictive_control=True)
    if implementation != "rust":
        harness.run_sequence(make, implementation, [Step({})])
        return
    with pytest.raises(ValueError, match="^NotImplementedError"):
        harness.Stepper(make(), implementation)


def rust_module() -> object:
    """The Rust twin's module; the case is skipped when it is not built, unless ``HISIM_TWIN_REQUIRED`` is set."""
    if os.environ.get(harness.TWIN_REQUIRED_VARIABLE):
        return __import__(twins.TWINS[TWIN].module)
    return pytest.importorskip(twins.TWINS[TWIN].module)


class UnbuiltOccupancy(Occupancy):
    """An occupancy whose constructor reads nothing: the hand-over of one whose entries are missing, taken without
    running the LoadProfileGenerator to fill them. A hand-over names the class its twin mirrors, not this one."""

    def build(self) -> None:
        """Leave the series unread."""
        self.car_data_dict = {"car_states": [], "car_locations": [], "driving_distances": []}


def missing_handover(config: UtspLpgConnectorConfig, parameters: SimulationParameters) -> str:
    """The hand-over of an occupancy whose entries are not read: what Python hands its twin before building it."""
    return twins.handover_json(twins.TWINS[TWIN].handover(UnbuiltOccupancy(parameters, config)))


def python_digests(config: UtspLpgConnectorConfig, parameters: SimulationParameters) -> List[str]:
    """The digests of the keys Python files the occupancy's entries under, one per request, in its order."""
    occupancy = UnbuiltOccupancy(parameters, config)
    _, household_configs = occupancy.minute_profile_cache_entries_of_households(cache_dir_path=config.cache_dir_path)
    return [CacheEntryMetadata.hash_of(Occupancy.minute_profile_key_material(household, parameters)) for household in household_configs]


#: Configurations whose entries no cache holds, each with what makes it miss.
MISSING: Dict[str, Tuple[Callable[[], UtspLpgConnectorConfig], Callable[[Path], SimulationParameters]]] = {
    "local_lpg_another_year": (generator(), lambda tmp: window(datetime.date(2022, 1, 1), 1, 900)()),
    "utsp_mode": (generator(Mode.USE_UTSP), lambda tmp: window(datetime.date(CACHED_YEAR, 1, 1), 1, 900)()),
    "another_name": (generator(name="Occupancy"), lambda tmp: window(datetime.date(CACHED_YEAR, 1, 1), 1, 900)()),
    "own_cache_directory": (generator(), lambda tmp: window(datetime.date(CACHED_YEAR, 1, 1), 1, 900, cache_directories=lambda: [str(tmp)])()),
    "households_with_duplicates": (
        lambda: generator(household=[UtspLpgConnectorConfig.preset_couple_both_at_work("x").household] * 2  # pylint: disable=unnecessary-lambda
                          + [UtspLpgConnectorConfig.preset_couple_both_at_work("x").household])(),
        lambda tmp: window(datetime.date(CACHED_YEAR, 1, 1), 1, 900)()),
}


@pytest.mark.parametrize("case", sorted(MISSING))
def test_missing_entries_are_refused_naming_their_keys(implementation: str, case: str, tmp_path: Path) -> None:
    """A twin whose cache directories hold no entry of a request refuses, naming the digest of every key Python would
    file the missing entries under: the twin computes Python's legacy keys, guids varied for duplicate households. Python
    and the stand-in run the LoadProfileGenerator instead."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in compute a missing profile")
    config_of, parameters_of = MISSING[case]
    config, parameters = config_of(), parameters_of(tmp_path)
    module = rust_module()
    with pytest.raises(ValueError) as refusal:
        module.Twin(missing_handover(config, parameters))  # type: ignore[attr-defined]
    digests = python_digests(config, parameters)
    assert len(set(digests)) == len(digests)
    for digest in digests:
        assert digest in str(refusal.value)


def test_a_configured_cache_directory_wins(implementation: str, tmp_path: Path) -> None:
    """A ``cache_dir_path`` in the configuration is the one directory the entries are looked up in, whatever the run's
    cache directories are: the cached CHR01 is not found there."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in compute a missing profile")
    config = generator(cache_dir_path=str(tmp_path))()
    parameters = window(datetime.date(CACHED_YEAR, 1, 1), 1, 900)()
    module = rust_module()
    with pytest.raises(ValueError) as refusal:
        module.Twin(missing_handover(config, parameters))  # type: ignore[attr-defined]
    assert python_digests(config, parameters)[0] in str(refusal.value)


def test_an_entry_without_its_metadata_is_refused(implementation: str, tmp_path: Path) -> None:
    """An entry whose ``.meta`` companion is missing is not shown to belong to its key: Python discards and recomputes
    it, the twin refuses it as missing, deleting nothing."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in recompute an entry they cannot validate")
    parameters = window(datetime.date(CACHED_YEAR, 1, 1), 1, 900)()
    config = generator()()
    digest = python_digests(config, parameters)[0]
    name = f"{CACHED_NAME}_{digest}.cache"
    source = next(Path(directory) / name for directory in default_cache_directories() if (Path(directory) / name).is_file())
    shutil.copy(source, tmp_path / name)
    module = rust_module()
    with pytest.raises(ValueError) as refusal:
        module.Twin(missing_handover(config, window(datetime.date(CACHED_YEAR, 1, 1), 1, 900, cache_directories=lambda: [str(tmp_path)])()))  # type: ignore[attr-defined]
    assert digest in str(refusal.value)
    assert (tmp_path / name).is_file()


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/utsp_connector/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """A recorded run, replayed in order from its first timestep on the occupancy built from its hand-over, gives the
    recorded outputs."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
