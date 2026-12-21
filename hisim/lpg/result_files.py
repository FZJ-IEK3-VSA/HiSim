"""The result files of one LoadProfileGenerator household that HiSim reads, and the reader from those files.

Three classes:

- :class:`LpgResultFiles` holds each file's path, as a profile source hands them over: the local LoadProfileGenerator
  and the shipped profile (:mod:`hisim.components.loadprofilegenerator_utsp_connector`).
- :class:`LpgResultFileNames` names the files in a calculation's result folder and finds a car's files there.
- :class:`LpgResultReader` reads one household's files into its minute profile
  (:class:`hisim.lpg.household_result.LpgMinuteProfile`).

Every LoadProfileGenerator calculation writes the electricity twice: with the flexible appliances (the washing machine
and the dishwasher) and without them (``NoFlex``). Both files are named and both are required of a calculation; the
reader puts the one the configuration asks for into the minute profile, which holds one electricity series until the
profile's cache layout changes (``roadmap/preparation_phase_spec.md``, PR 4).
"""

import glob
import json
import os
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Union, cast

import pandas as pd
from pylpg.lpgdata import LoadTypes

from hisim.lpg.household_result import LpgMinuteProfile


@dataclass(frozen=True)
class LpgResultFiles:
    """The result files of one household that the occupancy reads, as the profile source hands them over.

    A local LoadProfileGenerator and the shipped profile hand over each file's path. A file the source did not produce
    is an empty string: the shipped profile has no flexibility and no car files, and a household without a car has no
    car files either.
    """

    #: The electricity sum profile with the flexible appliances, ``SumProfiles.HH1.Electricity.csv``.
    electricity: str
    #: The electricity sum profile without the washing machine and the dishwasher,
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
    flexibility: str = ""
    #: The car's state per minute, or an empty string.
    car_states: str = ""
    #: The car's location per minute, or an empty string.
    car_locations: str = ""
    #: The car's driven distance per minute, or an empty string.
    driving_distances: str = ""


class LpgResultFileNames:
    """The files of one LoadProfileGenerator calculation that the occupancy reads, named by their path in its result folder.

    The names are the generator's own output convention for the first household of a calculation (``HH1``). Six
    files are required (:meth:`required`): the two electricity sum profiles, the warm-water and device-heat sum
    profiles and the two bodily-activity files. The flexibility events are optional. A car's files carry the car's
    name, so they are found by searching the result folder (:meth:`first_match`) rather than listed from the catalogue.

    Example: :attr:`ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES` is ``'Results/SumProfiles.NoFlex.HH1.Electricity.csv'``.
    """

    #: The electricity sum profile with the flexible appliances.
    ELECTRICITY: ClassVar[str] = f"Results/SumProfiles.HH1.{LoadTypes.Electricity}.csv"
    #: The electricity sum profile without the washing machine and the dishwasher.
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
    FLEXIBILITY: ClassVar[str] = "Reports/FlexibilityEvents.HH1.json"
    #: The car's state per minute, one file per car, named after the car.
    CAR_STATES_PATTERN: ClassVar[str] = "Results/Carstate.Car *.HH1.json"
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

    @staticmethod
    def first_match(result_folder: str, pattern: str) -> str:
        """Return the first file in the result folder that matches the pattern, in sorted order, or ``""``.

        The car patterns match only devices whose name starts with ``Car ``, as every car of the generator's
        catalogue does, so a household with several cars reads the first of them by name. Example: with the files
        of ``Car 1, ...`` and ``Car 2, ...`` present, the pattern ``Results/Carstate.Car *.HH1.json`` gives the path
        of ``Car 1``'s file.

        Args:
            result_folder: the calculation's result folder.
            pattern: a glob pattern relative to the result folder.

        Returns:
            str: the path of the first match, or an empty string when nothing matches.
        """
        matches = sorted(glob.glob(os.path.join(glob.escape(result_folder), pattern)))
        return matches[0] if matches else ""

    @classmethod
    def in_folder(cls, result_folder: str) -> LpgResultFiles:
        """Return the paths of the files the occupancy reads from one calculation's result folder.

        The required files are named whether they exist or not; the run checked them
        (:meth:`hisim.lpg.workspace.PylpgWorkspace.execute_and_verify`). An optional file that is missing is an empty
        string: a household without flexibility events or without a car has none of them.

        Args:
            result_folder: the calculation's result folder.

        Returns:
            LpgResultFiles: the paths.
        """
        flexibility = os.path.join(result_folder, cls.FLEXIBILITY)
        return LpgResultFiles(
            electricity=os.path.join(result_folder, cls.ELECTRICITY),
            electricity_without_flexible_appliances=os.path.join(result_folder, cls.ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES),
            warm_water=os.path.join(result_folder, cls.WARM_WATER),
            inner_device_heat_gains=os.path.join(result_folder, cls.INNER_DEVICE_HEAT_GAINS),
            high_activity=os.path.join(result_folder, cls.HIGH_ACTIVITY),
            low_activity=os.path.join(result_folder, cls.LOW_ACTIVITY),
            flexibility=flexibility if os.path.exists(flexibility) else "",
            car_states=cls.first_match(result_folder, cls.CAR_STATES_PATTERN),
            car_locations=cls.first_match(result_folder, cls.CAR_LOCATIONS_PATTERN),
            driving_distances=cls.first_match(result_folder, cls.DRIVING_DISTANCES_PATTERN),
        )


