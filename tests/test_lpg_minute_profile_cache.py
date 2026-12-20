"""Tests for the occupancy's cache of the LoadProfileGenerator's minute profile (hisim-caching-hi1.10).

The occupancy caches what the LoadProfileGenerator computed for a household -- its whole requested year, one value per
wall-clock minute -- and cuts every run's window and timestep from it when it reads it. The generator therefore runs
once per household configuration and year, not once per window and resolution: each run used to cache its own
windowed and averaged series under a key naming the run's start, end and timestep, and every new window ran the
generator for the whole year again. These tests pin that the generator runs once, that a profile served from the cache
gives the same series as one just computed, what the key names and what it does not, that the entry's metadata
names the configuration that produced it, and that a run finding only some of its households in the cache counts each
household once.

The local generator is replaced by :class:`FakeGenerator`, which serves the shipped CHR01 profile as its result files,
or the whole profile source by :class:`ApartmentGenerator`, which gives every request a profile of its own.
"""

import dataclasses
import datetime
import json
import math
import os
import pathlib
import subprocess
import sys
from typing import ClassVar, List, Optional

import pytest
from utspclient.helpers.lpgdata import Households
from utspclient.helpers.lpgpythonbindings import JsonReference

from hisim import utils
from hisim.caching import CacheEntryMetadata
from hisim.components.loadprofilegenerator_utsp_connector import (
    LpgDataAcquisitionMode,
    LpgMinuteProfile,
    UtspLpgConnector,
    UtspLpgConnectorConfig,
)
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

