"""Tests for the first sizing fact taken from a time-series profile: the household's yearly electricity.

The occupancy contributes ``household_electricity_consumption_in_kwh_per_year``, the sum of its own load profile over
the whole calendar year the run simulates. The sizing step gets that year from the run (``simulation_year``), and the
occupancy computes the sum only when a law reads it, because computing it loads the profile. These tests pin the
value on the shipped CHR01 profile, that a short window still gives the full year, that a leap year sums the days the
source delivers, that a sizing which reads no such fact loads no profile, that a run's configuration hands its year to
the sizing, and what sizing without a run does.

The profile is loaded once per run: the sizing keeps the minute profile it loaded in the run's repository, under a key
naming the profile's source, and the run's occupancy takes it from there in its preparation. The last tests pin the key,
that the shipped profile and a generated one are loaded once by the sizing and the run together, that a run whose laws
read no profile fact loads it once in its preparation, that occupancies share a source and households do not, and that
the cars still get their profiles, also when a setup counts its cars before the run prepares the occupancy.
"""

import dataclasses
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Sequence

import pandas as pd
import pytest
from dataclasses_json import dataclass_json
from pylpg.lpgdata import Households

from hisim import utils
from hisim.cli import ExitCodes, main
from hisim.components import loadprofilegenerator_utsp_connector as connector_module
from hisim.component import Component, SingleTimeStepValues
from hisim.components.shared import CarProfileHandover, CarProfileKey, GenericCarInformation
from hisim.components.loadprofilegenerator_utsp_connector import (
    LpgDataAcquisitionMode,
    UtspLpgConnector,
    UtspLpgConnectorConfig,
)
from hisim.config import ComponentID, ConfigBase, ConfigSizingError, ContributionContext, DisplayConfig, Sizable, Size, SizingContext, SizingFactEngine, sized_field
from hisim.energy_system import executor as executor_module
from hisim.energy_system.configure import configure_energy_system
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.result_files import LpgResultReader
from hisim.lpg.store import LpgProfileStore
from hisim.energy_system.document import RawDocument
from hisim.energy_system.executor import EnergySystemExecutor
from hisim.energy_system.loader import EnergySystemReader, load_energy_system, parse_energy_system
from hisim.energy_system.sizing_bridge import resolve_sizing
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from hisim.window_offset import WindowOffsetError

FACT = "household_electricity_consumption_in_kwh_per_year"
HOUSEHOLD_FILE = Path(__file__).resolve().parents[1] / "energy_systems" / "gas_boiler_household.energy_system.yaml"


