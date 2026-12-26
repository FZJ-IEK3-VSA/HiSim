"""The result files of one LoadProfileGenerator household that HiSim reads, and the reader from those files.

The classes:

- :class:`LpgResultFiles` holds each file's path, as a profile source hands them over (:mod:`hisim.lpg.sources`), a car's
  two files as :class:`LpgCarFiles`.
- :class:`LpgResultFileNames` names the files in a calculation's result folder and finds the cars' files there.
- :class:`LpgResultReader` reads one household's files into its result
  (:class:`hisim.lpg.household_result.LpgHouseholdResult`).

Every LoadProfileGenerator calculation writes the electricity twice: with the flexible appliances (in CHR01 the washing
machine, the dryer and the dishwasher) and without them (``NoFlex``). Both files are named, both are required of a
calculation and both are read.

This module and :mod:`hisim.lpg.household_result` are the code fingerprinted into the key of a profile store entry
(:meth:`hisim.lpg.store.LpgProfileStore.key_of`), so an edit to either makes every entry miss once.
"""

import glob
import json
import os
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pandas as pd
from pylpg.lpgdata import LoadTypes

from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent, LpgHouseholdResult


@dataclass(frozen=True)
class LpgCarFiles:
    """The two result files of one car: where it is and how far it drives, per minute."""

    #: The car's location per minute, ``CarLocation.<car>.HH1.json``.
    location: str
    #: The car's driven distance per minute, ``DrivingDistance.<car>.HH1.json``.
    driving_distance: str


@dataclass(frozen=True)
class LpgResultFiles:
    """The result files of one household that HiSim reads, as the profile source hands them over.

    Every source hands over each file's path. The shipped profile has no flexibility events and no cars, and a household
    without a car has no car files.
    """

    #: The electricity sum profile with the flexible appliances, ``SumProfiles.HH1.Electricity.csv``.
    electricity: str
    #: The electricity sum profile without the flexible appliances,
    #: ``SumProfiles.NoFlex.HH1.Electricity.csv``.
    electricity_without_flexible_appliances: str
    #: The warm-water sum profile, ``SumProfiles.HH1.Warm Water.csv``.
    warm_water: str
    #: The sum profile of the devices' heat gains, ``SumProfiles.HH1.Inner Device Heat Gains.csv``.
    inner_device_heat_gains: str
    #: The persons at a high activity level per minute, ``BodilyActivityLevel.High.HH1.json``.
    high_activity: str
    #: The persons at a low activity level per minute, ``BodilyActivityLevel.Low.HH1.json``.
    low_activity: str
    #: The flexibility events, or an empty string.
    flexibility_events: str = ""
    #: The files of every car, sorted by the car's name; empty without a car.
    cars: Tuple[LpgCarFiles, ...] = ()


