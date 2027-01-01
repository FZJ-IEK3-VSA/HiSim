"""The LoadProfileGenerator result files the occupancy reads (``LpgResultFileNames``) and their reader (``LpgResultReader``).

The names used to come from the UTSP client library (``utspclient.result_file_filters.LPGFilters``), which listed the
car files of the seven cars of its catalogue and took the first that existed. HiSim now names the files itself and
finds a car's files by searching the result folder. These tests pin that every file is named as before, that the
search picks the same car file as the old list did, and that the reader takes the values exactly as the files state
them.
"""

import itertools
import json
import pathlib
from typing import ClassVar, List, Tuple

import pytest

from hisim.lpg.result_files import LpgResultFileNames, LpgResultFiles, LpgResultReader


class OldCarFiles:
    """The car files the old list named, in its order, transcribed from ``utspclient`` 0.2.1 (``LPGFilters``)."""

    #: The seven cars of the catalogue, as their names appear in a file name (``/`` became a space).
    CARS: ClassVar[Tuple[str, ...]] = (
        "Car 1, 22kW Charging Power, avg. Speed 30 km h",
        "Car 2, 22kW Charging Power, avg. Speed 30 km h",
        "Car 3, 22kW Charging Power, avg. Speed 60 km h",
        "Car 4, 22kW Charging Power, avg. Speed 60 km h",
        "Car 5 (gasoline), Fuel Consumption 5.8 l, avg. Speed 30 km h",
        "Car 6 (gasoline), Fuel Consumption 6.2 l, avg. Speed 60 km h",
        "Car 7 (gasoline), Fuel Consumption 9 l, avg. Speed 30 km h",
    )
    #: The file kinds, as the old list named them, and the pattern that now finds them.
    KINDS: ClassVar[Tuple[Tuple[str, str], ...]] = (
        ("Results/Carstate.{car}.HH1.json", LpgResultFileNames.CAR_STATES_PATTERN),
        ("Results/CarLocation.{car}.HH1.json", LpgResultFileNames.CAR_LOCATIONS_PATTERN),
        ("Results/DrivingDistance.{car}.HH1.json", LpgResultFileNames.DRIVING_DISTANCES_PATTERN),
    )

    @classmethod
    def names(cls, template: str) -> List[str]:
        """Return the old list of one file kind, in its order."""
        return [template.format(car=car) for car in cls.CARS]

    @staticmethod
    def write(result_folder: pathlib.Path, names: List[str]) -> None:
        """Write an empty file of every name into the result folder."""
        for name in names:
            path = result_folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")


@pytest.mark.base
def test_the_search_picks_the_car_file_the_old_list_picked_for_every_set_of_the_seven_cars(tmp_path: pathlib.Path) -> None:
    """Catches a car file chosen other than before, which would give a household another car's profile.

    For every subset of the seven cars, and every file kind, the old rule (the first name of its list that exists)
    and the search pick the same file. A bus's file, which the old list never named, is written beside them and
    must not be picked either.
    """
    for kind, (template, pattern) in enumerate(OldCarFiles.KINDS):
        old_names = OldCarFiles.names(template)
        for count in range(len(old_names) + 1):
            for case, present in enumerate(itertools.combinations(old_names, count)):
                result_folder = tmp_path / f"{kind}_{count}_{case}"
                OldCarFiles.write(result_folder, list(present) + [template.format(car="Bus")])
                expected = next((str(result_folder / name) for name in old_names if name in present), "")

                assert LpgResultFileNames.first_match(str(result_folder), pattern) == expected, present


@pytest.mark.base
def test_the_search_finds_nothing_in_a_folder_without_car_files(tmp_path: pathlib.Path) -> None:
    """Catches a household without a car being given a file: it reads as an empty string."""
    assert LpgResultFileNames.first_match(str(tmp_path), LpgResultFileNames.CAR_STATES_PATTERN) == ""


