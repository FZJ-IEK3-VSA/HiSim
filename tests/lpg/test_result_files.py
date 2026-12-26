"""The LoadProfileGenerator result files the occupancy reads (``LpgResultFileNames``) and their reader (``LpgResultReader``).

The names used to come from the UTSP client library (``utspclient.result_file_filters.LPGFilters``), which listed the
car files of the seven cars of its catalogue and took the first that existed. HiSim now names the files itself and
finds a car's files by searching the result folder. These tests pin that every file is named as before, that the
search finds the cars of the old list, and that the reader takes the values exactly as the files state them.
"""

import itertools
import json
import pathlib
from typing import Any, ClassVar, Dict, List, Tuple

import pytest

from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent
from hisim.lpg.result_files import LpgCarFiles, LpgResultFileNames, LpgResultFiles, LpgResultReader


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
def test_the_search_finds_every_car_present_for_every_set_of_the_seven_cars(tmp_path: pathlib.Path) -> None:
    """Catches a car left out, another vehicle taken for a car, or one car's distances given to another.

    For every subset of the seven cars the search gives the files of exactly these cars, in the old list's order, so its
    first car is the one HiSim read while it read only one. A bus's files, which the old list never named, are written
    beside them.
    """
    locations, distances = (OldCarFiles.names(template) for template, _pattern in OldCarFiles.KINDS)
    for count in range(len(OldCarFiles.CARS) + 1):
        for case, present in enumerate(itertools.combinations(range(len(OldCarFiles.CARS)), count)):
            result_folder = tmp_path / f"{count}_{case}"
            bus = [template.format(car="Bus") for template, _pattern in OldCarFiles.KINDS]
            OldCarFiles.write(result_folder, [names[car] for names in (locations, distances) for car in present] + bus)

            assert LpgResultFileNames.car_files_in(str(result_folder)) == tuple(
                LpgCarFiles(location=str(result_folder / locations[car]), driving_distance=str(result_folder / distances[car])) for car in present
            )


@pytest.mark.base
def test_the_search_reads_a_result_folder_whose_path_holds_glob_characters(tmp_path: pathlib.Path) -> None:
    """Catches a result folder path read as a pattern, so a ``[`` in it would hide every car file."""
    result_folder = tmp_path / "calc[1]"
    names = [template.format(car=OldCarFiles.CARS[0]) for template, _pattern in OldCarFiles.KINDS]
    OldCarFiles.write(result_folder, names)

    [car] = LpgResultFileNames.car_files_in(str(result_folder))
    assert car == LpgCarFiles(location=str(result_folder / names[0]), driving_distance=str(result_folder / names[1]))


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
    assert (without.flexibility_events, without.cars) == ("", ())

    car = OldCarFiles.CARS[0]
    OldCarFiles.write(tmp_path, [LpgResultFileNames.FLEXIBILITY_EVENTS] + [template.format(car=car) for template, _ in OldCarFiles.KINDS])
    with_files = LpgResultFileNames.in_folder(str(tmp_path))

    assert with_files.flexibility_events == str(tmp_path / LpgResultFileNames.FLEXIBILITY_EVENTS)
    assert with_files.cars == LpgResultFileNames.car_files_in(str(tmp_path)) != ()


class SyntheticResultFolder:
    """A result folder of two minutes, written by the test: what the reader must give back exactly."""

    #: The wall-clock minute both activity files state as their start.
    START_TIME: ClassVar[str] = "2021-01-01T00:00:00"

    @classmethod
    def write(cls, folder: pathlib.Path, cars: int = 1, with_flexibility_events: bool = True) -> LpgResultFiles:
        """Write a household's result files and return their paths as a profile source hands them over.

        Args:
            folder: the result folder.
            cars: how many cars the household has; car ``n`` is at home and then drives ``n`` times 250 m.
            with_flexibility_events: whether the file of the flexibility events is written, with one event.

        Returns:
            LpgResultFiles: the paths.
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
        for number, car in enumerate(OldCarFiles.CARS[:cars], start=1):
            cls._write_text(folder / f"Results/CarLocation.{car}.HH1.json", json.dumps(cls.car_file("Car Location", car, ["Home", None])))
            cls._write_text(folder / f"Results/DrivingDistance.{car}.HH1.json", json.dumps(cls.car_file("Driving Distance", car, [0.0, 250.0 * number])))
        if with_flexibility_events:
            cls._write_text(folder / LpgResultFileNames.FLEXIBILITY_EVENTS, json.dumps([cls.event("a guid")]))
        return LpgResultFileNames.in_folder(str(folder))

    @classmethod
    def car_file(cls, load_type: str, car: str, values: List[Any]) -> Dict[str, Any]:
        """Return the content of one of a car's files, in the generator's layout.

        Args:
            load_type: what the values are, e.g. ``Car Location``.
            car: the car's name.
            values: one value per minute.

        Returns:
            Dict[str, Any]: the fields HiSim reads.
        """
        return {
            "LoadTypeName": f"{load_type} - {car}", "HouseKey": {"HouseholdName": "CHR01 Couple both at Work HH1"},
            "TimeResolution": "00:01:00", "StartTime": cls.START_TIME, "Values": values,
        }

    @staticmethod
    def event(guid: str) -> Dict[str, Any]:
        """Return one entry of the flexibility events' file, in the generator's layout: a run of four minutes that began the day before.

        Args:
            guid: the appliance's guid, which the generator draws anew in every run.

        Returns:
            Dict[str, Any]: the entry.
        """

        def load(name: str, unit: str, offset_in_minutes: int, values: List[float]) -> Dict[str, Any]:
            """Return the values of one load type, from its offset on."""
            return {"LoadType": {"Name": name, "UnitOfPower": unit, "Guid": {"StrVal": guid}}, "TimeOffsetInSteps": offset_in_minutes, "Values": values}

        return {
            "Device": {
                "Name": "Dishwasher NEFF SD6P1F (2011)", "DeviceCategoryName": "Kitchen equipment / Dishwashers",
                "DeviceInstanceGuid": {"StrVal": guid}, "LocationGuid": {"StrVal": guid},
            },
            "EarliestStart": {"ExternalStep": -906, "InternalStep": 3414},
            "LatestStart": {"ExternalStep": 534, "InternalStep": 4854},
            "TotalDuration": 4,
            "Profiles": [
                load("Apparent", "VA", 1, [36.1, 97.6, 63.7]),
                load("Cold Water", "L/Min", 1, [3.0]),
                load("Electricity", "Watt", 1, [20.8519255737705, 38, 24.8188032786885]),
                load("Inner Device Heat Gains", "Watt", 1, [2.7566245608524604, 5.024302610491809, 3.28104579344262]),
            ],
        }

    @staticmethod
    def _write_text(path: pathlib.Path, text: str) -> None:
        """Write a text file, creating its folder."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.mark.base