class LpgResultFileNames:
    """The files of one LoadProfileGenerator calculation that HiSim reads, named by their path in its result folder.

    The names are the generator's own output convention for the first household of a calculation (``HH1``). Six
    files are required (:meth:`required`): the two electricity sum profiles, the warm-water and device-heat sum
    profiles and the two bodily-activity files. The flexibility events are optional. A car's files carry the car's
    name, so they are found by searching the result folder (:meth:`car_files_in`) rather than listed from the catalogue.

    Example: :attr:`ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES` is ``'Results/SumProfiles.NoFlex.HH1.Electricity.csv'``.
    """

    #: The electricity sum profile with the flexible appliances.
    ELECTRICITY: ClassVar[str] = f"Results/SumProfiles.HH1.{LoadTypes.Electricity}.csv"
    #: The electricity sum profile without the flexible appliances.
    ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES: ClassVar[str] = f"Results/SumProfiles.NoFlex.HH1.{LoadTypes.Electricity}.csv"
    #: The warm-water sum profile.
    WARM_WATER: ClassVar[str] = f"Results/SumProfiles.HH1.{LoadTypes.Warm_Water}.csv"
    #: The sum profile of the devices' heat gains.
    INNER_DEVICE_HEAT_GAINS: ClassVar[str] = f"Results/SumProfiles.HH1.{LoadTypes.Inner_Device_Heat_Gains}.csv"
    #: The persons at a high activity level per minute.
    HIGH_ACTIVITY: ClassVar[str] = "Results/BodilyActivityLevel.High.HH1.json"
    #: The persons at a low activity level per minute.
    LOW_ACTIVITY: ClassVar[str] = "Results/BodilyActivityLevel.Low.HH1.json"
    #: The flexibility events; optional.
    FLEXIBILITY_EVENTS: ClassVar[str] = "Reports/FlexibilityEvents.HH1.json"
    #: The car's location per minute, one file per car, named after the car.
    CAR_LOCATIONS_PATTERN: ClassVar[str] = "Results/CarLocation.Car *.HH1.json"
    #: The car's driven distance per minute, one file per car, named after the car.
    DRIVING_DISTANCES_PATTERN: ClassVar[str] = "Results/DrivingDistance.Car *.HH1.json"

    @classmethod
    def required(cls) -> List[str]:
        """Return the files a calculation must have written to count as successful, by their path in the result folder.

        Returns:
            List[str]: the electricity with and without the flexible appliances, warm water, device heat gains, high
                and low activity, in this order.
        """
        return [
            cls.ELECTRICITY,
            cls.ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES,
            cls.WARM_WATER,
            cls.INNER_DEVICE_HEAT_GAINS,
            cls.HIGH_ACTIVITY,
            cls.LOW_ACTIVITY,
        ]

    @classmethod
    def car_files_in(cls, result_folder: str) -> Tuple[LpgCarFiles, ...]:
        """Return the files of every car in the result folder, sorted by the car's name.

        The pattern matches only devices whose name starts with ``Car ``, as every car of the generator's catalogue does,
        so the bus is left out. The generator writes both files for every car. Example: with ``CarLocation.Car 2, ....json``
        and ``CarLocation.Car 1, ....json`` present, the files of ``Car 1`` come first.

        Args:
            result_folder: the calculation's result folder.

        Returns:
            Tuple[LpgCarFiles, ...]: one entry per car; empty for a household without a car.
        """
        locations = sorted(glob.glob(os.path.join(glob.escape(result_folder), cls.CAR_LOCATIONS_PATTERN)))
        return tuple(
            LpgCarFiles(
                location=location,
                driving_distance=os.path.join(
                    os.path.dirname(location), os.path.basename(location).replace("CarLocation.", "DrivingDistance.", 1)
                ),
            )
            for location in locations
        )

    @classmethod
    def in_folder(cls, result_folder: str) -> LpgResultFiles:
        """Return the paths of the files HiSim reads from one calculation's result folder.

        The required files are named whether they exist or not; the run checked them
        (:meth:`hisim.lpg.workspace.PylpgWorkspace.execute_and_verify`). A household without flexibility events has an
        empty string for them, and one without a car no car files.

        Args:
            result_folder: the calculation's result folder.

        Returns:
            LpgResultFiles: the paths.
        """
        flexibility_events = os.path.join(result_folder, cls.FLEXIBILITY_EVENTS)
        return LpgResultFiles(
            electricity=os.path.join(result_folder, cls.ELECTRICITY),
            electricity_without_flexible_appliances=os.path.join(result_folder, cls.ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES),
            warm_water=os.path.join(result_folder, cls.WARM_WATER),
            inner_device_heat_gains=os.path.join(result_folder, cls.INNER_DEVICE_HEAT_GAINS),
            high_activity=os.path.join(result_folder, cls.HIGH_ACTIVITY),
            low_activity=os.path.join(result_folder, cls.LOW_ACTIVITY),
            flexibility_events=flexibility_events if os.path.exists(flexibility_events) else "",
            cars=cls.car_files_in(result_folder),
        )