@pytest.mark.base
def test_the_search_reads_a_result_folder_whose_path_holds_glob_characters(tmp_path: pathlib.Path) -> None:
    """Catches a result folder path read as a pattern, so a ``[`` in it would hide every car file."""
    result_folder = tmp_path / "calc[1]"
    name = OldCarFiles.names(OldCarFiles.KINDS[0][0])[0]
    OldCarFiles.write(result_folder, [name])

    assert LpgResultFileNames.first_match(str(result_folder), LpgResultFileNames.CAR_STATES_PATTERN) == str(result_folder / name)


@pytest.mark.base
def test_the_electricity_profile_is_named_with_or_without_the_flexible_devices() -> None:
    """Catches the two electricity profiles swapped: with the appliances the file has no ``NoFlex``."""
    assert LpgResultFileNames.ELECTRICITY == "Results/SumProfiles.HH1.Electricity.csv"
    assert LpgResultFileNames.ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES == "Results/SumProfiles.NoFlex.HH1.Electricity.csv"


@pytest.mark.base
def test_the_required_files_are_both_electricity_profiles_and_the_four_others() -> None:
    """Catches a calculation counted as successful without a file the occupancy may read, either electricity included."""
    assert LpgResultFileNames.required() == [
        "Results/SumProfiles.HH1.Electricity.csv",
        "Results/SumProfiles.NoFlex.HH1.Electricity.csv",
        "Results/SumProfiles.HH1.Warm Water.csv",
        "Results/SumProfiles.HH1.Inner Device Heat Gains.csv",
        "Results/BodilyActivityLevel.High.HH1.json",
        "Results/BodilyActivityLevel.Low.HH1.json",
    ]


@pytest.mark.base
def test_a_result_folder_names_its_files_and_leaves_the_missing_optional_ones_empty(tmp_path: pathlib.Path) -> None:
    """Catches an optional file named although the calculation did not write it, which the reader would open."""
    without = LpgResultFileNames.in_folder(str(tmp_path))

    assert without.electricity == str(tmp_path / "Results/SumProfiles.HH1.Electricity.csv")
    assert without.electricity_without_flexible_appliances == str(tmp_path / "Results/SumProfiles.NoFlex.HH1.Electricity.csv")
    assert without.high_activity == str(tmp_path / LpgResultFileNames.HIGH_ACTIVITY)
    assert (without.flexibility, without.car_states, without.car_locations, without.driving_distances) == ("", "", "", "")

    car = OldCarFiles.CARS[0]
    OldCarFiles.write(tmp_path, [LpgResultFileNames.FLEXIBILITY] + [template.format(car=car) for template, _ in OldCarFiles.KINDS])
    with_files = LpgResultFileNames.in_folder(str(tmp_path))

    assert with_files.flexibility == str(tmp_path / LpgResultFileNames.FLEXIBILITY)
    assert with_files.car_states == str(tmp_path / f"Results/Carstate.{car}.HH1.json")
    assert with_files.car_locations == str(tmp_path / f"Results/CarLocation.{car}.HH1.json")
    assert with_files.driving_distances == str(tmp_path / f"Results/DrivingDistance.{car}.HH1.json")


