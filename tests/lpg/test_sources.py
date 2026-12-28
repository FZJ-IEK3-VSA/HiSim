"""Tests for the sources of LoadProfileGenerator result files (hisim/lpg/sources.py): the shipped profile and the local pylpg."""

import contextlib
import dataclasses
import io
import json
import os
import pathlib
import types
from typing import Any, ClassVar, List, Optional, Union, cast

import pytest
from pylpg import lpg_execution
from pylpg.lpgdata import ChargingStationSets, HouseTypes, TransportationDeviceSets, TravelRouteSets
from pylpg.lpgpythonbindings import CalcOption

from hisim import utils
from hisim.components.lpg_household import LpgHouseholdConfig
from hisim.lpg.calcspec import LpgCalcSpec, LpgCatalogueReference
from hisim.lpg.household_result import LpgHouseholdResult
from hisim.lpg.result_files import LpgResultFileNames, LpgResultFiles, LpgResultReader
from hisim.lpg.sources import LocalPylpgSource, ShippedProfileSource
from hisim.lpg.store import LpgProfileStore
from hisim.lpg.workspace import PylpgWorkingDirectoryInUseError, PylpgWorkspace
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.step import FailedRequest
from tests.lpg.test_calcspec import chr01_calcspec
from tests.preparation.doubles import parameters_with_cache

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def with_mobility(calcspec: LpgCalcSpec, *, routes: bool, devices: bool, chargers: bool) -> LpgCalcSpec:
    """Return the calcspec with the mobility sets asked for: 10 km commuting, a bus and a car, charging at home.

    Args:
        calcspec: the calcspec without mobility.
        routes: whether the travel-route set is given.
        devices: whether the transportation-device set is given.
        chargers: whether the charging-station set is given.

    Returns:
        LpgCalcSpec: the calcspec with those sets.
    """
    return dataclasses.replace(
        calcspec,
        travel_route_set=LpgCatalogueReference.of(TravelRouteSets.Travel_Route_Set_for_10km_Commuting_Distance) if routes else None,
        transportation_device_set=LpgCatalogueReference.of(TransportationDeviceSets.Bus_and_one_30_km_h_Car) if devices else None,
        charging_station_set=LpgCatalogueReference.of(ChargingStationSets.Charging_At_Home_with_11_kW) if chargers else None,
    )


@pytest.mark.base
def test_the_shipped_profile_is_found_where_hisimpath_lists_its_files() -> None:
    """Catches a shipped profile read from other files than ``hisim.utils.HISIMPATH`` names, or one of them dropped."""
    shipped = utils.HISIMPATH["occupancy"]["CHR01 Couple both at Work"]

    files = ShippedProfileSource.result_files(ShippedProfileSource.DEFAULT_PROFILE_NAME, None)

    assert files.electricity == shipped["electricity_consumption"]
    assert files.electricity_without_flexible_appliances == shipped["electricity_consumption_without_washing_machine_and_dishwasher"]
    assert files.warm_water == shipped["water_consumption"]
    assert files.inner_device_heat_gains == shipped["heating_by_devices"]
    assert [files.high_activity, files.low_activity] == shipped["number_of_residents"]
    assert (files.flexibility_events, files.cars) == ("", ())
    assert all(os.path.isfile(path) for path in (files.electricity, files.electricity_without_flexible_appliances))


@pytest.mark.base
def test_an_external_profile_is_read_from_its_own_folder_or_from_the_folder_named_after_it(tmp_path: pathlib.Path) -> None:
    """Catches an external directory read without the profile's folder below it, or a profile folder read one level too deep."""
    profile_folder = tmp_path / "CHR01_Couple_both_at_Work"
    profile_folder.mkdir()
    (profile_folder / "SumProfiles.HH1.Electricity.csv").write_text("", encoding="utf-8")

    named = ShippedProfileSource.result_files("CHR01 Couple both at Work", str(profile_folder))
    assert named.electricity == str(profile_folder / "SumProfiles.HH1.Electricity.csv")
    assert named.electricity_without_flexible_appliances == str(profile_folder / "SumProfiles.NoFlex.HH1.Electricity.csv")

    parent_folder = tmp_path / "profiles"
    (parent_folder / "CHR02").mkdir(parents=True)
    (parent_folder / "CHR02" / "SumProfiles.HH1.Electricity.csv").write_text("", encoding="utf-8")
    below = ShippedProfileSource.result_files("CHR02", str(parent_folder))
    assert below.high_activity == str(parent_folder / "CHR02" / "BodilyActivityLevel.High.HH1.json")


@pytest.mark.base
def test_an_external_profile_folder_that_is_missing_or_empty_is_refused(tmp_path: pathlib.Path) -> None:
    """Catches an external profile that does not exist being read as files that fail later, without naming the folder."""
    with pytest.raises(ValueError, match="doesn´t exist"):
        ShippedProfileSource.result_files("CHR01", str(tmp_path / "nowhere"))
    (tmp_path / "CHR01").mkdir()
    with pytest.raises(ValueError, match="Something in name or path"):
        ShippedProfileSource.result_files("CHR01", str(tmp_path / "CHR01"))