class LpgResultReader:
    """Reads one household's result files into its result record, the values exactly as the files state them.

    Nothing of the run is applied here: the minutes stay on the generator's wall clock and in its units, so the
    result can be cached once and serve every window and timestep. The one translation is a car's location, which the
    files give as a name and the record as a code (:attr:`LOCATION_CODES`).
    """

    #: The column of a sum profile that holds an energy per minute, in kWh.
    ENERGY_COLUMN: ClassVar[str] = "Sum [kWh]"
    #: The column of the warm-water sum profile, in l per minute.
    VOLUME_COLUMN: ClassVar[str] = "Sum [L]"
    #: The time between two values of a car's files, as they state it.
    CAR_TIME_RESOLUTION: ClassVar[str] = "00:01:00"
    #: The code of each place a car can be at: the five sites of the generator's catalogue, and ``None`` while it drives.
    LOCATION_CODES: ClassVar[Mapping[Optional[str], int]] = {
        None: 0,
        "School": 0,
        "Event Location": 0,
        "Shopping": 0,
        "Home": 1,
        "Workplace": 2,
    }
    #: The load types an event is read for: the record's field and the unit the file must state for it.
    EVENT_LOADS: ClassVar[Mapping[str, Tuple[str, str]]] = {
        str(LoadTypes.Electricity): ("electricity_per_minute_in_watt", "Watt"),
        str(LoadTypes.Inner_Device_Heat_Gains): ("inner_device_heat_gains_per_minute_in_watt", "Watt"),
        str(LoadTypes.Warm_Water): ("warm_water_per_minute_in_liter", "L/Min"),
    }

    @classmethod
    def household_result(cls, result_files: LpgResultFiles) -> LpgHouseholdResult:
        """Read one household's result from its files.

        Example: for the shipped CHR01 files the profile starts at ``2021-01-01T00:00:00``, its electricity is the
        column ``Sum [kWh]`` of ``SumProfiles.HH1.Electricity.csv`` and its electricity without the flexible appliances
        the same column of ``SumProfiles.NoFlex.HH1.Electricity.csv``. It has no cars and no flexibility events.

        Args:
            result_files: the household's result files.

        Returns:
            LpgHouseholdResult: the result, with one record per car and per flexibility event.

        Raises:
            ValueError: if the files state different starts (:meth:`common_start_time`), or a car's or an event's file
                states something its record cannot hold (:meth:`car_record`, :meth:`flexibility_event`).
        """
        high_activity = cls.read_json(result_files.high_activity)
        low_activity = cls.read_json(result_files.low_activity)
        timed_files = {result_files.high_activity: high_activity, result_files.low_activity: low_activity}
        cars: List[LpgCarRecord] = []
        for car_files in result_files.cars:
            location, driving_distance = cls.read_json(car_files.location), cls.read_json(car_files.driving_distance)
            timed_files.update({car_files.location: location, car_files.driving_distance: driving_distance})
            cars.append(cls.car_record(location, driving_distance))
        events = cls.read_json(result_files.flexibility_events) if result_files.flexibility_events else []
        sum_columns: Dict[str, List[float]] = {}
        for name, result_file, column in (
            ("electricity", result_files.electricity, cls.ENERGY_COLUMN),
            ("electricity_without_flexible_appliances", result_files.electricity_without_flexible_appliances, cls.ENERGY_COLUMN),
            ("warm_water", result_files.warm_water, cls.VOLUME_COLUMN),
            ("inner_device_heat_gains", result_files.inner_device_heat_gains, cls.ENERGY_COLUMN),
        ):
            sum_profile = pd.read_csv(result_file, sep=";", decimal=".", encoding="utf-8", usecols=[column])
            sum_columns[name] = sum_profile[column].tolist()
        return LpgHouseholdResult(
            start_time=cls.common_start_time(timed_files),
            persons_at_high_activity=high_activity["Values"],
            persons_at_low_activity=low_activity["Values"],
            electricity_per_minute_in_kwh=sum_columns["electricity"],
            electricity_without_flexible_appliances_per_minute_in_kwh=sum_columns["electricity_without_flexible_appliances"],
            warm_water_per_minute_in_liter=sum_columns["warm_water"],
            inner_device_heat_gains_per_minute_in_kwh=sum_columns["inner_device_heat_gains"],
            cars=cars,
            flexibility_events=[cls.flexibility_event(event) for event in events],
        )

    @classmethod
    def car_record(cls, location: Mapping[str, Any], driving_distance: Mapping[str, Any]) -> LpgCarRecord:
        """Turn the content of one car's two files into its record.

        Example: a ``LoadTypeName`` of ``Car Location - Car 2, 22kW Charging Power, avg. Speed 30 km/h`` gives the car's name
        after the dash, and the ``Values`` ``["Home", None, "Workplace"]`` the codes ``[1, 0, 2]``.

        Args:
            location: the content of the car's ``CarLocation`` file.
            driving_distance: the content of its ``DrivingDistance`` file.

        Returns:
            LpgCarRecord: the car.

        Raises:
            ValueError: if a file does not have one value per minute, the two files have different lengths, or the car is
                at a place :attr:`LOCATION_CODES` does not name.
        """
        car_name = location["LoadTypeName"].split(" - ", 1)[1]
        resolutions = {location["TimeResolution"], driving_distance["TimeResolution"]}
        if resolutions != {cls.CAR_TIME_RESOLUTION}:
            raise ValueError(f"The files of {car_name} state the time resolutions {sorted(resolutions)}; HiSim reads one value per minute.")
        unknown_places = set(location["Values"]) - set(cls.LOCATION_CODES)
        if unknown_places:
            raise ValueError(f"{car_name} is at places HiSim has no location code for: {sorted(unknown_places)}.")
        minutes, distances = len(location["Values"]), len(driving_distance["Values"])
        if minutes != distances:
            raise ValueError(f"The files of {car_name} hold {minutes} locations and {distances} distances; both state one value per minute.")
        return LpgCarRecord(
            car_name=car_name,
            household_name=location["HouseKey"]["HouseholdName"],
            location_code_per_minute=[cls.LOCATION_CODES[place] for place in location["Values"]],
            driven_distance_per_minute_in_meter=driving_distance["Values"],
        )

    @classmethod
    def flexibility_event(cls, event: Mapping[str, Any]) -> LpgFlexibilityEvent:
        """Turn one entry of the flexibility events' file into its record.

        The file gives each load type's values from the minute the load begins, ``TimeOffsetInSteps`` after the start of the
        run; the record gives them from the start of the run to its end, 0 where there is none. Example: 132 electricity
        values with an offset of 5 in a run of 137 minutes become 5 zeros and the 132 values. The guids, the reactive and
        apparent power and the cold water are not read: HiSim models none of them.

        Args:
            event: the entry.

        Returns:
            LpgFlexibilityEvent: the event.

        Raises:
            ValueError: if a load type that is read has another unit than its field, or begins before the run.
            IndexError: if a load runs on after the end of the run.
        """
        series: Dict[str, List[float]] = {field: [0.0] * event["TotalDuration"] for field, _unit in cls.EVENT_LOADS.values()}
        for profile in event["Profiles"]:
            load_type = profile["LoadType"]
            if load_type["Name"] not in cls.EVENT_LOADS:
                continue
            field, unit = cls.EVENT_LOADS[load_type["Name"]]
            if load_type["UnitOfPower"] != unit:
                raise ValueError(f"The flexibility events state {load_type['Name']} in {load_type['UnitOfPower']}; HiSim reads it in {unit}.")
            if profile["TimeOffsetInSteps"] < 0:
                raise ValueError(f"A flexibility event states that its {load_type['Name']} begins {-profile['TimeOffsetInSteps']} minutes before the run.")
            for minute, value in enumerate(profile["Values"], start=profile["TimeOffsetInSteps"]):
                series[field][minute] += value
        return LpgFlexibilityEvent(
            device_name=event["Device"]["Name"],
            device_category_name=event["Device"]["DeviceCategoryName"],
            earliest_start_in_minutes_after_profile_start=event["EarliestStart"]["ExternalStep"],
            latest_start_in_minutes_after_profile_start=event["LatestStart"]["ExternalStep"],
            duration_in_minutes=event["TotalDuration"],
            **series,
        )

    @staticmethod
    def common_start_time(timed_files: Mapping[str, Mapping[str, Any]]) -> str:
        """Return the wall-clock minute a household's profile starts at, the ``StartTime`` its files state.

        All files of a household come from one calculation and start together; the activity files and the cars' files say
        where. Example: the shipped CHR01 profile states ``2021-01-01T00:00:00``.

        Args:
            timed_files: the household's files that state a start, as read from their JSON, keyed by their path.

        Returns:
            str: the stated ``StartTime``, ISO 8601 without a time zone.

        Raises:
            ValueError: if the files state different starts, so the household's profile has no one start.
        """
        start_times = {content["StartTime"] for content in timed_files.values()}
        if len(start_times) != 1:
            raise ValueError(
                f"The files {sorted(timed_files)} state different starts, {sorted(start_times)}; "
                "the files of one household come from one LoadProfileGenerator calculation and start together."
            )
        return str(start_times.pop())

    @staticmethod
    def read_json(result_file: str) -> Any:
        """Read one of the LoadProfileGenerator's JSON result files.

        Args:
            result_file: the file's path.

        Returns:
            Any: the file's content, an object or a list.
        """
        with open(result_file, encoding="utf-8") as json_file:
            return json.load(json_file)