class LpgResultReader:
    """Reads one household's result files into its minute profile, the values exactly as the files state them.

    Nothing of the run is applied here: the minutes stay on the generator's wall clock and in its units, so the
    profile can be cached once and serve every window and timestep.
    """

    #: The column of a sum profile that holds an energy per minute, in kWh.
    ENERGY_COLUMN: ClassVar[str] = "Sum [kWh]"
    #: The column of the warm-water sum profile, in l per minute.
    VOLUME_COLUMN: ClassVar[str] = "Sum [L]"

    @classmethod
    def minute_profile(cls, result_files: LpgResultFiles, with_flexible_appliances: bool) -> LpgMinuteProfile:
        """Read one household's minute profile from its result files.

        Example: for the shipped CHR01 files and ``with_flexible_appliances=True`` the profile starts at
        ``2021-01-01T00:00:00`` and its electricity is the column ``Sum [kWh]`` of ``SumProfiles.HH1.Electricity.csv``.

        Args:
            result_files: the household's result files.
            with_flexible_appliances: whether the electricity includes the washing machine and the dishwasher; without
                them it is read from :attr:`LpgResultFiles.electricity_without_flexible_appliances`.

        Returns:
            LpgMinuteProfile: the profile; flexibility and car data are empty where their files are.

        Raises:
            ValueError: if the activity files state different starts (:meth:`common_start_time`).
        """
        activity_profiles: Dict[str, Dict[str, Any]] = {}
        for activity_file in (result_files.high_activity, result_files.low_activity):
            with open(activity_file, encoding="utf-8") as json_file:
                activity_profiles[activity_file] = json.load(json_file)

        electricity = result_files.electricity if with_flexible_appliances else result_files.electricity_without_flexible_appliances
        sum_columns: Dict[str, List[float]] = {}
        for name, result_file, column in (
            ("electricity", electricity, cls.ENERGY_COLUMN),
            ("warm_water", result_files.warm_water, cls.VOLUME_COLUMN),
            ("inner_device_heat_gains", result_files.inner_device_heat_gains, cls.ENERGY_COLUMN),
        ):
            sum_profile = pd.read_csv(result_file, sep=";", decimal=".", encoding="utf-8", usecols=[column])
            sum_columns[name] = sum_profile[column].tolist()

        return LpgMinuteProfile(
            start_time=cls.common_start_time(activity_profiles),
            persons_at_high_activity=activity_profiles[result_files.high_activity]["Values"],
            persons_at_low_activity=activity_profiles[result_files.low_activity]["Values"],
            electricity_per_minute_in_kwh=sum_columns["electricity"],
            warm_water_per_minute_in_liter=sum_columns["warm_water"],
            inner_device_heat_gains_per_minute_in_kwh=sum_columns["inner_device_heat_gains"],
            flexibility=cls.read_result_json(result_files.flexibility),
            car_states=cls.read_result_json(result_files.car_states),
            car_locations=cls.read_result_json(result_files.car_locations),
            driving_distances=cls.read_result_json(result_files.driving_distances),
        )

    @staticmethod
    def common_start_time(activity_profiles: Mapping[str, Dict[str, Any]]) -> str:
        """Return the wall-clock minute a household's profile starts at, the ``StartTime`` its activity files state.

        All files of a household come from one calculation and start together; the activity files say where.
        Example: the shipped CHR01 profile states ``2021-01-01T00:00:00``.

        Args:
            activity_profiles: the household's bodily-activity files as read from their JSON, keyed by their path.

        Returns:
            str: the stated ``StartTime``, ISO 8601 without a time zone.

        Raises:
            ValueError: if the files state different starts, so the household's profile has no one start.
        """
        start_times = {profile["StartTime"] for profile in activity_profiles.values()}
        if len(start_times) != 1:
            raise ValueError(
                f"The bodily-activity files {sorted(activity_profiles)} state different starts, {sorted(start_times)}; "
                "the files of one household come from one LoadProfileGenerator calculation and start together."
            )
        return str(start_times.pop())

    @staticmethod
    def read_result_json(result_file: str) -> Union[Dict[str, Any], List[Any]]:
        """Read one of the LoadProfileGenerator's JSON result files from its path.

        A file the source did not produce is an empty string and reads as an empty dictionary, which is how a
        household without a car or without flexibility events shows. Single quotes in the path are read as double
        quotes.

        Args:
            result_file: the file's path, or an empty string.

        Returns:
            Union[Dict[str, Any], List[Any]]: the file's JSON object or list, or an empty dictionary.
        """
        json_acceptable_string = result_file.replace("'", '"')
        if json_acceptable_string == "":
            return {}
        with open(json_acceptable_string, encoding="utf-8") as json_file:
            return cast(Union[Dict[str, Any], List[Any]], json.load(json_file))
