"""Tests for the first sizing fact taken from a time-series profile: the household's yearly electricity.

The occupancy contributes ``household_electricity_consumption_in_kwh_per_year``, the sum of its own load profile over
the whole calendar year the run simulates. The sizing step gets that year from the run (``simulation_year``), and the
occupancy computes the sum only when a law reads it, from the minute profile the preparation phase prepared before the
sizing. These tests pin the value on the shipped CHR01 profile, that a short
window still gives the full year, that a leap year sums the days the source delivers, that a sizing which reads no such
fact does not compute it, that a run's configuration hands its parameters to the phase and the sizing, and what sizing
without a run does.

The profile is loaded once per calculation: the phase files it in the calculation's prepared series, the sizing reads
it there, and the run's occupancy takes its run series from there in its preparation. The last tests pin that the
shipped profile and a generated one are loaded once by the sizing and the run together, also when no law reads the
fact, that occupancies share a source and households do not, that the cars still get their profiles, also when a setup
counts its cars before the run prepares the occupancy, and that an occupancy the phase did not prepare fails.
"""

import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Sequence, Union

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
from hisim.caching.client import CacheEntry
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.result_files import LpgResultReader
from hisim.lpg.run_series import HouseholdRunSeries
from hisim.lpg.store import LpgProfileStore
from hisim.energy_system.document import RawDocument
from hisim.energy_system.executor import EnergySystemExecutor
from hisim.energy_system.loader import EnergySystemReader, load_energy_system, parse_energy_system
from hisim.energy_system.sizing_bridge import resolve_sizing
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.step import FailedRequest, PreparedKind
from hisim.preparation.store import PreparedSeriesStore, SeriesNotPreparedError
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters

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


def _prepared_store(configs: Sequence[Any], year: int) -> PreparedSeriesStore:
    """Runs the preparation phase for a one-day run of ``year`` at 60 s over ``configs`` and returns its store.

    Args:
        configs: the configurations, an occupancy among them.
        year: the run's year.

    Returns:
        PreparedSeriesStore: the store, holding the occupancy's prepared results.
    """
    store = PreparedSeriesStore()
    PreparationPhase.run(configs, SimulationParameters.one_day_only(year=year, seconds_per_timestep=60), store)
    return store


