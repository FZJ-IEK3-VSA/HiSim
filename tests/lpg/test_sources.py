"""Tests for the sources of LoadProfileGenerator result files (hisim/lpg/sources.py): the shipped profile and the local pylpg."""

import contextlib
import dataclasses
import io
import json
import os
import pathlib
import types
from typing import Any, List, cast

import pytest
from pylpg import lpg_execution
from pylpg.lpgdata import ChargingStationSets, HouseTypes, TransportationDeviceSets, TravelRouteSets
from pylpg.lpgpythonbindings import CalcOption

from hisim import utils
from hisim.lpg.calcspec import LpgCalcSpec, LpgCatalogueReference
from hisim.lpg.result_files import LpgResultFileNames, LpgResultFiles
from hisim.lpg.sources import LocalPylpgSource, ShippedProfileSource
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.step import FailedRequest
from tests.lpg.test_calcspec import chr01_calcspec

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
    assert (files.flexibility, files.car_states, files.car_locations, files.driving_distances) == ("", "", "", "")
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


@pytest.mark.base
def test_a_batch_computes_each_calcspec_in_a_directory_of_its_own_and_releases_them_all(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches two calcspecs of one batch computed in one directory, or a directory left behind after the batch is read."""
    computed: List[int] = []
    released: List[List[int]] = []

    def result_folder_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> str:
        """Claim the index as a calculation does and return a folder named after it."""
        del calcspec, cache_directory
        source.claimed_calculation_indices.append(calculation_index)
        computed.append(calculation_index)
        return str(tmp_path / f"C{calculation_index}")

    monkeypatch.setattr(LocalPylpgSource, "result_folder_of", result_folder_of)
    monkeypatch.setattr(PylpgWorkspace, "release", classmethod(lambda cls, indices, root: released.append(list(indices))))
    source = LocalPylpgSource(base_calculation_index=3)

    with source.result_files_of([chr01_calcspec(), chr01_calcspec(random_seed=1)], str(tmp_path)) as files:
        electricity_files = [entry.electricity for entry in files if isinstance(entry, LpgResultFiles)]
        assert electricity_files == [os.path.join(str(tmp_path / f"C{index}"), LpgResultFileNames.ELECTRICITY) for index in computed]
        assert not released

    assert computed == [PylpgWorkspace.calculation_index(3, 0), PylpgWorkspace.calculation_index(3, 1)]
    assert released == [computed]
    assert not source.claimed_calculation_indices


@pytest.mark.base
def test_a_failed_calculation_is_answered_with_its_error_and_the_next_household_is_computed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a failure that ends the batch or loses its exception, or the directories of a failed batch left behind."""
    failure = RuntimeError("the generator died")
    released: List[List[int]] = []

    def result_folder_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> str:
        """Claim the index and fail for the household without a seed, as a calculation that dies partway does."""
        del cache_directory
        source.claimed_calculation_indices.append(calculation_index)
        if calcspec.random_seed != 1:
            raise failure
        return str(tmp_path)

    monkeypatch.setattr(LocalPylpgSource, "result_folder_of", result_folder_of)
    monkeypatch.setattr(PylpgWorkspace, "release", classmethod(lambda cls, indices, root: released.append(list(indices))))

    with LocalPylpgSource(base_calculation_index=3).result_files_of([chr01_calcspec(), chr01_calcspec(random_seed=1)], str(tmp_path)) as answers:
        assert list(answers) == [
            FailedRequest("CHR01 Couple both at Work: RuntimeError: the generator died", failure),
            LpgResultFileNames.in_folder(str(tmp_path)),
        ]
    assert released == [[PylpgWorkspace.calculation_index(3, 0), PylpgWorkspace.calculation_index(3, 1)]]