def test_the_reader_takes_every_series_as_the_files_state_it(tmp_path: pathlib.Path) -> None:
    """Catches a value altered or a column swapped on the way from the files into the minute profile."""
    profile = LpgResultReader.household_result(SyntheticResultFolder.write(tmp_path))

    assert profile.start_time == SyntheticResultFolder.START_TIME
    assert profile.persons_at_high_activity == [2.0, 1.0]
    assert profile.persons_at_low_activity == [1.0, 0.0]
    assert profile.electricity_per_minute_in_kwh == [0.25, 0.125]
    assert profile.warm_water_per_minute_in_liter == [3.5, 0.0]
    assert profile.inner_device_heat_gains_per_minute_in_kwh == [0.1, 0.2]
    assert profile.cars == [LpgCarRecord(OldCarFiles.CARS[0], "CHR01 Couple both at Work HH1", [1, 0], [0.0, 250.0])]
    assert profile.flexibility_events == [
        LpgFlexibilityEvent(
            device_name="Dishwasher NEFF SD6P1F (2011)",
            device_category_name="Kitchen equipment / Dishwashers",
            earliest_start_in_minutes_after_profile_start=-906,
            latest_start_in_minutes_after_profile_start=534,
            duration_in_minutes=4,
            electricity_per_minute_in_watt=[0.0, 20.8519255737705, 38.0, 24.8188032786885],
            inner_device_heat_gains_per_minute_in_watt=[0.0, 2.7566245608524604, 5.024302610491809, 3.28104579344262],
            warm_water_per_minute_in_liter=[0.0] * 4,
        )
    ]


@pytest.mark.base
def test_a_household_without_a_car_has_no_record_and_one_with_two_cars_has_two(tmp_path: pathlib.Path) -> None:
    """Catches the second car dropped, as it was while only the first car's files were read, or a car made up for a household without one."""
    without = LpgResultReader.household_result(SyntheticResultFolder.write(tmp_path / "without", cars=0, with_flexibility_events=False))
    assert (without.cars, without.flexibility_events) == ([], [])

    two_cars = LpgResultReader.household_result(SyntheticResultFolder.write(tmp_path / "two", cars=2)).cars
    assert [(car.car_name, car.driven_distance_per_minute_in_meter) for car in two_cars] == [
        (OldCarFiles.CARS[0], [0.0, 250.0]), (OldCarFiles.CARS[1], [0.0, 500.0]),
    ]


@pytest.mark.base
def test_the_code_of_every_place_a_car_can_be_at() -> None:
    """Catches a place given another code, or one HiSim does not know read as being away."""
    places = ["Home", "Workplace", "School", "Shopping", "Event Location", None]
    distances = SyntheticResultFolder.car_file("Driving Distance", "Car 1", [0.0] * 6)

    car = LpgResultReader.car_record(SyntheticResultFolder.car_file("Car Location", "Car 1", places), distances)
    assert car.location_code_per_minute == [1, 2, 0, 0, 0, 0]

    with pytest.raises(ValueError, match=r"Car 1 is at places HiSim has no location code for: \['Airport'\]"):
        LpgResultReader.car_record(SyntheticResultFolder.car_file("Car Location", "Car 1", ["Home", "Airport"]), distances)