def _refuse_profile_loads(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """Makes reading a shipped profile fail the test, and returns the list of attempted reads."""
    calls: List[Any] = []

    def refuse(result_files: Any) -> Any:
        calls.append(result_files)
        raise AssertionError("a profile was loaded although nothing prepares or reads one")

    monkeypatch.setattr(LpgResultReader, "minute_profile", refuse)
    return calls


@pytest.mark.base
def test_the_fact_is_the_yearly_sum_of_the_shipped_profile() -> None:
    """Catches a sum over the wrong period, resolution or unit: 2021 lays the shipped profile onto its year by position."""
    context = ContributionContext(simulation_year=2021, prepared_series=_prepared_store([_occupancy()], 2021))
    facts = UtspLpgConnectorConfig.household_electricity_facts(_occupancy(), context)
    assert facts[FACT] == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_the_fact_without_prepared_series_names_the_remedy() -> None:
    """Catches the fact loading the profile itself, or failing without saying how a Python setup prepares it."""
    with pytest.raises(SeriesNotPreparedError, match=r"Simulator.prepare_series\(\[\.\.\.\]\)"):
        UtspLpgConnectorConfig.household_electricity_facts(_occupancy(), ContributionContext(simulation_year=2021))


@pytest.mark.base
def test_a_short_window_still_sizes_from_the_full_year() -> None:
    """Catches the fact following the run's window: a one-day run of 2021 reads the same yearly sum through the bridge."""
    one_day = SimulationParameters.one_day_only(year=2021)
    store = _prepared_store([_occupancy()], one_day.year)
    outcome = resolve_sizing([_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=one_day.year, prepared_series=store)
    assert outcome.failure is None
    assert outcome.configs[1].capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_a_leap_year_sums_the_days_the_shipped_profile_has() -> None:
    """Catches a leap year refusing the sizing: the shipped 365-day profile is summed over its days, not refused.

    2024 has 366 days and the shipped profile 365, so the full-year window is clipped to the profile; the sum is that of
    a common year, about 2,972 kWh, within the few Wh the daylight-saving reshaping moves between years.
    """
    leap_year = resolve_sizing(
        [_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=2024, prepared_series=_prepared_store([_occupancy()], 2024)
    )
    common_year = resolve_sizing(
        [_occupancy(), _reader()], {}, ["Occupancy", "Reader"], year=2023, prepared_series=_prepared_store([_occupancy()], 2023)
    )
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


@pytest.mark.base
def test_the_configuration_of_a_run_hands_its_year_to_a_reader_of_the_fact() -> None:
    """Catches configure_energy_system dropping the run's parameters on their way to the phase and the sizing."""
    configured = configure_energy_system(_ReaderSystem.model(), simulation_parameters=SimulationParameters.one_day_only(year=2021))
    reader = dict(configured.configs)["reader"]
    assert reader.capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)


@pytest.mark.base
def test_a_python_setup_seeds_the_year_into_the_engine() -> None:
    """Catches the Python path losing the year or the store: a setup's seed and store reach the occupancy's contribution."""
    engine = SizingFactEngine(seed=SizingContext(simulation_year=2021), prepared_series=_prepared_store([_occupancy()], 2021))
    _occupancy_resolved, reader = engine.resolve_all([_occupancy(), _reader()])
    assert reader.capacity_in_kwh == pytest.approx(_shipped_profile_sum_in_kwh(), rel=1e-6)
    assert engine.report.unconsumed == [("Occupancy", "occupancy_identity")]


@pytest.mark.base
@pytest.mark.parametrize("prepared_series", [None, PreparedSeriesStore()], ids=["no store", "empty store"])
def test_a_sizing_whose_fact_reads_an_unprepared_profile_is_refused_naming_the_kind(prepared_series: Any) -> None:
    """Catches the engine computing a contribution whose prepared results are missing, failing deep inside it instead."""
    engine = SizingFactEngine(seed=SizingContext(simulation_year=2021), prepared_series=prepared_series)
    with pytest.raises(ConfigSizingError, match="reads the prepared LPG_HOUSEHOLD_RESULT of 'Occupancy', which the preparation phase did not prepare"):
        engine.resolve_all([_occupancy(), _reader()])


@pytest.mark.base
def test_a_sizing_that_reads_no_profile_fact_does_not_compute_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the on-demand contribution being computed eagerly, which would lay a whole year out in every sizing run.

    The fact is the only reader that lays a profile onto the whole year clipped to the profile; the phase's run series
    follows the run's window and is not clipped.
    """
    calls: List[Any] = []
    of_household = HouseholdRunSeries.of_household

    def refuse_the_clipped_year(minute_profile: Any, **options: Any) -> Any:
        if options["clipped_to_the_profile"]:
            calls.append(options)
        return of_household(minute_profile, **options)

    monkeypatch.setattr(HouseholdRunSeries, "of_household", refuse_the_clipped_year)
    configured = configure_energy_system(load_energy_system(HOUSEHOLD_FILE), simulation_parameters=SimulationParameters.one_day_only(year=2021))
    assert not calls
    assert all(fact != FACT for _producer, fact in configured.report.unconsumed)
    assert not any("simulation_year" in warning for warning in configured.warnings), "an unread seed is no warning"


@pytest.mark.base
def test_the_run_hands_its_parameters_and_its_store_to_the_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the energy-system run configuring without its parameters, which would prepare nothing and refuse every profile fact."""
    seen: Dict[str, Any] = {}

    class _Stop(Exception):
        """Ends the construction once the sizing was called."""

    def capture(*_args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(executor_module, "configure_energy_system", capture)
    parameters = SimulationParameters.one_day_only(year=2021)
    executor = EnergySystemExecutor(parse_energy_system(HOUSEHOLD_FILE), parameters)
    with pytest.raises(_Stop):
        executor.construct()
    assert seen["simulation_parameters"] is parameters
    assert seen["prepared_series"] is executor.prepared_series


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
    profile per calcspec (:meth:`LpgProfileStore.compute`).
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

        def counted_request(store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec]) -> List[Union[LpgMinuteProfile, FailedRequest]]:
            self.requests_loaded += 1
            return results_of(store, calcspecs)

        def generate(
            _store: LpgProfileStore, missing: Dict[LpgCalcSpec, CacheEntry], _cache_directory: str
        ) -> Dict[LpgCalcSpec, Union[LpgMinuteProfile, FailedRequest]]:
            self.generator_runs.extend(calcspec.household.name for calcspec in missing)
            for entry in missing.values():
                LpgProfileStore.write_entry(entry, _constant_profile(days=3))
            return {calcspec: _constant_profile(days=3) for calcspec in missing}

        monkeypatch.setattr(LpgResultReader, "minute_profile", counted_read)
        monkeypatch.setattr(LpgProfileStore, "results_of", counted_request)
        monkeypatch.setattr(LpgProfileStore, "compute", generate)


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


def _registered(config: UtspLpgConnectorConfig, store: PreparedSeriesStore) -> UtspLpgConnector:
    """The run's occupancy of one day of 2021, registered as a simulator registers it, not yet prepared.

    Args:
        config: the occupancy's configuration.
        store: the calculation's prepared series.

    Returns:
        UtspLpgConnector: the occupancy, holding a repository of its own and ``store``.
    """
    occupancy: UtspLpgConnector = UtspLpgConnector(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60), config=config
    )
    occupancy.set_sim_repo(SimRepository())
    occupancy.set_prepared_series(store)
    return occupancy


def _prepared(config: UtspLpgConnectorConfig, store: PreparedSeriesStore) -> UtspLpgConnector:
    """The run's occupancy of one day of 2021, prepared from ``store`` as a simulator prepares it.

    Args:
        config: the occupancy's configuration.
        store: the calculation's prepared series.

    Returns:
        UtspLpgConnector: the occupancy, its series read.
    """
    occupancy = _registered(config, store)
    occupancy.i_prepare_simulation()
    return occupancy


@pytest.mark.base
def test_a_run_whose_law_reads_the_fact_parses_the_shipped_profile_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the sizing or the run's occupancy parsing the shipped files again after the phase parsed them.

    The executor's phase parses the profile before the sizing, the reader's law reads it from the run's prepared series,
    and the simulator's preparation of the occupancy takes its run series from there (the reader has no outputs, so the
    simulator is given the occupancy alone): the occupancy keeps the prepared array itself, no copy.
    """
    loads = _ProfileLoads(monkeypatch)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.result_directory = str(tmp_path / "results")
    executor = EnergySystemExecutor(_ReaderSystem.model(), parameters)
    built = executor.construct()
    assert loads.shipped_files_parsed == 1, "the phase parses the profile"
    occupancy = dict(built.wired.components)["occupancy"]
    assert isinstance(occupancy, UtspLpgConnector)
    built.simulator.add_component(occupancy)
    assert len(built.simulator.wrapped_components) == 1
    wrapped = built.simulator.wrapped_components[0]
    wrapped.prepare_calculation()
    assert loads.shipped_files_parsed == 1, "the run takes it from the prepared series"
    prepared = executor.prepared_series.result_for(occupancy.component_name, PreparedKind.HOUSEHOLD_RUN_SERIES)
    assert occupancy.electricity_consumption is prepared.electricity_consumption_in_watt
    alone = _prepared(_occupancy(), _prepared_store([_occupancy()], 2021))
    assert occupancy.electricity_consumption.tolist() == alone.electricity_consumption.tolist()
    assert occupancy.water_consumption.tolist() == alone.water_consumption.tolist()


@pytest.mark.base
def test_a_run_whose_laws_read_no_profile_fact_prepares_the_profile_once_before_sizing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches the occupancy loading nothing before the run, or loading again in its preparation."""
    loads = _ProfileLoads(monkeypatch)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.result_directory = str(tmp_path / "results")
    built = EnergySystemExecutor(parse_energy_system(HOUSEHOLD_FILE), parameters).build()
    assert loads.shipped_files_parsed == 1, "the phase loads the profile before sizing"
    occupancy = next(
        wrapped.my_component for wrapped in built.simulator.wrapped_components if isinstance(wrapped.my_component, UtspLpgConnector)
    )
    occupancy.i_prepare_simulation()
    assert loads.shipped_files_parsed == 1
    assert len(occupancy.electricity_consumption) == parameters.timesteps


