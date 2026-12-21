"""Tests for the occupancy's cache of the LoadProfileGenerator's minute profile, through the profile store.

The occupancy describes each household the LoadProfileGenerator computes by a calcspec
(:meth:`UtspLpgConnectorConfig.calcspecs_of_the_households`) and asks the profile store (:class:`hisim.lpg.store.LpgProfileStore`)
for their minute profiles: the whole requested year, one value per wall-clock minute. Every run cuts its window and
timestep from the profile when it reads it, so the generator runs once per calcspec, not once per window and
resolution. These tests pin that the generator runs once, that a profile served from the cache gives the same series
as one just computed, what the calcspec names and what it does not, which seeds duplicated households get, that each
entry's metadata names the calcspec that produced it, and that a run finding only some of its households in the cache
computes each missing household once.

The local generator is replaced by :class:`FakeGenerator`, which serves the shipped CHR01 profile as its result files,
by :class:`SeededFakeGenerator`, whose files depend on the seed, or the whole computation by
:class:`ApartmentGenerator`, which gives every request a profile of its own.
"""

import dataclasses
import datetime
import json
import math
import os
import pathlib
from typing import ClassVar, Dict, List, Optional

import pytest
from pylpg.lpgdata import EnergyIntensityType, Households

from hisim import utils
from hisim.caching import CacheEntry, CacheEntryMetadata
from hisim.components.loadprofilegenerator_utsp_connector import (
    LpgDataAcquisitionMode,
    UtspLpgConnector,
    UtspLpgConnectorConfig,
)
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.step import PreparedKind
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class FakeGenerator:
    """Stands in for the local LoadProfileGenerator: serves the shipped CHR01 files as its results and counts its runs.

    The shipped files carry the names the generator writes (``Results/SumProfiles.HH1.Electricity.csv``,
    ``Results/BodilyActivityLevel.High.HH1.json``, ...), so the occupancy reads them exactly as a local calculation's
    results. They hold no flexibility and no car files, as a household without a car.
    """

    #: The shipped profile's files.
    SHIPPED = utils.HISIMPATH["occupancy"]["CHR01 Couple both at Work"]

    def __init__(self, directory: pathlib.Path) -> None:
        """Lay out a result folder of links to the shipped files below ``directory``.

        Args:
            directory: a scratch directory of the test.
        """
        self.runs = 0
        self.result_folder = directory / "generator"
        results = self.result_folder / "Results"
        results.mkdir(parents=True)
        for shipped_file in [
            *self.SHIPPED["number_of_residents"],
            self.SHIPPED["electricity_consumption"],
            self.SHIPPED["electricity_consumption_without_washing_machine_and_dishwasher"],
            self.SHIPPED["water_consumption"],
            self.SHIPPED["heating_by_devices"],
        ]:
            (results / os.path.basename(shipped_file)).symlink_to(shipped_file)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make every occupancy run this fake instead of the local LoadProfileGenerator.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """

        def result_folder_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> str:
            """Count one run of the generator and return the result folder it would have written."""
            del source, calculation_index, calcspec, cache_directory
            self.runs += 1
            return str(self.result_folder)

        monkeypatch.setattr(LocalPylpgSource, "result_folder_of", result_folder_of)


class ApartmentGenerator:
    """Stands in for the whole computation: gives every calcspec a constant profile of its own and records the seeds.

    A building of three apartments of one household type has the seeds 1, 2 and 3 (D17). The profile of the apartment
    with seed ``s`` has ``s`` residents awake in every minute, ``s`` W of electricity and ``s`` l of warm water per
    minute, and its seed in its car and flexibility data, so the building's sum is 6 residents and 6 W in every minute,
    and an apartment counted twice or served another apartment's profile shows in the sum and in the car data.
    """

    #: The minutes of each profile: three days, which cover the two-day runs of the tests from 1 January 2021.
    MINUTES_PER_PROFILE: ClassVar[int] = 3 * 24 * 60
    #: The electricity of one profile unit, in kWh per minute: 1 W for one minute.
    ELECTRICITY_PER_SEED_UNIT_IN_KWH: ClassVar[float] = 1 / 60_000

    def __init__(self) -> None:
        """Start with no request made."""
        self.requested_seeds: List[int] = []

    @classmethod
    def profile_of(cls, seed: int) -> LpgMinuteProfile:
        """Return the profile the generator gives the apartment with ``seed``; its values are described on the class.

        Args:
            seed: the apartment's random seed.

        Returns:
            LpgMinuteProfile: the apartment's profile, from 1 January 2021 00:00 on the wall clock.
        """
        units = seed
        return LpgMinuteProfile(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=[float(units)] * cls.MINUTES_PER_PROFILE,
            persons_at_low_activity=[0.0] * cls.MINUTES_PER_PROFILE,
            electricity_per_minute_in_kwh=[units * cls.ELECTRICITY_PER_SEED_UNIT_IN_KWH] * cls.MINUTES_PER_PROFILE,
            electricity_without_flexible_appliances_per_minute_in_kwh=[0.0] * cls.MINUTES_PER_PROFILE,
            warm_water_per_minute_in_liter=[float(units)] * cls.MINUTES_PER_PROFILE,
            inner_device_heat_gains_per_minute_in_kwh=[0.0] * cls.MINUTES_PER_PROFILE,
            flexibility={"seed": seed},
            car_states={"seed": seed},
            car_locations={"seed": seed},
            driving_distances={"seed": seed},
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make every occupancy that misses its cache take its profiles from this generator.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """

        def compute(store: LpgProfileStore, missing: Dict[LpgCalcSpec, CacheEntry], cache_directory: str) -> Dict[LpgCalcSpec, LpgMinuteProfile]:
            """Record each calcspec's seed, cache its profile and return it."""
            del cache_directory
            answers = {}
            for calcspec, entry in missing.items():
                self.requested_seeds.append(calcspec.random_seed)
                answers[calcspec] = self.profile_of(calcspec.random_seed)
                store.write_entry(entry, answers[calcspec])
            return answers

        monkeypatch.setattr(LpgProfileStore, "compute", compute)