#: Independent SHA-256 seed literals (first four digest bytes, masked to 0x7FFFFFFF) for pinned guids.
PINNED_SEED_OF_GUID_1 = 1803989619
PINNED_SEED_OF_GUID_2 = 1416846906
PINNED_SEED_OF_GUID_A = 722708702
PINNED_SEED_OF_GUID_B = 869145478
PINNED_SEED_OF_SHARED_1 = 127684283
PINNED_SEED_OF_SHARED_2 = 655910220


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
            self.SHIPPED["water_consumption"],
            self.SHIPPED["heating_by_devices"],
        ]:
            (results / os.path.basename(shipped_file)).symlink_to(shipped_file)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make every occupancy run this fake instead of the local LoadProfileGenerator.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """

        def execute(
            connector: UtspLpgConnector, calculation_index: int, household: JsonReference, random_seed: Optional[int] = None
        ) -> str:
            """Count one run of the generator and return the result folder it would have written."""
            del connector, calculation_index, household, random_seed
            self.runs += 1
            return str(self.result_folder)

        monkeypatch.setattr(UtspLpgConnector, "execute_local_lpg_single_household", execute)


class ApartmentGenerator:
    """Stands in for the whole profile source: gives every request a constant profile of its own and records the requests.

    The profile of the request with guid ``g`` has ``g`` residents awake in every minute, ``g`` W of electricity and
    ``g`` l of warm water per minute, and its guid in its car and flexibility data. A building of three apartments of
    one household type requests the guids 3, 2 and 1, so its sum is 6 residents and 6 W in every minute, and an
    apartment counted twice or served another apartment's profile shows in the sum and in the car data.
    """

    #: The minutes of each profile: three days, which cover the two-day runs of the tests from 1 January 2021.
    MINUTES_PER_PROFILE: ClassVar[int] = 3 * 24 * 60
    #: The electricity of one profile unit, in kWh per minute: 1 W for one minute.
    ELECTRICITY_PER_GUID_UNIT_IN_KWH: ClassVar[float] = 1 / 60_000

    def __init__(self) -> None:
        """Start with no request made."""
        self.requested_guids: List[str] = []

    @classmethod
    def profile_of(cls, guid: str) -> LpgMinuteProfile:
        """Return the profile the generator gives the request with ``guid``; its values are described on the class.

        Args:
            guid: the request's guid, a whole number as a string.

        Returns:
            LpgMinuteProfile: the request's profile, from 1 January 2021 00:00 on the wall clock.
        """
        units = int(guid)
        return LpgMinuteProfile(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=[float(units)] * cls.MINUTES_PER_PROFILE,
            persons_at_low_activity=[0.0] * cls.MINUTES_PER_PROFILE,
            electricity_per_minute_in_kwh=[units * cls.ELECTRICITY_PER_GUID_UNIT_IN_KWH] * cls.MINUTES_PER_PROFILE,
            warm_water_per_minute_in_liter=[float(units)] * cls.MINUTES_PER_PROFILE,
            inner_device_heat_gains_per_minute_in_kwh=[0.0] * cls.MINUTES_PER_PROFILE,
            flexibility={"guid": guid},
            car_states={"guid": guid},
            car_locations={"guid": guid},
            driving_distances={"guid": guid},
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make every occupancy that misses its cache take its profiles from this generator.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """

        def minute_profiles_from_the_generator(connector: UtspLpgConnector, household_config: UtspLpgConnectorConfig) -> List[LpgMinuteProfile]:
            """Record the request's guid and return its one profile."""
            del connector
            self.requested_guids.append(household_config.guid)
            return [self.profile_of(household_config.guid)]

        monkeypatch.setattr(UtspLpgConnector, "minute_profiles_from_the_generator", minute_profiles_from_the_generator)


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
        self.seeds: List[Optional[int]] = []

    @classmethod
    def result_folder_for(cls, directory: pathlib.Path, random_seed: Optional[int]) -> pathlib.Path:
        """Write and return the result folder of a request with ``random_seed``.

        Args:
            directory: the root below which the result folder is written.
            random_seed: the seed the connector passed, or ``None`` for the generator default.

        Returns:
            pathlib.Path: the result folder the connector reads.
        """
        folder = directory / f"generator_{'default' if random_seed is None else random_seed}"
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
        marker = 0 if random_seed is None else random_seed
        electricity_per_minute_in_kwh = (marker % 997 + 1) * 1e-6
        warm_water_per_minute_in_liter = float(marker % 100 + 1)
        heat_per_minute_in_kwh = (marker % 89 + 1) * 1e-8
        for filename, column, value in (
            ("SumProfiles.HH1.Electricity.csv", "Sum [kWh]", electricity_per_minute_in_kwh),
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

        def execute(
            connector: UtspLpgConnector, calculation_index: int, household: JsonReference, random_seed: Optional[int] = None
        ) -> str:
            """Record the random seed, write its result folder and return its path."""
            del connector, calculation_index, household
            self.seeds.append(random_seed)
            return str(self.result_folder_for(self.directory, random_seed))

        monkeypatch.setattr(UtspLpgConnector, "execute_local_lpg_single_household", execute)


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
        """Build an occupancy and read its series outside a run (:meth:`UtspLpgConnector.build`).

        Args:
            parameters: the run's parameters.
            config: the occupancy's configuration; CHR01 from the local generator when omitted.

        Returns:
            UtspLpgConnector: the occupancy.
        """
        occupancy: UtspLpgConnector = UtspLpgConnector(
            my_simulation_parameters=parameters, config=cls.config() if config is None else config
        )
        occupancy.build(None)
        return occupancy

    @staticmethod
    def series(occupancy: UtspLpgConnector) -> List[list]:
        """Return the five series an occupancy publishes.

        Args:
            occupancy: the occupancy.

        Returns:
            List[list]: electricity, device heat, warm water, body heat and residents, one value per timestep.
        """
        return [
            occupancy.electricity_consumption,
            occupancy.heating_by_devices,
            occupancy.water_consumption,
            occupancy.heating_by_residents,
            occupancy.number_of_residents,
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

    assert len(year_at_60_s.electricity_consumption) == 365 * 1440
    assert len(year_at_900_s.electricity_consumption) == 365 * 96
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
def test_the_key_names_nothing_of_the_runs_window_timestep_or_threshold(tmp_path: pathlib.Path) -> None:
    """Catches a key that names the run's window, timestep or part-load threshold, so each would run the generator."""
    config = Runs.config()
    week = Runs.parameters(tmp_path, days=7, seconds_per_timestep=60)
    others = [
        Runs.parameters(tmp_path, days=365, seconds_per_timestep=60),
        Runs.parameters(tmp_path, days=365, seconds_per_timestep=900),
        Runs.parameters(tmp_path, days=7, seconds_per_timestep=900, start=datetime.datetime(2021, 7, 1)),
        Runs.parameters(tmp_path, days=7, seconds_per_timestep=900, part_load_above_seconds=1200),
    ]

    material = UtspLpgConnector.minute_profile_key_material(config, week)

    assert material.startswith(config.cache_key_view().to_json())
    assert material.endswith(":lpg_minute_profiles:version=2:lpg_request=2021-01-01..2022-01-01")
    for parameters in others:
        assert UtspLpgConnector.minute_profile_key_material(config, parameters) == material


@pytest.mark.base
def test_the_key_names_the_household_the_mode_the_guid_and_the_year(tmp_path: pathlib.Path) -> None:
    """Catches one household's or one year's profile served for another."""
    week = Runs.parameters(tmp_path, days=7, seconds_per_timestep=60)
    next_year = Runs.parameters(tmp_path, days=7, seconds_per_timestep=60, start=datetime.datetime(2022, 1, 1))
    config = Runs.config()
    material = UtspLpgConnector.minute_profile_key_material(config, week)

    assert UtspLpgConnector.minute_profile_key_material(config, next_year) != material
    for other_config in (
        Runs.config(household=Households.CHR02_Couple_30_64_age_with_work),
        Runs.config(LpgDataAcquisitionMode.USE_UTSP),
        dataclasses.replace(config, guid="2"),
        dataclasses.replace(config, profile_with_washing_machine_and_dishwasher=False),
    ):
        assert UtspLpgConnector.minute_profile_key_material(other_config, week) != material


@pytest.mark.base
def test_seed_of_is_stable_across_processes_in_range_and_guid_dependent() -> None:
    """Catches a seed built from Python's salted hash, outside pylpg's range, or independent of the guid."""
    guids = ["1", "2", "guid-a", "guid-b"]
    seeds = [UtspLpgConnector.seed_of(guid) for guid in guids]

    assert seeds == [
        PINNED_SEED_OF_GUID_1,
        PINNED_SEED_OF_GUID_2,
        PINNED_SEED_OF_GUID_A,
        PINNED_SEED_OF_GUID_B,
    ]
    assert all(isinstance(seed, int) and 0 <= seed < 2**31 for seed in seeds)
    assert len(set(seeds)) == len(guids)

    code = "from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnector; print(UtspLpgConnector.seed_of('1'))"
    outputs = []
    for hash_seed in ("1", "12345"):
        environment = dict(os.environ)
        environment["PYTHONHASHSEED"] = hash_seed
        completed = subprocess.run(
            [sys.executable, "-c", code], check=True, capture_output=True, text=True, env=environment
        )
        outputs.append(int(completed.stdout.strip()))
    assert outputs == [PINNED_SEED_OF_GUID_1, PINNED_SEED_OF_GUID_1]


@pytest.mark.base
def test_local_lpg_random_seeds_keep_the_first_occurrence_and_distinguish_duplicates() -> None:
    """Catches a seed applied to the first occurrence, a repeated seed for a duplicate, or a silent length mismatch."""
    household = Households.CHR01_Couple_both_at_Work

    assert UtspLpgConnector.local_lpg_random_seeds_of_households([household], ["1"]) == [None]
    assert UtspLpgConnector.local_lpg_random_seeds_of_households(
        [household, household, household], ["3", "2", "1"]
    ) == [None, PINNED_SEED_OF_GUID_2, PINNED_SEED_OF_GUID_1]
    explicit = UtspLpgConnector.local_lpg_random_seeds_of_households(
        [household, household, household], ["shared", "shared", "shared"]
    )
    assert explicit == [
        None,
        PINNED_SEED_OF_SHARED_1,
        PINNED_SEED_OF_SHARED_2,
    ]
    assert explicit[1] is not None and explicit[2] is not None and explicit[1] != explicit[2]
    with pytest.raises(ValueError, match="Expected one guid per household"):
        UtspLpgConnector.local_lpg_random_seeds_of_households([household, household], ["1"])


@pytest.mark.base
def test_local_lpg_random_seeds_keep_each_household_types_first_occurrence(tmp_path: pathlib.Path) -> None:
    """Catches a global first-occurrence rule seeding the first occurrence of every later household type.

    In ``[A, B, B]`` both A's and the first B keep the generator default seed; only the second B is seeded.
    The mixed list's first B also keeps the unseeded single-household cache key for its guid, while the
    duplicate B gets the seed suffix.
    """
    household_a = Households.CHR01_Couple_both_at_Work
    household_b = Households.CHR02_Couple_30_64_age_with_work

    seeds = UtspLpgConnector.local_lpg_random_seeds_of_households(
        [household_a, household_b, household_b], ["1", "2", "1"]
    )
    assert seeds == [None, None, PINNED_SEED_OF_GUID_1]

    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    mixed = UtspLpgConnector(
        my_simulation_parameters=parameters,
        config=Runs.config(household=[household_a, household_b, household_b]),
    )
    mixed_entries, mixed_configs = mixed.minute_profile_cache_entries_of_households()
    single_b = UtspLpgConnector(
        my_simulation_parameters=parameters, config=Runs.config(household=[household_b])
    )
    _single_b_entries, single_b_configs = single_b.minute_profile_cache_entries_of_households()

    assert [config.guid for config in mixed_configs] == ["1", "2", "1"]
    assert [config.household for config in mixed_configs] == [household_a, household_b, household_b]
    assert [getattr(config, "_local_lpg_random_seed", None) for config in mixed_configs] == seeds
    assert [config.guid for config in single_b_configs] == ["1"]

    def old_key_material(household_config: UtspLpgConnectorConfig) -> str:
        """Return the key material without a seed suffix, as main computed it."""
        return (
            household_config.cache_key_view().to_json()
            + f":{UtspLpgConnector.MINUTE_PROFILE_CACHE_CONTENT}:version={UtspLpgConnector.MINUTE_PROFILE_CACHE_VERSION}:lpg_request="
            + "..".join(UtspLpgConnector.lpg_request_days(parameters))
        )

    first_b_material = UtspLpgConnector.minute_profile_key_material(mixed_configs[1], parameters)
    duplicate_b_material = UtspLpgConnector.minute_profile_key_material(mixed_configs[2], parameters)
    single_b_config_with_first_b_guid = dataclasses.replace(single_b_configs[0], guid=mixed_configs[1].guid)
    assert first_b_material == old_key_material(mixed_configs[1])
    assert first_b_material == UtspLpgConnector.minute_profile_key_material(single_b_config_with_first_b_guid, parameters)
    assert "local_lpg_random_seed" not in first_b_material
    assert duplicate_b_material == old_key_material(mixed_configs[2]) + f":local_lpg_random_seed={PINNED_SEED_OF_GUID_1}"
    assert mixed_entries[1].path != mixed_entries[2].path


@pytest.mark.base
def test_local_profile_seeds_must_align_with_households() -> None:
    """Catches a caller passing a seed list of the wrong length, which would shift or drop seeds silently."""
    occupancy = UtspLpgConnector.__new__(UtspLpgConnector)
    household = Households.CHR01_Couple_both_at_Work

    with pytest.raises(ValueError, match="Expected 1 random seed for one household"):
        # The installed local duplicate-seeding wrapper adds the random_seeds parameter at class creation.
        occupancy.get_profiles_from_local_lpg(household, random_seeds=[None, None])  # pylint: disable=unexpected-keyword-arg
    with pytest.raises(ValueError, match="Expected one random seed per household"):
        occupancy.get_profiles_from_local_lpg([household, household], random_seeds=[None])  # pylint: disable=unexpected-keyword-arg


@pytest.mark.base
def test_direct_local_lpg_calls_refuse_unseeded_duplicates() -> None:
    """Catches direct public calls silently giving duplicated households the same default seed."""
    occupancy = UtspLpgConnector.__new__(UtspLpgConnector)
    household = Households.CHR01_Couple_both_at_Work

    with pytest.raises(ValueError, match="duplicated household types needs explicit random_seeds"):
        occupancy.get_profiles_from_local_lpg([household, household])
    with pytest.raises(ValueError, match="duplicated household types needs explicit random_seeds"):
        occupancy.calculate_multiple_lpg_request([household, household])


@pytest.mark.base
def test_duplicate_seeding_installer_refuses_a_moved_or_renamed_connector() -> None:
    """Catches the installer silently no-oping if the protected connector's module or class is renamed."""
    from hisim.config import lpg_duplicate_seeding

    moved_connector = type("UtspLpgConnector", (), {"__module__": "hisim.components.somewhere_else"})
    with pytest.raises(RuntimeError, match="Local-LPG duplicate seeding expected"):
        lpg_duplicate_seeding.install_local_lpg_duplicate_seeding(moved_connector)


@pytest.mark.base
def test_a_duplicate_list_keeps_the_first_default_seed_and_seeds_later_duplicates(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches local duplicates all receiving the generator default seed instead of one seed from their guid."""
    household = Households.CHR01_Couple_both_at_Work
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    generator = SeededFakeGenerator(tmp_path)
    generator.install(monkeypatch)

    occupancy = Runs.occupancy(parameters, Runs.config(household=[household, household]))

    assert generator.seeds == [None, PINNED_SEED_OF_GUID_1]
    configs = occupancy.minute_profile_cache_entries_of_households()[1]
    assert [config.guid for config in configs] == ["2", "1"]
    assert [getattr(config, "_local_lpg_random_seed", None) for config in configs] == [
        None,
        PINNED_SEED_OF_GUID_1,
    ]


@pytest.mark.base
def test_an_explicit_guid_list_seeds_its_duplicates_distinctly_and_keys_them(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches an explicit-guid list request computing every duplicate with the same seed or omitting seeds from its key."""
    household = Households.CHR01_Couple_both_at_Work
    households = [household, household, household]
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    config = dataclasses.replace(Runs.config(household=households), guid="shared")
    expected_seeds = [None, PINNED_SEED_OF_SHARED_1, PINNED_SEED_OF_SHARED_2]

    material = UtspLpgConnector.minute_profile_key_material(config, parameters)
    assert material.endswith(":local_lpg_random_seeds=" + ",".join(str(seed) for seed in expected_seeds))
    assert all(str(seed) in material for seed in expected_seeds[1:])
    assert not hasattr(config, "_local_lpg_random_seed")

    generator = SeededFakeGenerator(tmp_path)
    generator.install(monkeypatch)
    occupancy = Runs.occupancy(parameters, config)

    assert generator.seeds == expected_seeds
    assert len(occupancy.minute_profile_cache_entries) == 1


@pytest.mark.base
def test_the_seed_separates_a_single_list_entry_from_a_pair_duplicate_in_the_cache_key(tmp_path: pathlib.Path) -> None:
    """Catches a single household list and a pair's second duplicate sharing one guid '1' and one cache entry."""
    household = Households.CHR01_Couple_both_at_Work
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    single = UtspLpgConnector(my_simulation_parameters=parameters, config=Runs.config(household=[household]))
    pair = UtspLpgConnector(my_simulation_parameters=parameters, config=Runs.config(household=[household, household]))

    single_entries, single_configs = single.minute_profile_cache_entries_of_households()
    pair_entries, pair_configs = pair.minute_profile_cache_entries_of_households()

    assert [config.guid for config in single_configs] == ["1"]
    assert [config.guid for config in pair_configs] == ["2", "1"]

    def old_key_material(household_config: UtspLpgConnectorConfig) -> str:
        """Return the key material without a seed suffix, as main computed it."""
        return (
            household_config.cache_key_view().to_json()
            + f":{UtspLpgConnector.MINUTE_PROFILE_CACHE_CONTENT}:version={UtspLpgConnector.MINUTE_PROFILE_CACHE_VERSION}:lpg_request="
            + "..".join(UtspLpgConnector.lpg_request_days(parameters))
        )

    material_single = UtspLpgConnector.minute_profile_key_material(single_configs[0], parameters)
    material_pair_first = UtspLpgConnector.minute_profile_key_material(pair_configs[0], parameters)
    material_pair_duplicate = UtspLpgConnector.minute_profile_key_material(pair_configs[1], parameters)
    duplicate_seed = PINNED_SEED_OF_GUID_1

    assert material_single == old_key_material(single_configs[0])
    assert material_pair_first == old_key_material(pair_configs[0])
    assert "local_lpg_random_seed" not in material_single
    assert "local_lpg_random_seed" not in material_pair_first
    assert material_pair_duplicate == old_key_material(pair_configs[1]) + f":local_lpg_random_seed={duplicate_seed}"
    assert material_single != material_pair_duplicate
    assert single_entries[0].path != pair_entries[1].path
    assert not hasattr(single.utsp_config, "_local_lpg_random_seed")
    assert not hasattr(pair.utsp_config, "_local_lpg_random_seed")
    assert "_local_lpg_random_seed" not in pair_configs[1].to_json()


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
    duplicate_seed = PINNED_SEED_OF_GUID_1

    cold = Runs.occupancy(parameters, config)
    assert generator.seeds == [None, duplicate_seed]
    entries = cold.minute_profile_cache_entries
    assert len(entries) == 2
    profiles = [UtspLpgConnector.read_cached_minute_profiles(entry.path)[0] for entry in entries]
    assert profiles[0].electricity_per_minute_in_kwh != profiles[1].electricity_per_minute_in_kwh
    duplicate_metadata = pathlib.Path(CacheEntryMetadata.metadata_filepath(entries[1].path)).read_text(encoding="utf-8")
    assert f":local_lpg_random_seed={duplicate_seed}" in duplicate_metadata

    warm = Runs.occupancy(parameters, config)
    assert generator.seeds == [None, duplicate_seed]
    assert_bit_identical(Runs.series(warm), Runs.series(cold))

    for entry in entries:
        os.remove(entry.path)
    cold_again = Runs.occupancy(parameters, config)
    assert generator.seeds == [None, duplicate_seed, None, duplicate_seed]
    assert_bit_identical(Runs.series(cold_again), Runs.series(cold))


@pytest.mark.base
def test_raising_the_version_drops_every_entry_cached_before(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a version that is not part of the key, so raising it would leave the old entries in use.

    A week is computed and cached under the current version; with the version raised by one, the same week misses the
    cache and runs the generator again.
    """
    generator = FakeGenerator(tmp_path)
    generator.install(monkeypatch)
    parameters = Runs.parameters(tmp_path, days=7, seconds_per_timestep=60)
    Runs.occupancy(parameters)

    monkeypatch.setattr(UtspLpgConnector, "MINUTE_PROFILE_CACHE_VERSION", UtspLpgConnector.MINUTE_PROFILE_CACHE_VERSION + 1)
    Runs.occupancy(parameters)

    assert generator.runs == 2


@pytest.mark.base
def test_each_entry_records_the_configuration_that_produced_it(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an entry whose metadata names the configuration asked for instead of the one computed (Fault D, F5).

    Two households given as a list are requested and cached one by one, each under a guid of its own. Each entry's
    ``.meta`` file holds the key material of the household's own configuration and hashes to the entry's name. An
    entry whose metadata no longer agrees is discarded and computed again.
    """
    generator = FakeGenerator(tmp_path)
    generator.install(monkeypatch)
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    config = Runs.config(household=[Households.CHR01_Couple_both_at_Work, Households.CHR01_Couple_both_at_Work])

    pair = Runs.occupancy(parameters, config)
    entries, household_configs = pair.minute_profile_cache_entries_of_households()

    assert generator.runs == 2
    assert [household_config.guid for household_config in household_configs] == ["2", "1"]
    for entry, household_config in zip(entries, household_configs):
        assert entry.exists
        assert CacheEntryMetadata.describes(entry.path)
        recorded = pathlib.Path(CacheEntryMetadata.metadata_filepath(entry.path)).read_text(encoding="utf-8")
        assert recorded == UtspLpgConnector.minute_profile_key_material(household_config, parameters)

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
    order. The guids of duplicated households descend, 3, 2, 1, so a cache filled by growing buildings misses the
    first entry it reads, before any hit; an interrupted run leaves the last one missing, and so does this test. The
    run must compute only the missing apartment and give the series, the car data and the flexibility events of the
    complete cold run: 6 residents in every minute, one entry per apartment.
    """
    generator = ApartmentGenerator()
    generator.install(monkeypatch)
    parameters = Runs.parameters(tmp_path, days=2, seconds_per_timestep=60)
    apartments = [Households.CHR01_Couple_both_at_Work] * 3
    config = Runs.config(household=apartments)

    cold = Runs.occupancy(parameters, config)
    assert generator.requested_guids == ["3", "2", "1"]
    assert cold.number_of_residents == [6] * 2 * 1440
    os.remove(cold.minute_profile_cache_entries[-1].path)

    partial = Runs.occupancy(parameters, config)

    # Without a hit before the miss the test would pass with the defect present.
    assert [entry.exists for entry in partial.minute_profile_cache_entries] == [True, True, False]
    assert generator.requested_guids == ["3", "2", "1", "1"]
    assert_bit_identical(Runs.series(partial), Runs.series(cold))
    guid_of_each_apartment = [{"guid": guid} for guid in ("3", "2", "1")]
    assert partial.car_data_dict == {
        "car_states": guid_of_each_apartment,
        "car_locations": guid_of_each_apartment,
        "driving_distances": guid_of_each_apartment,
    }
    assert partial.flexibility_data_dict == {"flexibility": guid_of_each_apartment}


@pytest.mark.base
def test_a_profile_written_to_the_cache_reads_back_bit_for_bit(tmp_path: pathlib.Path) -> None:
    """Catches a cache format that changes a value it stores: a last bit, a sign of zero, an int, a nested car value."""
    profile = LpgMinuteProfile(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[2.0, 1.0, 0.0],
        persons_at_low_activity=[0.0, 1.0, 2.0],
        electricity_per_minute_in_kwh=[0.1 + 0.2, 1e-17, 0.0014992736178730055],
        warm_water_per_minute_in_liter=[0, 3, -0.0],
        inner_device_heat_gains_per_minute_in_kwh=[1 / 3, 2 / 3, 5e-324],
        flexibility={},
        car_states={"Values": ["Parked", "Driving"], "StartTime": "2021-01-01T00:00:00"},
        car_locations={"Values": [1.5, 2.0], "HouseKey": {"HouseholdName": "CHR01"}},
        driving_distances={"Values": [0.0, 12.25]},
    )
    entry = utils.get_cache_entry("Occupancy", "a key", Runs.parameters(tmp_path, 1, 60), str(tmp_path / "cache"))

    UtspLpgConnector.write_minute_profiles(entry, [profile, profile])
    read_back = UtspLpgConnector.read_cached_minute_profiles(entry.path)

    assert read_back == [profile, profile]
    assert [type(value) for value in read_back[0].warm_water_per_minute_in_liter] == [int, int, float]
    assert math.copysign(1.0, read_back[0].warm_water_per_minute_in_liter[2]) == -1.0
    assert CacheEntryMetadata.describes(entry.path)


@pytest.mark.base
def test_an_entry_of_another_layout_is_refused(tmp_path: pathlib.Path) -> None:
    """Catches an entry with other fields being read as a profile with some series missing."""
    entry_path = tmp_path / "entry.cache"
    entry_path.write_text(json.dumps([{"start_time": "2021-01-01T00:00:00", "data": "a,b"}]), encoding="utf-8")

    with pytest.raises(TypeError):
        UtspLpgConnector.read_cached_minute_profiles(str(entry_path))


@pytest.mark.base
def test_the_minute_values_are_residents_body_heat_and_powers_in_watt() -> None:
    """Catches a wrong body heat per person, a lost factor of 1000 * 60, or series of different lengths.

    Two persons at a high and one at a low activity level give 3 residents and 2 * 150 + 100 = 400 W; 0.001 kWh in
    a minute is 60 W. The rows end with the shortest series, here the warm water's two minutes.
    """
    profile = LpgMinuteProfile(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[2.0, 0.0, 1.0],
        persons_at_low_activity=[1.0, 2.0, 0.0],
        electricity_per_minute_in_kwh=[0.001, 0.0, 0.002],
        warm_water_per_minute_in_liter=[0.5, 0.0],
        inner_device_heat_gains_per_minute_in_kwh=[0.0005, 0.0, 0.0],
        flexibility={},
        car_states={},
        car_locations={},
        driving_distances={},
    )

    minute_values = UtspLpgConnector.minute_values_of(profile)

    assert minute_values["number_of_residents"].tolist() == [3.0, 2.0]
    assert minute_values["heating_by_residents"].tolist() == [400.0, 200.0]
    assert minute_values["electricity_consumption"].tolist() == pytest.approx([60.0, 0.0])
    assert minute_values["water_consumption"].tolist() == [0.5, 0.0]
    assert minute_values["inner_device_heat_gains"].tolist() == pytest.approx([30.0, 0.0])


@pytest.mark.base
def test_a_households_files_have_one_start() -> None:
    """Catches activity files of different starts read as one household, one of them shifted against the other."""
    occupancy = UtspLpgConnector.__new__(UtspLpgConnector)
    occupancy.component_name = "Occupancy"

    assert occupancy.common_start_time([{"StartTime": "2021-01-01T00:00:00"}] * 2) == "2021-01-01T00:00:00"
    with pytest.raises(ValueError, match="state different starts"):
        occupancy.common_start_time([{"StartTime": "2021-01-01T00:00:00"}, {"StartTime": "2021-01-02T00:00:00"}])


@pytest.mark.base
def test_the_request_asks_for_the_generators_one_minute_files_at_any_timestep() -> None:
    """Catches a request that follows the run's timestep and has the generator write files nobody reads.

    The occupancy reads only the one-minute files and averages them itself, so the request of a 900 s run is the
    one of a 60 s run: an external resolution of one minute.
    """
    occupancy = UtspLpgConnector.__new__(UtspLpgConnector)
    occupancy.utsp_config = Runs.config(LpgDataAcquisitionMode.USE_UTSP)

    request = occupancy.prepare_lpg_simulation_config_for_utsp_request("2021-01-01", "2022-01-01", Households.CHR01_Couple_both_at_Work)

    assert request.CalcSpec is not None
    assert request.CalcSpec.ExternalTimeResolution == "0:01:00" == UtspLpgConnector.LPG_EXTERNAL_TIME_RESOLUTION