@pytest.mark.base
def test_the_sizing_and_the_run_load_a_generated_profile_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the sizing or the run reading the cache entry, or asking the generator, for a profile the phase loaded."""
    loads = _ProfileLoads(monkeypatch)
    config = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    store = _prepared_store([config], 2021)
    outcome = resolve_sizing([config, _reader()], {}, ["Occupancy", "Reader"], year=2021, prepared_series=store)
    assert outcome.failure is None
    assert outcome.configs[1].capacity_in_kwh == pytest.approx(3 * 24 * 60 / 60 / 1000), "three days of 1 W"
    occupancy = _prepared(outcome.configs[0], store)
    assert loads.generator_runs == ["CHR01 Couple both at Work"]
    assert loads.requests_loaded == 1
    assert len(occupancy.electricity_consumption) == 24 * 60


@pytest.mark.base
def test_two_occupancies_share_one_source_and_two_households_keep_two(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the key naming the component, so one source is loaded per occupancy, or two households colliding.

    Two occupancies of the shipped profile share its one result whatever they are called. A generated profile is keyed
    by its calcspec, so the same occupancy in another building's calculation, where it is also the first computed
    household and gets seed 1 (D17), shares one, and two households of the generator keep two.
    """
    loads = _ProfileLoads(monkeypatch)
    first = UtspLpgConnectorConfig.for_household("OccupancyA", household=Households.CHR01_Couple_both_at_Work)
    second = UtspLpgConnectorConfig.for_household("OccupancyB", household=Households.CHR01_Couple_both_at_Work)
    in_one_building = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    in_another_building = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    in_another_building.component_id = ComponentID(name="Occupancy", building="SecondHouse")
    other_household = _generated("OtherOccupancy", Households.CHR02_Couple_30_64_age_with_work, tmp_path / "cache", monkeypatch)
    configs = [first, second, in_one_building, other_household]
    store = _prepared_store(configs, 2021)
    another_store = _prepared_store([in_another_building], 2021)
    assert loads.shipped_files_parsed == 1
    assert loads.generator_runs == ["CHR01 Couple both at Work", "CHR02 Couple, 30 - 64 age, with work"]
    assert _prepared(second, store).electricity_consumption.tolist() == _prepared(first, store).electricity_consumption.tolist()
    keys = {result.key for config in configs for result in store.prepared_results_for(config.component_id.key, PreparedKind.LPG_HOUSEHOLD_RESULT)}
    assert len(keys) == 3
    [in_another] = another_store.prepared_results_for(in_another_building.component_id.key, PreparedKind.LPG_HOUSEHOLD_RESULT)
    [in_one] = store.prepared_results_for(in_one_building.component_id.key, PreparedKind.LPG_HOUSEHOLD_RESULT)
    assert in_another.key == in_one.key