class SeededFakeGenerator:
    """Stands in for the local generator with result files whose values depend on the random seed it receives.

    Every calculated minute gets the same electricity and warm-water value derived from the seed, so two
    requests with different seeds produce different cached profiles while a rerun with the same seed produces
    the same files bit for bit. The activity files give two awake residents and no asleep residents.
    """

    #: The minutes of each profile: three days, which cover the two-day runs of the tests from 1 January 2021.
    MINUTES_PER_PROFILE: ClassVar[int] = 3 * 24 * 60

    def __init__(self, directory: pathlib.Path) -> None:
        """Start with no request made below ``directory``.

        Args:
            directory: a scratch directory of the test.
        """
        self.directory = directory
        self.seeds: List[int] = []

    @classmethod
    def result_folder_for(cls, directory: pathlib.Path, random_seed: int) -> pathlib.Path:
        """Write and return the result folder of a request with ``random_seed``.

        Args:
            directory: the root below which the result folder is written.
            random_seed: the seed of the calcspec.

        Returns:
            pathlib.Path: the result folder the connector reads.
        """
        folder = directory / f"generator_{random_seed}"
        results = folder / "Results"
        results.mkdir(parents=True, exist_ok=True)
        start_time = "2021-01-01T00:00:00"
        for filename, values in (
            ("BodilyActivityLevel.High.HH1.json", [2.0] * cls.MINUTES_PER_PROFILE),
            ("BodilyActivityLevel.Low.HH1.json", [0.0] * cls.MINUTES_PER_PROFILE),
        ):
            (results / filename).write_text(
                json.dumps(
                    {
                        "Name": filename,
                        "TimeResolution": "00:01:00",
                        "StartTime": start_time,
                        "Values": values,
                    }
                ),
                encoding="utf-8",
            )
        electricity_per_minute_in_kwh = (random_seed % 997 + 1) * 1e-6
        warm_water_per_minute_in_liter = float(random_seed % 100 + 1)
        heat_per_minute_in_kwh = (random_seed % 89 + 1) * 1e-8
        for filename, column, value in (
            ("SumProfiles.HH1.Electricity.csv", "Sum [kWh]", electricity_per_minute_in_kwh),
            ("SumProfiles.NoFlex.HH1.Electricity.csv", "Sum [kWh]", electricity_per_minute_in_kwh / 2),
            ("SumProfiles.HH1.Warm Water.csv", "Sum [L]", warm_water_per_minute_in_liter),
            ("SumProfiles.HH1.Inner Device Heat Gains.csv", "Sum [kWh]", heat_per_minute_in_kwh),
        ):
            rows = [f"Timestep;Time;{column}\n"]
            rows.extend(f"{minute};minute {minute};{value}\n" for minute in range(cls.MINUTES_PER_PROFILE))
            (results / filename).write_text("".join(rows), encoding="utf-8")
        return folder

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make every occupancy run this fake instead of the local LoadProfileGenerator.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """

        def result_folder_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> str:
            """Record the random seed, write its result folder and return its path."""
            del source, calculation_index, cache_directory
            self.seeds.append(calcspec.random_seed)
            return str(self.result_folder_for(self.directory, calcspec.random_seed))

        monkeypatch.setattr(LocalPylpgSource, "result_folder_of", result_folder_of)


class Runs:
    """Build the parameters and the occupancies of the runs the tests compare."""

    #: The first minute of the shipped profile's year.
    NEW_YEAR = datetime.datetime(2021, 1, 1)

    @classmethod
    def parameters(
        cls,
        directory: pathlib.Path,
        days: int,
        seconds_per_timestep: int,
        start: datetime.datetime = NEW_YEAR,
        part_load_above_seconds: Optional[float] = None,
    ) -> SimulationParameters:
        """Return the parameters of a run of ``days`` days from ``start``, caching in ``directory / "cache"``.

        Args:
            directory: where the run writes and caches.
            days: the run's length in days.
            seconds_per_timestep: the run's timestep, in s.
            start: the run's start.
            part_load_above_seconds: the run's part-load threshold, in s, or ``None`` for the default.

        Returns:
            SimulationParameters: the parameters.
        """
        return SimulationParameters(
            start_date=start,
            end_date=start + datetime.timedelta(days=days),
            seconds_per_timestep=seconds_per_timestep,
            result_directory=str(directory / "results"),
            post_processing_options=[],
            cache_dir_path=str(directory / "cache"),
            part_load_above_seconds=part_load_above_seconds,
        )

    @classmethod
    def config(
        cls,
        mode: LpgDataAcquisitionMode = LpgDataAcquisitionMode.USE_LOCAL_LPG,
        household: Optional[object] = None,
    ) -> UtspLpgConnectorConfig:
        """Return an occupancy of CHR01, or of ``household``, in ``mode``.

        Args:
            mode: where the profile comes from.
            household: a household reference or a list of them; CHR01 when omitted.

        Returns:
            UtspLpgConnectorConfig: the configuration.
        """
        return UtspLpgConnectorConfig.for_household(
            "Occupancy",
            Households.CHR01_Couple_both_at_Work if household is None else household,  # type: ignore[arg-type]  # a reference or a list
            data_acquisition_mode=mode,
        )

    @classmethod
    def occupancy(cls, parameters: SimulationParameters, config: Optional[UtspLpgConnectorConfig] = None) -> UtspLpgConnector:
        """Build an occupancy and prepare it in a store of its own, outside a run.

        Args:
            parameters: the run's parameters.
            config: the occupancy's configuration; CHR01 from the local generator when omitted.

        Returns:
            UtspLpgConnector: the occupancy.
        """
        occupancy: UtspLpgConnector = UtspLpgConnector(
            my_simulation_parameters=parameters, config=cls.config() if config is None else config
        )
        fft.prepare_components(occupancy)
        return occupancy

    @staticmethod
    def entries(occupancy: UtspLpgConnector) -> List[CacheEntry]:
        """Return the cache entry of every calcspec of an occupancy, in list order.

        Args:
            occupancy: the occupancy, its profile read.

        Returns:
            List[CacheEntry]: the entries.
        """
        store = LpgProfileStore(occupancy.my_simulation_parameters.cache_locations(), LocalPylpgSource(base_calculation_index=1))
        return [store.entry_of(calcspec) for calcspec in Runs.calcspecs(occupancy.my_simulation_parameters, occupancy.utsp_config)]

    @staticmethod
    def calcspecs(parameters: SimulationParameters, config: UtspLpgConnectorConfig) -> List[LpgCalcSpec]:
        """Return the calcspecs of an occupancy, numbered as the preparation phase numbers an occupancy alone, without reading its profile.

        Args:
            parameters: the run's parameters.
            config: the occupancy's configuration.

        Returns:
            List[LpgCalcSpec]: one calcspec per household.
        """
        return LpgCalcSpec.numbered(UtspLpgConnectorConfig.calcspecs_of_the_households(config, parameters))

    @staticmethod
    def series(occupancy: UtspLpgConnector) -> List[list]:
        """Return the five series an occupancy publishes, from its prepared run series, as lists of Python numbers.

        Args:
            occupancy: the occupancy, prepared.

        Returns:
            List[list]: electricity, device heat, warm water, body heat and residents, one value per timestep.
        """
        series = occupancy.prepared_series.result_for(occupancy.component_name, PreparedKind.HOUSEHOLD_RUN_SERIES)
        return [
            series.electricity_consumption_in_watt.tolist(),
            series.heating_by_devices_in_watt.tolist(),
            series.water_consumption_in_liter.tolist(),
            series.heating_by_residents_in_watt.tolist(),
            series.number_of_residents.tolist(),
        ]


def assert_bit_identical(actual: List[list], expected: List[list]) -> None:
    """Assert two sets of series are equal value by value, in their types and in the sign of their zeros.

    Args:
        actual: the series under test.
        expected: the reference series.
    """
    assert len(actual) == len(expected)
    for actual_series, expected_series in zip(actual, expected):
        assert actual_series == expected_series
        assert [type(value) for value in actual_series] == [type(value) for value in expected_series]
        assert [math.copysign(1.0, value) for value in actual_series] == [
            math.copysign(1.0, value) for value in expected_series
        ]


@pytest.mark.base
def test_one_generator_run_serves_a_week_a_year_and_a_900_s_year(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the generator running again for another window or timestep of a year it already computed.

    A 60 s week, a 60 s year and a 900 s year of CHR01 start the generator once: the first computes and caches the
    year, the other two read it. The year at 900 s read from the cache equals the shipped profile read directly,
    which is never cached, so the cached minutes are the files' minutes.
    """
    generator = FakeGenerator(tmp_path)
    generator.install(monkeypatch)

    Runs.occupancy(Runs.parameters(tmp_path, days=7, seconds_per_timestep=60))
    assert generator.runs == 1
    year_at_60_s = Runs.occupancy(Runs.parameters(tmp_path, days=365, seconds_per_timestep=60))
    year_at_900_s = Runs.occupancy(Runs.parameters(tmp_path, days=365, seconds_per_timestep=900))
    assert generator.runs == 1

    assert len(Runs.series(year_at_60_s)[0]) == 365 * 1440
    assert len(Runs.series(year_at_900_s)[0]) == 365 * 96
    shipped_year_at_900_s = Runs.occupancy(
        Runs.parameters(tmp_path / "shipped", days=365, seconds_per_timestep=900),
        Runs.config(LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE),
    )
    assert_bit_identical(Runs.series(year_at_900_s), Runs.series(shipped_year_at_900_s))