@pytest.mark.base
def test_a_car_file_that_is_not_minutely_is_refused() -> None:
    """Catches a profile of one value per 5 minutes read as five times as long as it is."""
    location, distance = (SyntheticResultFolder.car_file(kind, "Car 1", [None]) for kind in ("Car Location", "Driving Distance"))
    with pytest.raises(ValueError, match=r"Car 1 state the time resolutions \['00:01:00', '00:05:00'\]"):
        LpgResultReader.car_record(location, {**distance, "TimeResolution": "00:05:00"})


@pytest.mark.base
def test_a_car_whose_files_have_different_lengths_is_refused() -> None:
    """Catches a cut-off file cached with the household and noticed only when a car reads it."""
    location, distance = SyntheticResultFolder.car_file("Car Location", "Car 1", ["Home", None]), SyntheticResultFolder.car_file("Driving Distance", "Car 1", [0.0])
    with pytest.raises(ValueError, match="Car 1 hold 2 locations and 1 distances"):
        LpgResultReader.car_record(location, distance)


@pytest.mark.base
def test_two_runs_that_differ_only_in_the_guids_give_equal_events() -> None:
    """Catches a guid the generator draws anew in every run kept in the record, which would make two equal runs differ."""
    assert LpgResultReader.flexibility_event(SyntheticResultFolder.event("a")) == LpgResultReader.flexibility_event(SyntheticResultFolder.event("b"))


@pytest.mark.base
def test_an_event_in_another_unit_or_outside_its_run_is_refused() -> None:
    """Catches a power in kW filed as W, values behind the end of the run cut off, or values before its start filed at its end."""
    in_kilowatt, too_long, too_early = (SyntheticResultFolder.event("a") for _ in range(3))
    in_kilowatt["Profiles"][2]["LoadType"]["UnitOfPower"] = "kW"
    too_long["Profiles"][2]["Values"].append(1.0)
    too_early["Profiles"][2]["TimeOffsetInSteps"] = -1

    with pytest.raises(ValueError, match="state Electricity in kW; HiSim reads it in Watt"):
        LpgResultReader.flexibility_event(in_kilowatt)
    with pytest.raises(IndexError):
        LpgResultReader.flexibility_event(too_long)
    with pytest.raises(ValueError, match="its Electricity begins 1 minutes before the run"):
        LpgResultReader.flexibility_event(too_early)


@pytest.mark.base
def test_the_reader_takes_the_electricity_without_the_flexible_appliances_from_the_noflex_file(tmp_path: pathlib.Path) -> None:
    """Catches the two electricity files swapped, which would count the flexible appliances wrongly."""
    profile = LpgResultReader.household_result(SyntheticResultFolder.write(tmp_path))

    assert profile.electricity_without_flexible_appliances_per_minute_in_kwh == [0.5, 0.0625]
    assert profile.electricity_per_minute_in_kwh == [0.25, 0.125]


@pytest.mark.base
def test_a_households_files_have_one_start() -> None:
    """Catches files of different starts read as one household, one of them shifted against the other: activity files or a car's."""
    start = {"StartTime": "2021-01-01T00:00:00"}

    assert LpgResultReader.common_start_time({"high.json": start, "low.json": start}) == "2021-01-01T00:00:00"
    with pytest.raises(ValueError, match=r"\['high.json', 'low.json'\] state different starts"):
        LpgResultReader.common_start_time({"high.json": start, "low.json": {"StartTime": "2021-01-02T00:00:00"}})


@pytest.mark.base
def test_a_car_that_starts_at_another_minute_than_its_household_is_refused(tmp_path: pathlib.Path) -> None:
    """Catches the cars' files left out of the check: a record has no start of its own, the household's holds for it."""
    files = SyntheticResultFolder.write(tmp_path)
    shifted = {**SyntheticResultFolder.car_file("Driving Distance", OldCarFiles.CARS[0], [0.0, 250.0]), "StartTime": "2021-01-02T00:00:00"}
    pathlib.Path(files.cars[0].driving_distance).write_text(json.dumps(shifted), encoding="utf-8")

    with pytest.raises(ValueError, match="state different starts"):
        LpgResultReader.household_result(files)


@pytest.mark.base
def test_a_json_result_file_reads_as_its_content(tmp_path: pathlib.Path) -> None:
    """Catches a file's list read as something else."""
    events = tmp_path / "events.json"
    events.write_text(json.dumps([{"Device": "Washing machine"}]), encoding="utf-8")

    assert LpgResultReader.read_json(str(events)) == [{"Device": "Washing machine"}]


@pytest.mark.base
def test_a_json_result_file_in_a_folder_with_an_apostrophe_is_read(tmp_path: pathlib.Path) -> None:
    """Catches the path being rewritten before it is opened, so that a run in such a folder does not find its files."""
    events = tmp_path / "the owner's runs" / "events.json"
    events.parent.mkdir()
    events.write_text(json.dumps([{"Device": "Dishwasher"}]), encoding="utf-8")

    assert LpgResultReader.read_json(str(events)) == [{"Device": "Dishwasher"}]