@pytest.mark.base
def test_the_preparation_hands_the_cars_the_prepared_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the car handover running before the series are read, or missing the car data of the prepared profile."""
    loads = _ProfileLoads(monkeypatch)
    with_car = dataclasses.replace(_constant_profile(days=3), car_states={"car": "states"})
    monkeypatch.setattr(LpgProfileStore, "compute", lambda _store, missing, _cache_directory: dict.fromkeys(missing, with_car))
    config = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    store = _prepared_store([config], 2021)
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
    _prepared(config, store)
    assert handed == [{"profile": [{"car": "states"}]}]
    assert loads.requests_loaded == 1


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


@pytest.mark.base
@pytest.mark.parametrize("sized_from_the_profile", [False, True])
def test_a_setup_counting_its_cars_before_the_run_loads_the_profile_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sized_from_the_profile: bool
) -> None:
    """Catches the car report read empty before the run's preparation, or the profile loaded again by the sizing or the run.

    A setup counts its cars while it builds them (``household_heatpump_car_building_sizer``): after it prepared the
    occupancy's series (``Simulator.prepare_series``), before the run prepares the occupancy. That read, the sizing and
    the preparation all take the profile from the prepared series and load nothing.
    """
    loads = _ProfileLoads(monkeypatch)
    monkeypatch.setattr(LpgProfileStore, "compute", lambda _store, missing, _cache_directory: {calcspec: _profile_with_a_car() for calcspec in missing})
    config = _generated("Occupancy", Households.CHR01_Couple_both_at_Work, tmp_path / "cache", monkeypatch)
    store = _prepared_store([config], 2021)
    assert loads.requests_loaded == 1, "the phase loads the profile"
    if sized_from_the_profile:
        outcome = resolve_sizing([config, _reader()], {}, ["Occupancy", "Reader"], year=2021, prepared_series=store)
        assert outcome.failure is None
        config = outcome.configs[0]
    occupancy = _registered(config, store)
    car_information = GenericCarInformation(my_occupancy_instance=occupancy)
    assert list(car_information.data_dict_for_car_component) == [CarProfileKey(household_name="CHR01_Couple_both_at_Work", car_name="Car1")]
    occupancy.i_prepare_simulation()
    assert loads.requests_loaded == 1, "nothing after the phase loads the profile"
    assert len(occupancy.electricity_consumption) == 24 * 60
    assert CarProfileHandover.lookup(occupancy.simulation_repository, household_name="CHR01_Couple_both_at_Work", car_name="Car1")


@pytest.mark.base
def test_an_occupancy_the_phase_did_not_prepare_fails_instead_of_loading_its_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an occupancy computing its series itself when its configuration did not pass the preparation phase."""
    calls = _refuse_profile_loads(monkeypatch)
    occupancy = _registered(_occupancy(), PreparedSeriesStore())
    with pytest.raises(SeriesNotPreparedError, match="Occupancy has no prepared HOUSEHOLD_RUN_SERIES"):
        occupancy.i_prepare_simulation()
    assert not calls