@pytest.mark.base
def test_a_profile_from_the_cache_gives_the_series_of_the_cold_run(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a cache that changes what it stored: a warm run of a window that differs from the cold one.

    A July week at 900 s is computed cold, then built again from the cache; the five series, the car report and the
    flexibility events are the same, value by value and type by type.
    """
    generator = FakeGenerator(tmp_path)
    generator.install(monkeypatch)
    parameters = Runs.parameters(tmp_path, days=7, seconds_per_timestep=900, start=datetime.datetime(2021, 7, 1))

    cold = Runs.occupancy(parameters)
    warm = Runs.occupancy(parameters)

    assert generator.runs == 1
    assert_bit_identical(Runs.series(warm), Runs.series(cold))
    assert warm.car_data_dict == cold.car_data_dict == {"car_states": [{}], "car_locations": [{}], "driving_distances": [{}]}
    assert warm.flexibility_data_dict == cold.flexibility_data_dict == {"flexibility": [{}]}


@pytest.mark.base
def test_the_calcspec_names_nothing_of_the_runs_window_timestep_or_threshold(tmp_path: pathlib.Path) -> None:
    """Catches a calcspec that names the run's window, timestep or part-load threshold, so each would run the generator."""
    config = Runs.config()
    week = Runs.parameters(tmp_path, days=7, seconds_per_timestep=60)
    others = [
        Runs.parameters(tmp_path, days=365, seconds_per_timestep=60),
        Runs.parameters(tmp_path, days=365, seconds_per_timestep=900),
        Runs.parameters(tmp_path, days=7, seconds_per_timestep=900, start=datetime.datetime(2021, 7, 1)),
        Runs.parameters(tmp_path, days=7, seconds_per_timestep=900, part_load_above_seconds=1200),
    ]

    [calcspec] = Runs.calcspecs(week, config)

    assert (calcspec.first_day, calcspec.last_day) == ("2021-01-01", "2022-01-01")
    for parameters in others:
        assert Runs.calcspecs(parameters, config) == [calcspec]


@pytest.mark.base
def test_the_calcspec_names_the_household_the_year_the_intensity_and_the_release_but_not_the_appliance_flag(
    tmp_path: pathlib.Path,
) -> None:
    """Catches one household's or one year's profile served for another, or the two appliance variants cached twice.

    The calcspec states the household, its energy intensity, the year's days, the seed and the LoadProfileGenerator
    release. Both electricity variants are in one entry, so the appliance flag is not part of it.
    """
    week = Runs.parameters(tmp_path, days=7, seconds_per_timestep=60)
    next_year = Runs.parameters(tmp_path, days=7, seconds_per_timestep=60, start=datetime.datetime(2022, 1, 1))
    config = Runs.config()
    [calcspec] = Runs.calcspecs(week, config)

    assert calcspec.household.name == "CHR01 Couple both at Work"
    assert calcspec.random_seed == LpgCalcSpec.FIRST_RANDOM_SEED
    assert calcspec.lpg_release == PylpgWorkspace.lpg_release()
    assert Runs.calcspecs(next_year, config)[0].first_day == "2022-01-01"
    for other_config in (
        Runs.config(household=Households.CHR02_Couple_30_64_age_with_work),
        dataclasses.replace(config, energy_intensity=EnergyIntensityType.EnergyIntensive),
    ):
        assert Runs.calcspecs(week, other_config) != [calcspec]
    assert Runs.calcspecs(week, dataclasses.replace(config, profile_with_washing_machine_and_dishwasher=False)) == [calcspec]


@pytest.mark.base
def test_a_mixed_list_seeds_every_household_upwards_equal_ones_too(tmp_path: pathlib.Path) -> None:
    """Catches a household of a list left unseeded, two households of a list given one seed, or one household skipped.

    In ``[A, B, B]`` the seeds are 1, 2 and 3 (D17), so the three calcspecs, and their cache entries, all differ. B alone
    has seed 1 and so shares no calcspec with the list's B households.
    """
    household_a = Households.CHR01_Couple_both_at_Work
    household_b = Households.CHR02_Couple_30_64_age_with_work
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)

    mixed = Runs.calcspecs(parameters, Runs.config(household=[household_a, household_b, household_b]))
    [single_b] = Runs.calcspecs(parameters, Runs.config(household=[household_b]))

    assert [calcspec.household.name for calcspec in mixed] == [household_a.Name, household_b.Name, household_b.Name]
    assert [calcspec.random_seed for calcspec in mixed] == [1, 2, 3]
    assert single_b.random_seed == 1 and single_b not in mixed
    assert len({LpgProfileStore.key_of(calcspec).digest for calcspec in mixed}) == 3