class SyntheticResultFolder:
    """A result folder of two minutes, written by the test: what the reader must give back exactly."""

    #: The wall-clock minute both activity files state as their start.
    START_TIME: ClassVar[str] = "2021-01-01T00:00:00"

    @classmethod
    def write(cls, folder: pathlib.Path) -> LpgResultFiles:
        """Write the six required files and one car file, and return their paths as a profile source hands them over.

        Args:
            folder: the result folder.

        Returns:
            LpgResultFiles: the paths, the flexibility events left out.
        """
        for activity, persons in ((LpgResultFileNames.HIGH_ACTIVITY, [2.0, 1.0]), (LpgResultFileNames.LOW_ACTIVITY, [1.0, 0.0])):
            cls._write_text(folder / activity, json.dumps({"StartTime": cls.START_TIME, "Values": persons}))
        for name, column, values in (
            (LpgResultFileNames.ELECTRICITY, "Sum [kWh]", ["0.25", "0.125"]),
            (LpgResultFileNames.ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES, "Sum [kWh]", ["0.5", "0.0625"]),
            (LpgResultFileNames.WARM_WATER, "Sum [L]", ["3.5", "0"]),
            (LpgResultFileNames.INNER_DEVICE_HEAT_GAINS, "Sum [kWh]", ["0.1", "0.2"]),
        ):
            rows = [f"Electricity.Timestep;Time;{column}"] + [f"{minute};01.01.2021 00:0{minute};{value}" for minute, value in enumerate(values)]
            cls._write_text(folder / name, "\n".join(rows) + "\n")
        car = OldCarFiles.CARS[0]
        cls._write_text(folder / f"Results/Carstate.{car}.HH1.json", json.dumps({"Values": ["ParkingAndCharging"]}))
        return LpgResultFileNames.in_folder(str(folder))

    @staticmethod
    def _write_text(path: pathlib.Path, text: str) -> None:
        """Write a text file, creating its folder."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.mark.base
def test_the_reader_takes_every_series_as_the_files_state_it(tmp_path: pathlib.Path) -> None:
    """Catches a value altered or a column swapped on the way from the files into the minute profile."""
    profile = LpgResultReader.minute_profile(SyntheticResultFolder.write(tmp_path))

    assert profile.start_time == SyntheticResultFolder.START_TIME
    assert profile.persons_at_high_activity == [2.0, 1.0]
    assert profile.persons_at_low_activity == [1.0, 0.0]
    assert profile.electricity_per_minute_in_kwh == [0.25, 0.125]
    assert profile.warm_water_per_minute_in_liter == [3.5, 0.0]
    assert profile.inner_device_heat_gains_per_minute_in_kwh == [0.1, 0.2]
    assert profile.car_states == {"Values": ["ParkingAndCharging"]}
    assert (profile.flexibility, profile.car_locations, profile.driving_distances) == ({}, {}, {})


@pytest.mark.base
def test_the_reader_takes_the_electricity_without_the_flexible_appliances_from_the_noflex_file(tmp_path: pathlib.Path) -> None:
    """Catches the two electricity files swapped, which would count the washing machine and the dishwasher wrongly."""
    profile = LpgResultReader.minute_profile(SyntheticResultFolder.write(tmp_path))

    assert profile.electricity_without_flexible_appliances_per_minute_in_kwh == [0.5, 0.0625]
    assert profile.electricity_per_minute_in_kwh == [0.25, 0.125]


@pytest.mark.base
def test_a_households_files_have_one_start() -> None:
    """Catches activity files of different starts read as one household, one of them shifted against the other."""
    start = {"StartTime": "2021-01-01T00:00:00"}

    assert LpgResultReader.common_start_time({"high.json": start, "low.json": start}) == "2021-01-01T00:00:00"
    with pytest.raises(ValueError, match=r"\['high.json', 'low.json'\] state different starts"):
        LpgResultReader.common_start_time({"high.json": start, "low.json": {"StartTime": "2021-01-02T00:00:00"}})


@pytest.mark.base
def test_a_json_result_file_reads_as_its_content_and_a_missing_one_as_an_empty_dictionary(tmp_path: pathlib.Path) -> None:
    """Catches a household without a car or flexibility events failing to read, or a file's list read as something else."""
    events = tmp_path / "events.json"
    events.write_text(json.dumps([{"Device": "Washing machine"}]), encoding="utf-8")

    assert LpgResultReader.read_result_json("") == {}
    assert LpgResultReader.read_result_json(str(events)) == [{"Device": "Washing machine"}]


@pytest.mark.base
def test_a_json_result_file_in_a_folder_with_an_apostrophe_is_read(tmp_path: pathlib.Path) -> None:
    """Catches the path being rewritten before it is opened, so that a run in such a folder does not find its files."""
    events = tmp_path / "the owner's runs" / "events.json"
    events.parent.mkdir()
    events.write_text(json.dumps([{"Device": "Dishwasher"}]), encoding="utf-8")

    assert LpgResultReader.read_result_json(str(events)) == [{"Device": "Dishwasher"}]