@pytest.mark.base
def test_a_household_has_mobility_with_all_three_sets_and_none_without_any() -> None:
    """Catches trips computed for a household without mobility sets, or left out of one that has them."""
    assert with_mobility(chr01_calcspec(), routes=True, devices=True, chargers=True).has_mobility
    assert not chr01_calcspec().has_mobility


@pytest.mark.base
@pytest.mark.parametrize(
    ("routes", "devices", "chargers", "missing"),
    [
        (True, False, False, "transportation_device_set, charging_station_set"),
        (True, True, False, "charging_station_set"),
        (False, True, True, "travel_route_set"),
    ],
)
def test_a_household_with_some_of_the_mobility_sets_is_refused(routes: bool, devices: bool, chargers: bool, missing: str) -> None:
    """Catches a household that states a car but not where it charges being computed without any trips."""
    with pytest.raises(ValueError, match=f"but not {missing}\\."):
        with_mobility(chr01_calcspec(), routes=routes, devices=devices, chargers=chargers)


def request_json_of(calcspec: LpgCalcSpec) -> dict:
    """Return the request the local source builds for a calcspec, as the JSON it writes into ``calcspec.json``.

    The executor is a stand-in that has only what building the request reads: the calculation directory and pylpg's
    default settings.

    Args:
        calcspec: the household.

    Returns:
        dict: the request's JSON.
    """
    executor = types.SimpleNamespace(calculation_src_directory="/calculation")
    executor.make_default_lpg_settings = lambda year: lpg_execution.LPGExecutor.make_default_lpg_settings(executor, year)  # type: ignore[arg-type]
    with contextlib.redirect_stdout(io.StringIO()):
        request = LocalPylpgSource.request_of(executor, calcspec)  # type: ignore[arg-type]  # the stand-in has what is read
    request_json: dict = json.loads(cast(Any, request).to_json())
    return request_json


@pytest.mark.base
def test_the_request_states_the_calcspec_in_an_empty_house_at_one_minute() -> None:
    """Catches a request that drops the calcspec's seed, days, intensity or household, or asks for other outputs."""
    request = request_json_of(chr01_calcspec(random_seed=42))
    calculation = request["CalcSpec"]

    assert calculation["RandomSeed"] == 42
    assert (calculation["StartDate"], calculation["EndDate"]) == ("2021-01-01", "2022-01-01")
    assert calculation["EnergyIntensityType"] == "Random"
    assert calculation["ExternalTimeResolution"] == "0:01:00"
    assert calculation["EnableFlexibility"] is True
    assert calculation["CalcOptions"] == [option.value for option in LocalPylpgSource.CALC_OPTIONS]
    assert request["House"]["HouseTypeCode"] == HouseTypes.HT23_No_Infrastructure_at_all
    [household] = request["House"]["Households"]
    assert household["HouseholdNameSpec"]["HouseholdReference"] == {
        "Name": "CHR01 Couple both at Work",
        "Guid": {"StrVal": "516a33ab-79e1-4221-853b-967fc11cc85a"},
    }
    assert household["TravelRouteSet"] is None
    assert request_json_of(chr01_calcspec())["CalcSpec"]["RandomSeed"] == 0


@pytest.mark.base
def test_a_request_with_all_mobility_sets_enables_transportation_and_asks_for_the_vehicles_files() -> None:
    """Catches a household with mobility computed without its car files, or the sets left out of the request."""
    request = request_json_of(with_mobility(chr01_calcspec(), routes=True, devices=True, chargers=True))

    assert request["CalcSpec"]["EnableTransportation"] is True
    assert request["CalcSpec"]["CalcOptions"][-1] == CalcOption.TansportationDeviceJsons.value
    [household] = request["House"]["Households"]
    assert household["ChargingStationSet"]["Name"] == ChargingStationSets.Charging_At_Home_with_11_kW.Name