@pytest.mark.base
def test_a_duplicate_list_reaches_the_generator_with_the_seeds_one_two_three_and_caches_each_household(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches duplicates computed with one seed, or cached in one entry, or the numbering lost before the generator."""
    household = Households.CHR01_Couple_both_at_Work
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    generator = SeededFakeGenerator(tmp_path)
    generator.install(monkeypatch)

    occupancy = Runs.occupancy(parameters, Runs.config(household=[household, household, household]))

    assert generator.seeds == [1, 2, 3]
    assert [calcspec.random_seed for calcspec in Runs.calcspecs(parameters, occupancy.utsp_config)] == [1, 2, 3]
    assert len({entry.path for entry in Runs.entries(occupancy)}) == 3


@pytest.mark.base
def test_a_single_list_entry_and_a_pairs_first_household_share_one_entry_and_its_duplicate_has_its_own(tmp_path: pathlib.Path) -> None:
    """Catches a single household list and a pair's second duplicate sharing one entry, or equal requests kept apart.

    The single household and the pair's first are both CHR01 of 2021 with seed 1, so they are one calcspec; the pair's
    second has seed 2.
    """
    household = Households.CHR01_Couple_both_at_Work
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)

    [single] = Runs.calcspecs(parameters, Runs.config(household=[household]))
    pair = Runs.calcspecs(parameters, Runs.config(household=[household, household]))

    assert single == pair[0]
    assert pair[1] == dataclasses.replace(single, random_seed=2)
    assert LpgProfileStore.key_of(single).digest != LpgProfileStore.key_of(pair[1]).digest


@pytest.mark.base
def test_duplicate_profiles_differ_and_cold_warm_reruns_are_bit_identical_with_a_seeded_fake(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches duplicate profiles staying equal and a rerun changing because the seed did not reach the generator."""
    household = Households.CHR01_Couple_both_at_Work
    generator = SeededFakeGenerator(tmp_path)
    generator.install(monkeypatch)
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    config = Runs.config(household=[household, household])
    duplicate_seed = 2

    cold = Runs.occupancy(parameters, config)
    assert generator.seeds == [1, duplicate_seed]
    entries = Runs.entries(cold)
    assert len(entries) == 2
    profiles = [LpgProfileStore.read_entry(entry.path) for entry in entries]
    assert profiles[0].electricity_per_minute_in_kwh != profiles[1].electricity_per_minute_in_kwh
    duplicate_metadata = pathlib.Path(CacheEntryMetadata.metadata_filepath(entries[1].path)).read_text(encoding="utf-8")
    assert f'"random_seed":{duplicate_seed}' in duplicate_metadata

    warm = Runs.occupancy(parameters, config)
    assert generator.seeds == [1, duplicate_seed]
    assert_bit_identical(Runs.series(warm), Runs.series(cold))

    for entry in entries:
        os.remove(entry.path)
    cold_again = Runs.occupancy(parameters, config)
    assert generator.seeds == [1, duplicate_seed, 1, duplicate_seed]
    assert_bit_identical(Runs.series(cold_again), Runs.series(cold))


@pytest.mark.base
def test_each_entry_records_the_calcspec_that_produced_it(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an entry whose metadata names the configuration asked for instead of the household computed (Fault D, F5).

    Two households given as a list are requested and cached one by one, each under its own calcspec. Each entry's
    ``.meta`` file holds the key of its calcspec and hashes to the entry's name. An entry whose metadata no longer
    agrees is discarded and computed again.
    """
    generator = FakeGenerator(tmp_path)
    generator.install(monkeypatch)
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    config = Runs.config(household=[Households.CHR01_Couple_both_at_Work, Households.CHR01_Couple_both_at_Work])

    pair = Runs.occupancy(parameters, config)
    entries = Runs.entries(pair)

    assert generator.runs == 2
    for entry, calcspec in zip(entries, Runs.calcspecs(parameters, config)):
        assert entry.exists
        assert CacheEntryMetadata.describes(entry.path)
        recorded = pathlib.Path(CacheEntryMetadata.metadata_filepath(entry.path)).read_text(encoding="utf-8")
        assert recorded == LpgProfileStore.key_of(calcspec).material

    pathlib.Path(CacheEntryMetadata.metadata_filepath(entries[0].path)).write_text("another key", encoding="utf-8")
    Runs.occupancy(parameters, config)
    assert generator.runs == 3


@pytest.mark.base
def test_a_household_missing_from_the_cache_after_hits_is_counted_once(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a household whose cache entry is missing being served the profile of the household read before it as well.

    Issue #879: the occupancy decided whether to read the cache with one flag for the whole list of households, set
    before the loop over them and set to True on every hit. A household whose entry was missing after a hit then
    took both branches: it got the stale profile of the household before it and its own computed profile, and the
    run summed one household more than the building has apartments, without an error.

    A building of three apartments is computed once, so the cache holds an entry per apartment, and the entry of the
    apartment the occupancy reads last is deleted. The run after that reads two hits and then one miss, in this
    order. An interrupted run leaves the last entry missing, and so does this test. The run must compute only the
    missing apartment and give the series, the car data and the flexibility events of the complete cold run: 6
    residents in every minute, one entry per apartment.
    """
    generator = ApartmentGenerator()
    generator.install(monkeypatch)
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    apartments = [Households.CHR01_Couple_both_at_Work] * 3
    config = Runs.config(household=apartments)

    cold = Runs.occupancy(parameters, config)
    assert generator.requested_seeds == [1, 2, 3]
    assert Runs.series(cold)[4] == [6] * 2 * 1440
    os.remove(Runs.entries(cold)[-1].path)
    # Without a hit before the miss the test would pass with the defect present.
    assert [entry.exists for entry in Runs.entries(cold)] == [True, True, False]

    partial = Runs.occupancy(parameters, config)

    assert generator.requested_seeds == [1, 2, 3, 3]
    assert_bit_identical(Runs.series(partial), Runs.series(cold))
    seed_of_each_apartment = [{"seed": seed} for seed in (1, 2, 3)]
    assert partial.car_data_dict == {
        "car_states": seed_of_each_apartment,
        "car_locations": seed_of_each_apartment,
        "driving_distances": seed_of_each_apartment,
    }
    assert partial.flexibility_data_dict == {"flexibility": seed_of_each_apartment}