@dataclass_json
@dataclass
class _HouseholdElectricityReaderConfig(ConfigBase):
    """A fixture consumer sized from the household's yearly electricity, as the battery will be."""

    component_id: ComponentID
    capacity_in_kwh: Sizable[float] = sized_field(rule=1.0 * Size.HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns the full class name of the component this configuration belongs to."""
        return _HouseholdElectricityReader.get_full_classname()


class _HouseholdElectricityReader(Component):
    """A component that exists only so an energy-system file can name :class:`_HouseholdElectricityReaderConfig`.

    The class-bound stage pairs the dotted name under ``class:`` with the dataclass its constructor annotates, so a
    configuration cannot appear in a file without a component to carry it. Nothing here ever runs a timestep.
    """

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _HouseholdElectricityReaderConfig) -> None:
        """Builds the reader with no inputs and no outputs.

        Args:
            my_simulation_parameters: The run's simulation parameters.
            config: The reader's configuration.
        """
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """No-op: the reader has nothing to simulate."""

    def i_prepare_simulation(self) -> None:
        """No-op: the reader needs no preparation."""

    def i_save_state(self) -> None:
        """No-op: the reader is stateless."""

    def i_restore_state(self) -> None:
        """No-op: the reader is stateless."""

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """No-op: there is nothing to double-check."""


class _ReaderSystem:
    """An energy system of the reference household's occupancy and the fixture reader of its yearly electricity."""

    #: The file, written inline: the occupancy's preset is the shipped CHR01 profile.
    TEXT: ClassVar[str] = """schema_version: 3
name: household electricity reader
setup_kind: demo
components:
  occupancy:
    class: hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector
    preset: couple_both_at_work
  reader:
    class: tests.test_household_electricity_sizing_fact._HouseholdElectricityReader
    config: {}
"""

    @classmethod
    def model(cls) -> Any:
        """Returns the parsed file."""
        return EnergySystemReader.build(RawDocument.parse_text(cls.TEXT, "inline"), "inline")


def _occupancy() -> UtspLpgConnectorConfig:
    """The reference household on its shipped profile."""
    return UtspLpgConnectorConfig.for_household(
        "Occupancy", household=Households.CHR01_Couple_both_at_Work, data_acquisition_mode=LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE
    )


def _reader() -> _HouseholdElectricityReaderConfig:
    return _HouseholdElectricityReaderConfig(component_id=ComponentID(name="Reader"))


def _shipped_profile_sum_in_kwh() -> float:
    """The yearly sum of the shipped CHR01 electricity profile, read straight from its file."""
    path = utils.HISIMPATH["occupancy"]["CHR01 Couple both at Work"]["electricity_consumption"]
    return float(pd.read_csv(path, sep=";", usecols=["Sum [kWh]"])["Sum [kWh]"].sum())


def _refuse_profile_loads(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """Makes loading a profile for sizing fail the test, and returns the list of attempted loads."""
    calls: List[Any] = []

    def refuse(config: Any, parameters: Any, **_options: Any) -> Any:
        calls.append((config, parameters))
        raise AssertionError("the sizing loaded a profile although no law reads it")

    monkeypatch.setattr(UtspLpgConnector, "electricity_consumption_of", refuse)
    return calls


@pytest.mark.base
def test_the_fact_is_the_yearly_sum_of_the_shipped_profile() -> None:
    """Catches a sum over the wrong period, resolution or unit: 2021 lays the shipped profile onto its year by position."""
    facts = UtspLpgConnectorConfig.household_electricity_facts(_occupancy(), ContributionContext(simulation_year=2021))
    assert facts[FACT] == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_a_short_window_still_sizes_from_the_full_year() -> None:
    """Catches the fact following the run's window: a one-day run of 2021 reads the same yearly sum through the bridge."""
    one_day = SimulationParameters.one_day_only(year=2021)
    outcome = resolve_sizing([_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=one_day.year)
    assert outcome.failure is None
    assert outcome.configs[1].capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_a_leap_year_sums_the_days_the_shipped_profile_has() -> None:
    """Catches a leap year refusing the sizing: the shipped 365-day profile is summed over its days, not refused.

    2024 has 366 days and the shipped profile 365, so the full-year window is clipped to the profile; the sum is that of
    a common year, about 2,972 kWh, within the few Wh the daylight-saving reshaping moves between years.
    """
    leap_year = resolve_sizing([_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=2024)
    common_year = resolve_sizing([_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=2023)
    assert leap_year.failure is None
    assert common_year.failure is None
    assert leap_year.configs[1].capacity_in_kwh == pytest.approx(common_year.configs[1].capacity_in_kwh, rel=1e-4)
    assert leap_year.configs[1].capacity_in_kwh == pytest.approx(2972.2, abs=0.5)


def _constant_profile(days: int) -> LpgMinuteProfile:
    """A profile of 1 W in every minute of ``days`` days from 1 January on the wall clock, as a source of that length.

    Args:
        days: the days the profile covers: 365 as the shipped profiles, 367 as a generator's profile of a leap year.

    Returns:
        LpgMinuteProfile: the profile.
    """
    minutes = days * 24 * 60
    return LpgMinuteProfile(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[1.0] * minutes,
        persons_at_low_activity=[0.0] * minutes,
        electricity_per_minute_in_kwh=[1 / 60_000] * minutes,
        electricity_without_flexible_appliances_per_minute_in_kwh=[1 / 120_000] * minutes,
        warm_water_per_minute_in_liter=[0.0] * minutes,
        inner_device_heat_gains_per_minute_in_kwh=[0.0] * minutes,
        flexibility={},
        car_states={},
        car_locations={},
        driving_distances={},
    )


def _occupancy_of_the_year(year: int, window_clipped_to_the_profile: bool) -> UtspLpgConnector:
    """An occupancy set up to cut a whole year's window from a profile, without loading one.

    Args:
        year: the year of the window.
        window_clipped_to_the_profile: whether the window ends where the profile does.

    Returns:
        UtspLpgConnector: the occupancy, with only what :meth:`UtspLpgConnector.series_of_the_run` reads.
    """
    occupancy: UtspLpgConnector = UtspLpgConnector.__new__(UtspLpgConnector)
    occupancy.component_name = "Occupancy"
    occupancy.utsp_config = _occupancy()
    occupancy.my_simulation_parameters = SimulationParameters.full_year(year=year, seconds_per_timestep=60)
    occupancy.window_clipped_to_the_profile = window_clipped_to_the_profile
    return occupancy


@pytest.mark.base
def test_the_clip_ends_a_leap_years_window_where_a_365_day_profile_ends() -> None:
    """Catches the clip not applied, or applied to a profile that covers the year: a generated leap year keeps 366 days.

    A run refuses the shipped profile's 365 days for the window of 2024; the sizing's clipped window takes all of
    them. A generator's profile of 2024 runs to 1 January 2025, covers the whole window and is not clipped.
    """
    with pytest.raises(WindowOffsetError):
        _occupancy_of_the_year(2024, window_clipped_to_the_profile=False).series_of_the_run(_constant_profile(days=365))
    clipped = _occupancy_of_the_year(2024, window_clipped_to_the_profile=True)
    assert len(clipped.series_of_the_run(_constant_profile(days=365)).electricity_consumption_in_watt) == 365 * 1440
    assert len(clipped.series_of_the_run(_constant_profile(days=367)).electricity_consumption_in_watt) == 366 * 1440


@pytest.mark.base
def test_the_configuration_of_a_run_hands_its_year_to_a_reader_of_the_fact() -> None:
    """Catches configure_energy_system dropping the run's year on its way to the sizing, which would refuse the reader."""
    configured = configure_energy_system(_ReaderSystem.model(), year=2021)
    reader = dict(configured.configs)["reader"]
    assert reader.capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_a_python_setup_seeds_the_year_into_the_engine() -> None:
    """Catches the Python path losing the year: a setup's seed context carries it to the occupancy's contribution."""
    engine = SizingFactEngine(seed=SizingContext(simulation_year=2021))
    _occupancy_resolved, reader = engine.resolve_all([_occupancy(), _reader()])
    assert reader.capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)
    assert engine.report.unconsumed == [("Occupancy", "occupancy_identity")]


@pytest.mark.base
def test_a_sizing_that_reads_no_profile_fact_loads_no_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the on-demand contribution being computed eagerly, which would load a profile in every sizing run."""
    calls = _refuse_profile_loads(monkeypatch)
    configured = configure_energy_system(load_energy_system(HOUSEHOLD_FILE), year=2021)
    assert not calls
    assert all(fact != FACT for _producer, fact in configured.report.unconsumed)
    assert not any("simulation_year" in warning for warning in configured.warnings), "an unread seed is no warning"


@pytest.mark.base
def test_the_run_hands_its_year_to_the_sizing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the energy-system run sizing without its year, which would refuse every profile fact at run time."""
    seen: Dict[str, Any] = {}

    class _Stop(Exception):
        """Ends the construction once the sizing was called."""

    def capture(*_args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(executor_module, "configure_energy_system", capture)
    executor = EnergySystemExecutor(parse_energy_system(HOUSEHOLD_FILE), SimulationParameters.one_day_only(year=2021))
    with pytest.raises(_Stop):
        executor.construct()
    assert seen["year"] == 2021


@pytest.mark.base
def test_sizing_without_a_run_refuses_a_profile_fact_by_naming_the_year(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a no-run sizing inventing a year, or failing without saying the year is what only a run knows."""
    calls = _refuse_profile_loads(monkeypatch)
    with pytest.raises(ConfigSizingError) as refusal:
        SizingFactEngine().resolve_all([_occupancy(), _reader()])
    message = str(refusal.value)
    assert "'simulation_year' needed by 'Occupancy' is provided by nobody" in message
    assert f"needed for {FACT}, which the law of 'Reader.capacity_in_kwh' reads" in message, "the law that needs the year"
    assert "run the system with its simulation parameters" in message, "the remedy of a run"
    assert "seed SizingContext(simulation_year=...)" in message, "the remedy of a Python setup"
    assert not calls


@pytest.mark.base
def test_the_facts_command_sizes_a_household_without_a_run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Catches ``hisim energy-system facts`` needing a run, or loading a profile, for a file no law of which reads one."""
    calls = _refuse_profile_loads(monkeypatch)
    code = main(["energy-system", "facts", str(HOUSEHOLD_FILE)])
    printed = capsys.readouterr().out
    assert code == ExitCodes.OK
    assert f"{FACT}  occupancy" in printed, "the occupancy is listed as the fact's provider, apart from the fact's name"
    assert not calls


class _ProfileLoads:
    """Counts the profile loads of the occupancy: a shipped profile's files parsed, the profile store asked.

    The occupancy reads a shipped profile with :meth:`LpgResultReader.minute_profile` and the minute profiles of the
    households the generator computes with :meth:`LpgProfileStore.results_of` (from its cache entries or the
    generator). Both are wrapped, so a test sees how often a run loads what, and the generator is replaced by a constant
    profile per calcspec (:meth:`LpgProfileStore.computed_profiles_of`).
    """

    #: The minutes of a generated profile: three days from 1 January 2021, which the one-day runs here read.
    MINUTES: ClassVar[int] = 3 * 24 * 60

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Wrap the two loads and the generator.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """
        self.shipped_files_parsed = 0
        self.requests_loaded = 0
        self.generator_runs: List[str] = []
        read_minute_profile = LpgResultReader.minute_profile
        results_of = LpgProfileStore.results_of

        def counted_read(result_files: Any) -> LpgMinuteProfile:
            self.shipped_files_parsed += 1
            minute_profile: LpgMinuteProfile = read_minute_profile(result_files)
            return minute_profile

        def counted_request(store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec]) -> List[LpgMinuteProfile]:
            self.requests_loaded += 1
            minute_profiles: List[LpgMinuteProfile] = results_of(store, calcspecs)
            return minute_profiles

        def generate(_store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec], _cache_directory: str) -> List[LpgMinuteProfile]:
            self.generator_runs.extend(calcspec.household.name for calcspec in calcspecs)
            return [_constant_profile(days=3) for _calcspec in calcspecs]

        monkeypatch.setattr(LpgResultReader, "minute_profile", counted_read)
        monkeypatch.setattr(LpgProfileStore, "results_of", counted_request)
        monkeypatch.setattr(LpgProfileStore, "computed_profiles_of", generate)


def _generated(
    name: str, household: Any, cache_directory: Path, monkeypatch: pytest.MonkeyPatch
) -> UtspLpgConnectorConfig:
    """An occupancy whose profile the local LoadProfileGenerator computes, cached in ``cache_directory``.

    Args:
        name: the occupancy's name.
        household: the catalogue household.
        cache_directory: the test's own cache directory.
        monkeypatch: pytest monkeypatch redirecting ``HISIM_CACHE_DIRECTORIES`` to ``cache_directory``.

    Returns:
        UtspLpgConnectorConfig: the configuration.
    """
    from hisim.caching import CacheSettings

    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(cache_directory))
    return UtspLpgConnectorConfig.for_household(
        name, household=household, data_acquisition_mode=LpgDataAcquisitionMode.USE_LOCAL_LPG
    )


def _prepared(config: UtspLpgConnectorConfig, repository: SimRepository) -> UtspLpgConnector:
    """The run's occupancy of one day of 2021, prepared with ``repository`` as a simulator prepares it.

    Args:
        config: the occupancy's configuration.
        repository: the run's repository.

    Returns:
        UtspLpgConnector: the occupancy, its series read.
    """
    occupancy: UtspLpgConnector = UtspLpgConnector(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60), config=config
    )
    occupancy.set_sim_repo(repository)
    occupancy.i_prepare_simulation()
    return occupancy


@pytest.mark.base
def test_the_repository_key_names_the_mode_and_the_source() -> None:
    """Catches a key built from the component, or one that leaves out what the entry holds or the mode it was read in."""
    predefined = UtspLpgConnector.minute_profile_repository_key(LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE, "a.csv|b.json")
    generated = UtspLpgConnector.minute_profile_repository_key(LpgDataAcquisitionMode.USE_LOCAL_LPG, "a.csv|b.json")
    assert predefined == "lpg_minute_profiles:use_predefined_profile:a.csv|b.json"
    assert generated == "lpg_minute_profiles:use_local_lpg:a.csv|b.json"


@pytest.mark.base
def test_kept_profiles_are_loaded_once_and_nothing_is_kept_without_a_repository() -> None:
    """Catches the store loading again on a hit, keeping a copy instead of the profiles, or keeping without a repository."""
    loads: List[List[int]] = []

    def load(positions: List[int]) -> List[LpgMinuteProfile]:
        loads.append(positions)
        return [_constant_profile(days=1) for _position in positions]

    repository = SimRepository()
    [first] = UtspLpgConnector.minute_profiles_kept_in(repository, ["key"], load)
    [second] = UtspLpgConnector.minute_profiles_kept_in(repository, ["key"], load)
    assert loads == [[0]]
    assert second is first
    assert repository.get_entry("key") is first
    UtspLpgConnector.minute_profiles_kept_in(None, ["key"], load)
    UtspLpgConnector.minute_profiles_kept_in(None, ["key"], load)
    assert loads == [[0], [0], [0]]
    kept_and_new = UtspLpgConnector.minute_profiles_kept_in(repository, ["other", "key", "third"], load)
    assert loads == [[0], [0], [0], [0, 2]], "only the keys not kept are loaded, together"
    assert kept_and_new[1] is first
    assert repository.get_entry("third") is kept_and_new[2]


@pytest.mark.base
def test_a_run_whose_law_reads_the_fact_parses_the_shipped_profile_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the run's occupancy parsing the shipped files again although the sizing just parsed them for the fact.

    The executor's sizing loads the profile for the reader's law and keeps it in the run's repository; the simulator's
    preparation of the occupancy takes it from there (the reader has no outputs, so the simulator is given the
    occupancy alone), and the occupancy's series are those of a profile read on its own.
    """
    loads = _ProfileLoads(monkeypatch)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.result_directory = str(tmp_path / "results")
    executor = EnergySystemExecutor(_ReaderSystem.model(), parameters)
    built = executor.construct()
    assert loads.shipped_files_parsed == 1, "the sizing parses the profile"
    occupancy = dict(built.wired.components)["occupancy"]
    assert isinstance(occupancy, UtspLpgConnector)
    built.simulator.add_component(occupancy)
    assert len(built.simulator.wrapped_components) == 1
    wrapped = built.simulator.wrapped_components[0]
    wrapped.prepare_calculation()
    assert loads.shipped_files_parsed == 1, "the run takes it from the repository"
    alone = _prepared(_occupancy(), SimRepository())
    assert occupancy.electricity_consumption == alone.electricity_consumption
    assert occupancy.water_consumption == alone.water_consumption
    assert [key for key in executor.simulation_repository.entries if key.startswith("lpg_minute_profiles:")] == [
        UtspLpgConnector.minute_profile_repository_key(
            LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE, "|".join(astuple(occupancy.predefined_result_files))
        )
    ]


@pytest.mark.base
def test_a_run_whose_laws_read_no_profile_fact_loads_the_profile_once_in_its_preparation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches the occupancy loading nothing, or loading at construction, in a run that does not size from its profile."""
    loads = _ProfileLoads(monkeypatch)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.result_directory = str(tmp_path / "results")
    built = EnergySystemExecutor(parse_energy_system(HOUSEHOLD_FILE), parameters).build()
    assert loads.shipped_files_parsed == 0, "nothing is loaded before the run prepares the occupancy"
    occupancy = next(
        wrapped.my_component for wrapped in built.simulator.wrapped_components if isinstance(wrapped.my_component, UtspLpgConnector)
    )
    occupancy.i_prepare_simulation()
    assert loads.shipped_files_parsed == 1
    assert len(occupancy.electricity_consumption) == parameters.timesteps


@pytest.mark.base
def test_the_sizing_and_the_run_load_a_generated_profile_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the run reading the cache entry, or asking the generator, for a profile the sizing loaded already."""
    loads = _ProfileLoads(monkeypatch)
    repository = SimRepository()
    config = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    outcome = resolve_sizing([config, _reader()], {}, ["Occupancy", "Reader"], year=2021, simulation_repository=repository)
    assert outcome.failure is None
    assert outcome.configs[1].capacity_in_kwh == pytest.approx(3 * 24 * 60 / 60 / 1000), "three days of 1 W"
    occupancy = _prepared(outcome.configs[0], repository)
    assert loads.generator_runs == ["CHR01 Couple both at Work"]
    assert loads.requests_loaded == 1
    assert len(occupancy.electricity_consumption) == 24 * 60


@pytest.mark.base
def test_two_occupancies_share_one_source_and_two_households_keep_two(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the key naming the component, so one source is loaded per occupancy, or two households colliding.

    Two occupancies of the shipped profile share its one entry whatever they are called. A generated profile is keyed by
    its cache entry, so the same occupancy in two buildings shares one, and two households of the generator keep two.
    """
    loads = _ProfileLoads(monkeypatch)
    repository = SimRepository()
    first = _prepared(UtspLpgConnectorConfig.for_household("OccupancyA", household=Households.CHR01_Couple_both_at_Work), repository)
    second = _prepared(UtspLpgConnectorConfig.for_household("OccupancyB", household=Households.CHR01_Couple_both_at_Work), repository)
    assert loads.shipped_files_parsed == 1
    assert second.electricity_consumption == first.electricity_consumption
    in_one_building = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    in_another_building = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    in_another_building.component_id = ComponentID(name="Occupancy", building="SecondHouse")
    other_household = _generated("Occupancy", Households.CHR02_Couple_30_64_age_with_work, tmp_path / "cache", monkeypatch)
    for config in (in_one_building, in_another_building, other_household):
        _prepared(config, repository)
    assert loads.generator_runs == ["CHR01 Couple both at Work", "CHR02 Couple, 30 - 64 age, with work"]
    assert len([key for key in repository.entries if key.startswith("lpg_minute_profiles:")]) == 3


@pytest.mark.base
def test_the_preparation_hands_the_cars_the_profile_taken_from_the_repository(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the car handover running before the series are read, or missing the car data of a profile from the repository."""
    _ProfileLoads(monkeypatch)
    repository = SimRepository()
    config = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    with_car = dataclasses.replace(_constant_profile(days=3), car_states={"car": "states"})
    [calcspec] = UtspLpgConnector(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021), config=config
    ).calcspecs_of_the_households()
    key = UtspLpgConnector.minute_profile_repository_key(LpgDataAcquisitionMode.USE_LOCAL_LPG, LpgProfileStore.key_of(calcspec).digest)
    repository.set_entry(key, with_car)
    handed: List[Any] = []

    class _CarInformation:
        """Stands in for the reading of the car data, which needs a generator's real car files."""

        @staticmethod
        def has_car_data(car_data_dict: Dict[str, Any]) -> bool:
            """Whether the occupancy's profile reported a car state."""
            return bool(car_data_dict["car_states"])

        def __init__(self, my_occupancy_instance: UtspLpgConnector) -> None:
            """Hands the occupancy's car states on as the cars' profiles."""
            self.data_dict_for_car_component = {"profile": my_occupancy_instance.car_data_dict["car_states"]}

    monkeypatch.setattr(connector_module, "GenericCarInformation", _CarInformation)
    monkeypatch.setattr(connector_module.CarProfileHandover, "publish", lambda repository, profiles: handed.append(profiles))
    _prepared(config, repository)
    assert handed == [{"profile": [{"car": "states"}]}]


def _profile_with_a_car() -> LpgMinuteProfile:
    """Three days of the constant profile with one car, CHR01's ``Car1``, that stays at home but in its last minute.

    Returns:
        LpgMinuteProfile: the profile, its car report in the shape the generator writes.
    """
    minutes = _ProfileLoads.MINUTES
    return dataclasses.replace(
        _constant_profile(days=3),
        car_locations={
            "LoadTypeName": "Location - Car1",
            "HouseKey": {"HouseholdName": "CHR01 Couple both at Work"},
            "TimeResolution": "00:01:00",
            "StartTime": "2021-01-01T00:00:00",
            "Values": ["Home"] * (minutes - 1) + ["Workplace"],
        },
        driving_distances={"Values": [0.0] * (minutes - 1) + [1000.0]},
    )


def _registered(config: UtspLpgConnectorConfig, repository: SimRepository) -> UtspLpgConnector:
    """The run's occupancy of one day of 2021, registered with ``repository`` as a simulator registers it, not prepared.

    Args:
        config: the occupancy's configuration.
        repository: the run's repository.

    Returns:
        UtspLpgConnector: the occupancy, its series not read.
    """
    occupancy: UtspLpgConnector = UtspLpgConnector(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60), config=config
    )
    occupancy.set_sim_repo(repository)
    return occupancy


@pytest.mark.base
@pytest.mark.parametrize("sized_from_the_profile", [False, True])
def test_a_setup_counting_its_cars_before_the_run_loads_the_profile_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sized_from_the_profile: bool
) -> None:
    """Catches the car report read empty before the run's preparation, or the profile loaded again by the preparation.

    A setup counts its cars while it builds them (``household_heatpump_car_building_sizer``): after it added the
    occupancy to the simulator, before the run prepares it. That read loads the profile, through the run's repository,
    or takes the sizing's entry there; the preparation then loads nothing and hands the cars their profiles.
    """
    loads = _ProfileLoads(monkeypatch)
    monkeypatch.setattr(LpgProfileStore, "computed_profiles_of", lambda _store, calcspecs, _cache_directory: [_profile_with_a_car() for _ in calcspecs])
    repository = SimRepository()
    config = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    if sized_from_the_profile:
        outcome = resolve_sizing([config, _reader()], {}, ["Occupancy", "Reader"], year=2021, simulation_repository=repository)
        assert outcome.failure is None
        config = outcome.configs[0]
        assert loads.requests_loaded == 1, "the sizing loads the profile"
    occupancy = _registered(config, repository)
    car_information = GenericCarInformation(my_occupancy_instance=occupancy)
    assert list(car_information.data_dict_for_car_component) == [CarProfileKey(household_name="CHR01_Couple_both_at_Work", car_name="Car1")]
    assert loads.requests_loaded == 1, "the early reader loads it, or takes the sizing's"
    occupancy.i_prepare_simulation()
    assert loads.requests_loaded == 1, "the preparation loads nothing"
    assert len(occupancy.electricity_consumption) == 24 * 60
    assert CarProfileHandover.lookup(repository, household_name="CHR01_Couple_both_at_Work", car_name="Car1")


@pytest.mark.base
def test_a_reader_before_the_occupancy_is_registered_loads_the_profile_without_keeping_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a reader outside a run failing for want of a repository, or the later preparation reading the profile again."""
    loads = _ProfileLoads(monkeypatch)
    occupancy: UtspLpgConnector = UtspLpgConnector(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60), config=_occupancy()
    )
    assert occupancy.car_data_dict == {"car_states": [], "car_locations": [], "driving_distances": []}
    assert loads.shipped_files_parsed == 1
    first_report = occupancy.car_data_dict
    assert occupancy.car_data_dict is first_report
    assert loads.shipped_files_parsed == 1, "a second read loads nothing"
    repository = SimRepository()
    occupancy.set_sim_repo(repository)
    occupancy.i_prepare_simulation()
    assert loads.shipped_files_parsed == 1
    assert not [key for key in repository.entries if key.startswith("lpg_minute_profiles:")], "nothing was kept"