class DirectoriesOnDisk:
    """Stands in for the calculations of a batch: each claims its index and creates its working directory, as a real one does.

    The release is the real one, so the tests see which directories are on disk at each moment.
    """

    #: The base index of the batches.
    BASE_INDEX: ClassVar[int] = 3

    def __init__(self, cache_directory: pathlib.Path, failing_ordinal: Optional[int] = None) -> None:
        """Prepare a batch below a cache directory.

        Args:
            cache_directory: the cache directory.
            failing_ordinal: the household whose calculation dies after it created its directory, or ``None``.
        """
        #: What the calculation of that household raises.
        self.failure = RuntimeError("the generator died")
        self.cache_directory = cache_directory
        self.failing_ordinal = failing_ordinal
        self.source = LocalPylpgSource(base_calculation_index=self.BASE_INDEX)
        #: Per calculation started, the directories on disk just before it.
        self.on_disk_before_each_calculation: List[List[str]] = []

    @classmethod
    def name_of(cls, ordinal: int) -> str:
        """Return the name of the working directory of the household at a position of the batch."""
        return f"C{PylpgWorkspace.calculation_index(cls.BASE_INDEX, ordinal)}"

    def on_disk(self) -> List[str]:
        """Return the names of the working directories that exist."""
        root = PylpgWorkspace.work_root(str(self.cache_directory))
        return sorted(path.name for path in root.iterdir()) if root.is_dir() else []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace the calculation of every calcspec by this stand-in.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """

        def result_folder_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> str:
            """Claim the index, create its directory with a file in it, and die there if this household is to fail."""
            del calcspec
            self.on_disk_before_each_calculation.append(self.on_disk())
            directory = PylpgWorkspace.claim(calculation_index, PylpgWorkspace.work_root(cache_directory))
            source.claimed_calculation_indices.append(calculation_index)
            directory.mkdir(parents=True)
            (directory / "result.json").write_text("{}", encoding="utf-8")
            if self.failing_ordinal == len(self.on_disk_before_each_calculation) - 1:
                raise self.failure
            return str(directory)

        monkeypatch.setattr(LocalPylpgSource, "result_folder_of", result_folder_of)


@pytest.mark.base
def test_a_batch_holds_one_working_directory_at_a_time_and_leaves_none(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a directory kept after its files are read, deleted before they are, or shared by two calcspecs.

    A household with a car holds about 5 GB, so three kept at once fill a small disk.
    """
    batch = DirectoriesOnDisk(tmp_path)
    batch.install(monkeypatch)

    with batch.source.result_files_of([chr01_calcspec(seed) for seed in (1, 2, 3)], str(tmp_path)) as result_files:
        for ordinal, files in enumerate(result_files):
            assert isinstance(files, LpgResultFiles)
            assert batch.on_disk() == [batch.name_of(ordinal)]
            assert pathlib.Path(files.electricity).is_relative_to(PylpgWorkspace.work_root(str(tmp_path)) / batch.name_of(ordinal))

    assert batch.on_disk_before_each_calculation == [[], [], []]
    assert not batch.on_disk()
    assert not batch.source.claimed_calculation_indices


@pytest.mark.base
@pytest.mark.parametrize("failing_ordinal", [0, 1, 2])
def test_a_failed_calculation_is_answered_with_its_error_and_leaves_no_directory(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, failing_ordinal: int
) -> None:
    """Catches a failure that ends the batch or loses its exception, or whose directory stays while the next is computed."""
    batch = DirectoriesOnDisk(tmp_path, failing_ordinal)
    batch.install(monkeypatch)

    with batch.source.result_files_of([chr01_calcspec(seed) for seed in (1, 2, 3)], str(tmp_path)) as result_files:
        answers = list(result_files)

    work_root = PylpgWorkspace.work_root(str(tmp_path))
    expected: List[Union[LpgResultFiles, FailedRequest]] = [LpgResultFileNames.in_folder(str(work_root / batch.name_of(ordinal))) for ordinal in range(3)]
    expected[failing_ordinal] = FailedRequest("CHR01 Couple both at Work: RuntimeError: the generator died", batch.failure)
    assert answers == expected
    assert batch.on_disk_before_each_calculation == [[], [], []]
    assert not batch.on_disk()


@pytest.mark.base
def test_a_reader_that_fails_leaves_no_directory_while_its_exception_is_held(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the deletion left to the garbage collector, which waits as long as somebody holds the reader's exception."""
    batch = DirectoriesOnDisk(tmp_path)
    batch.install(monkeypatch)

    def unreadable(files: LpgResultFiles) -> LpgHouseholdResult:
        raise ValueError(f"{files.electricity} is cut off")

    monkeypatch.setattr(LpgResultReader, "household_result", unreadable)
    step = dataclasses.replace(
        LpgHouseholdConfig.PREPARATION_STEPS[0],
        produce_missing=lambda calcspecs, _parameters: LpgProfileStore(batch.source).results_of(calcspecs, str(tmp_path)),
    )

    with pytest.raises(ValueError, match="is cut off") as held:
        PreparedDiskCache.resolve(step, [chr01_calcspec(1), chr01_calcspec(2)], parameters_with_cache(tmp_path))

    assert held.value.__traceback__ is not None
    assert len(batch.on_disk_before_each_calculation) == 1, "no household is computed after the reader failed"
    assert not batch.on_disk()


@pytest.mark.base
def test_a_directory_another_run_holds_is_refused_and_not_deleted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the cleanup of a batch deleting a working directory it never claimed."""
    batch = DirectoriesOnDisk(tmp_path)
    batch.install(monkeypatch)
    of_another_run = PylpgWorkspace.work_root(str(tmp_path)) / batch.name_of(1)
    of_another_run.mkdir(parents=True)

    with batch.source.result_files_of([chr01_calcspec(1), chr01_calcspec(2)], str(tmp_path)) as result_files:
        _computed, refused = list(result_files)

    assert isinstance(refused, FailedRequest)
    assert isinstance(refused.error, PylpgWorkingDirectoryInUseError)
    assert batch.on_disk() == [batch.name_of(1)]
