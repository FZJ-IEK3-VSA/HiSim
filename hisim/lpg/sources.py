"""Where a household's LoadProfileGenerator result files come from: a profile shipped with HiSim, or the local pylpg.

Two sources, each handing over the paths of the files a household's minute profile is read from
(:class:`hisim.lpg.result_files.LpgResultFiles`):

- :class:`ShippedProfileSource` finds the files of a profile shipped in ``hisim/inputs/loadprofiles``, or of one in
  an external directory. The shipped profile has no calcspec; it is read whatever the profile store's source is, and
  the preparation phase requests it as a :class:`ShippedProfileRequest`.
- :class:`LocalPylpgSource` computes the households of a batch of calcspecs with the local LoadProfileGenerator, one
  after another, and hands over the files in its working directories, which it deletes once they are read.

The profile store (:class:`hisim.lpg.store.LpgProfileStore`) asks the local source for the calcspecs the disk cache does
not hold (:class:`hisim.preparation.disk_cache.PreparedDiskCache`) and reads the files.
"""

import contextlib
import datetime
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Generator, Iterator, List, Optional, Protocol, Sequence, Tuple, Union, cast

from pylpg import lpg_execution
from pylpg.lpgdata import HouseTypes
from pylpg.lpgpythonbindings import CalcOption, HouseCreationAndCalculationJob

from hisim import log, utils
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.result_files import LpgResultFileNames, LpgResultFiles
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.step import FailedRequest


@dataclass(frozen=True)
class ShippedProfileRequest:
    """The request of a shipped profile in the preparation phase: its name and the files it is read from.

    A shipped profile has no calcspec; this record stands in for one, so the phase can key and deduplicate it beside the
    computed households. Its key holds the files' paths, which differ between machines; it is a key in memory only,
    because a shipped profile is read from its files and never filed in the cache. Example: two occupancies on the
    shipped CHR01 give one request and read the files once.
    """

    #: The profile's name, e.g. ``"CHR01 Couple both at Work"``.
    profile_name: str
    #: The files it is read from (:meth:`ShippedProfileSource.result_files`).
    result_files: LpgResultFiles


class ShippedProfileSource:
    """Finds the result files of a LoadProfileGenerator profile shipped with HiSim or kept in an external directory.

    A shipped profile has no flexibility events and no cars, so those stay empty.
    """

    #: The profile read when a configuration names none.
    DEFAULT_PROFILE_NAME: ClassVar[str] = "CHR01 Couple both at Work"

    @staticmethod
    def result_files(profile_name: str, external_directory: Optional[str]) -> LpgResultFiles:
        """Return the paths of a shipped profile's files, from ``hisim/inputs/loadprofiles`` or an external directory.

        Without an external directory the paths are those :data:`hisim.utils.HISIMPATH` lists for the profile. An
        external directory holds the profile's files itself when its name contains the profile's name (compared
        without case and with ``_`` read as a space), and a folder of that name otherwise.

        Example: ``result_files("CHR01 Couple both at Work", None).electricity`` is the path of the shipped
        ``SumProfiles.HH1.Electricity.csv``.

        Args:
            profile_name: the profile's name, e.g. ``"CHR01 Couple both at Work"``.
            external_directory: a directory outside the repository holding the profile, or ``None``.

        Returns:
            LpgResultFiles: the paths of the six files a shipped profile has.

        Raises:
            ValueError: if the external directory does not exist or is empty.
        """
        if external_directory is None:
            log.information("Filepath of predefined loadprofile defined in hisim.utils.py is used")
            shipped_filepaths = utils.HISIMPATH["occupancy"][profile_name]
            high_activity_file, low_activity_file = shipped_filepaths["number_of_residents"][:2]
            return LpgResultFiles(
                electricity=shipped_filepaths["electricity_consumption"],
                electricity_without_flexible_appliances=shipped_filepaths[
                    "electricity_consumption_without_washing_machine_and_dishwasher"
                ],
                warm_water=shipped_filepaths["water_consumption"],
                inner_device_heat_gains=shipped_filepaths["heating_by_devices"],
                high_activity=high_activity_file,
                low_activity=low_activity_file,
            )

        clean_basename = os.path.basename(external_directory).replace("_", " ").lower().strip()
        clean_target = profile_name.replace("_", " ").lower().strip()
        profile_directory = external_directory if clean_target in clean_basename else os.path.join(external_directory, profile_name)
        if not os.path.isdir(profile_directory):
            raise ValueError(f"External path of loadprofle {profile_directory} doesn´t exist!")
        files_in_directory = os.listdir(profile_directory)
        if not files_in_directory:
            raise ValueError("Something in name or path of external predefinded loadprofile is wrong!")
        log.information(f"{len(files_in_directory)} files of loadprofles found.")
        log.information(f"External Filepath of predefined loadprofile is used: {profile_directory}")
        return LpgResultFiles(
            electricity=os.path.join(profile_directory, "SumProfiles.HH1.Electricity.csv"),
            electricity_without_flexible_appliances=os.path.join(profile_directory, "SumProfiles.NoFlex.HH1.Electricity.csv"),
            warm_water=os.path.join(profile_directory, "SumProfiles.HH1.Warm Water.csv"),
            inner_device_heat_gains=os.path.join(profile_directory, "SumProfiles.HH1.Inner Device Heat Gains.csv"),
            high_activity=os.path.join(profile_directory, "BodilyActivityLevel.High.HH1.json"),
            low_activity=os.path.join(profile_directory, "BodilyActivityLevel.Low.HH1.json"),
        )


class LpgSource(Protocol):
    """What the profile store asks of a source that computes households: the local pylpg or the backend's service."""

    #: The source's name, as the store's count of newly computed profiles records it.
    NAME: ClassVar[str]
    #: Logged beside a failure of the source, never in place of it.
    FAILURE_GUIDANCE: ClassVar[str]

    def result_files_of(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> contextlib.AbstractContextManager[Iterator[Union[LpgResultFiles, FailedRequest]]]:
        """Yield one answer per calcspec, in their order: the paths of its result files or its failure.

        The files of an answer are readable until the next answer is taken or the block ends.
        """

    def has_computed(self, calcspec: LpgCalcSpec) -> bool:
        """Return whether a calcspec was computed for the last batch, not taken from a cache of the source's own."""


class LocalPylpgSource:
    """Computes households with the LoadProfileGenerator installed below the cache directory, one after another.

    Each calcspec of a batch is computed in a working directory of its own (``C<index>`` below
    :meth:`hisim.lpg.workspace.PylpgWorkspace.work_root`), numbered from the base index upwards. Each directory is
    deleted once its files are read, before the next calcspec is computed, because one of a household with a car
    holds about 5 GB (:meth:`answers_one_at_a_time`). A failed calculation is answered with its failure
    (:meth:`answer_of`), and the next one is computed.
    """

    #: The source's name, as the store's count of newly computed profiles records it.
    NAME: ClassVar[str] = "LOCAL_PYLPG"

    #: Logged beside a failure of the local LoadProfileGenerator, never in place of it. The predefined
    #: profile is not a degraded version of the requested household but a different one, so whoever switches to it
    #: has to know that the numbers stop being comparable.
    FAILURE_GUIDANCE: ClassVar[str] = (
        "Occupancy profile could not be obtained in USE_COMPUTED_PROFILE mode; the underlying error follows this message.\n"
        "\n"
        "USE_COMPUTED_PROFILE generates the profile locally with pylpg. If it cannot run here, set\n"
        "data_acquisition_mode on LpgHouseholdConfig to\n"
        "  USE_PREDEFINED_PROFILE - use a shipped profile; NOTE this is a DIFFERENT household\n"
        "                           and results are not comparable with computed ones."
    )

    #: The house every household is computed in: one without any infrastructure, so only the household consumes.
    HOUSE_TYPE: ClassVar[str] = HouseTypes.HT23_No_Infrastructure_at_all

    #: The resolution a request asks the LoadProfileGenerator to write its result files in, ``h:mm:ss``: one minute,
    #: its own resolution, at which it writes no files beside the one-minute files the reader reads. The run averages
    #: the minutes to its timestep itself (:meth:`hisim.lpg.run_series.HouseholdRunSeries.of_household`).
    EXTERNAL_TIME_RESOLUTION: ClassVar[str] = "0:01:00"

    #: The outputs every request asks for: the sum profiles of both electricity variants, the bodily activity and the
    #: flexibility events. A household with mobility also asks for its vehicles' files
    #: (:attr:`TRANSPORTATION_CALC_OPTION`).
    CALC_OPTIONS: ClassVar[Tuple[CalcOption, ...]] = (
        CalcOption.JsonHouseholdSumFiles,
        CalcOption.HouseholdSumProfilesFromDetailedDats,
        CalcOption.HouseholdSumProfilesCsvNoFlex,
        CalcOption.BodilyActivityStatistics,
        CalcOption.FlexibilityEvents,
    )

    #: The output a household with mobility asks for in addition: its vehicles' states, locations and distances.
    TRANSPORTATION_CALC_OPTION: ClassVar[CalcOption] = CalcOption.TansportationDeviceJsons

    def __init__(self, base_calculation_index: int) -> None:
        """Bind the source to the base index of the working directories it computes in.

        Args:
            base_calculation_index: the index of the batch's first working directory
                (:meth:`hisim.lpg.workspace.PylpgWorkspace.calculation_index`).
        """
        self.base_calculation_index = base_calculation_index
        #: Every index whose working directory this source has claimed and not yet released.
        self.claimed_calculation_indices: List[int] = []

    @contextlib.contextmanager
    def result_files_of(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Iterator[Iterator[Union[LpgResultFiles, FailedRequest]]]:
        """Yield the answers to the calcspecs, in their order; each household is computed when its answer is taken.

        The caller can therefore save a household before the next one is computed. The files lie in the calculation's
        working directory, which is deleted when the next answer is taken or the block ends, so the caller reads them
        before it goes on. Leaving the block early, also by an exception of the reader, deletes the directory in use and
        computes no further household. Example::

            with source.result_files_of(calcspecs, cache_directory) as answers:
                for calcspec, answer in zip(calcspecs, answers):
                    ...  # read and save the household, or note its failure

        Args:
            calcspecs: the households to compute.
            cache_directory: the cache directory the binaries are installed in and the calculations compute below.

        Yields:
            Iterator: per calcspec the paths of its result files, or the failure of its computation (:meth:`answer_of`).
        """
        # Closed here and not left to the garbage collector: a reader's exception keeps the suspended iterator alive
        # through its traceback, and with it the working directory.
        with contextlib.closing(self.answers_one_at_a_time(calcspecs, cache_directory)) as answers:
            yield answers

    def answers_one_at_a_time(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Generator[Union[LpgResultFiles, FailedRequest], None, None]:
        """Compute one calcspec, yield its answer, delete its working directory, and go on to the next.

        Args:
            calcspecs: the households to compute.
            cache_directory: the cache directory the binaries are installed in and the calculations compute below.

        Yields:
            Union[LpgResultFiles, FailedRequest]: the paths of one calcspec's result files, or its failure.
        """
        for ordinal, calcspec in enumerate(calcspecs):
            calculation_index = PylpgWorkspace.calculation_index(self.base_calculation_index, ordinal)
            try:
                yield self.answer_of(calculation_index, calcspec, cache_directory)
            finally:
                # Runs whether the files were read, the calculation failed or the iterator was closed. The directory
                # is resolved from the index claimed, which is known before the calculation starts, so a failure
                # leaves no debris for the next run to trip over; a directory another run holds was never claimed.
                PylpgWorkspace.release(self.claimed_calculation_indices, PylpgWorkspace.work_root(cache_directory))
                self.claimed_calculation_indices.clear()

    def answer_of(self, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> Union[LpgResultFiles, FailedRequest]:
        """Compute one calcspec and return the paths of its result files, or its failure, so the batch goes on.

        Example: the second of three households dies in the generator; its answer is a ``FailedRequest`` naming the
        household and the generator's error, and the third is computed all the same.

        Args:
            calculation_index: the index of the calculation's working directory.
            calcspec: the household to compute.
            cache_directory: the cache directory the binaries are installed in and the calculation computes below.

        Returns:
            Union[LpgResultFiles, FailedRequest]: the paths, or the failure with its exception.
        """
        try:
            return LpgResultFileNames.in_folder(self.result_folder_of(calculation_index, calcspec, cache_directory))
        except Exception as error:  # pylint: disable=broad-except  # whatever failed, the other households are computed
            return FailedRequest(f"{calcspec.household.name}: {type(error).__name__}: {error}", error)

    def has_computed(self, calcspec: LpgCalcSpec) -> bool:
        """Return ``True``: the local LoadProfileGenerator keeps no results, so it computes every calcspec it answers."""
        del calcspec
        return True

    def result_folder_of(self, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> str:
        """Compute one calcspec, serialised against every other calculation of this installation, and return its result folder.

        The LoadProfileGenerator cannot have two calculations running at once inside one installation: separate
        working directories were not enough and separate copies of the executable and its database were not
        either, so the lock is held for the whole calculation and they take turns
        (:meth:`hisim.lpg.workspace.PylpgWorkspace.exclusive_generator_access`).

        Args:
            calculation_index: the index of the calculation's working directory.
            calcspec: the household to compute.
            cache_directory: the cache directory the binaries are installed in and the calculation computes below.

        Returns:
            str: the result folder, holding every file :meth:`LpgResultFileNames.required` names.
        """
        with PylpgWorkspace.exclusive_generator_access():
            with contextlib.redirect_stdout(None), contextlib.redirect_stderr(None):
                # Installed into the cache directory before the executor exists, rather than into the installed
                # package (hisim.write_guard): LPGExecutor.__init__ would install the binaries into the package when
                # they are missing, and doing that in several processes at once is how one of them ends up writing
                # the executable another is running (ETXTBSY).
                PylpgWorkspace.install_binaries_if_missing(cache_directory)
                # Claimed before the executor is built, because LPGExecutor clears whatever it finds and starts
                # writing: a directory that already exists belongs either to a run still using it or to one that
                # died, and both deserve a named failure rather than a shared folder.
                PylpgWorkspace.claim(calculation_index, PylpgWorkspace.work_root(cache_directory))
                self.claimed_calculation_indices.append(calculation_index)
                executor: lpg_execution.LPGExecutor = PylpgWorkspace.start_executor(calculation_index, cache_directory)
                request = self.request_of(executor, calcspec)
                assert request.CalcSpec is not None and request.CalcSpec.OutputDirectory is not None, "the request names its output directory"
                with open(Path(executor.calculation_directory, "calcspec.json"), "w", encoding="utf-8") as calcspec_file:
                    # The dataclass_json decorator adds to_json, which pylpg's type information does not show.
                    calcspec_file.write(cast(Any, request).to_json(indent=4))
                result_folder = os.path.join(executor.calculation_directory, request.CalcSpec.OutputDirectory)
                # The results are checked here, not by the reader. The binary's return code does not decide
                # success, and a calculation that dies partway leaves some of its outputs behind, so the files the
                # reader needs are checked by name (LpgResultFileNames.required). Run and check are one call,
                # because whether to retry (only for a locked database) is known only after the check.
                PylpgWorkspace.execute_and_verify(
                    executor, calculation_index, str(result_folder), required_files=LpgResultFileNames.required()
                )
        return str(result_folder)

    @classmethod
    def request_of(cls, executor: lpg_execution.LPGExecutor, calcspec: LpgCalcSpec) -> HouseCreationAndCalculationJob:
        """Return the request the LoadProfileGenerator computes a calcspec from: one household in an empty house.

        The request starts from pylpg's default settings for the calcspec's year and states the calcspec's
        household, energy intensity, mobility sets, days and seed, the outputs of :attr:`CALC_OPTIONS`, flexibility
        on and :attr:`EXTERNAL_TIME_RESOLUTION`. Transportation is simulated when the calcspec states its mobility sets
        (:attr:`hisim.lpg.calcspec.LpgCalcSpec.has_mobility`).

        Args:
            executor: the executor that computes the request; its calculation directory names the database.
            calcspec: the household to compute.

        Returns:
            HouseCreationAndCalculationJob: the request.

        Raises:
            ValueError: if pylpg's default settings hold no house or no calculation spec.
        """
        year = datetime.date.fromisoformat(calcspec.first_day).year
        request = executor.make_default_lpg_settings(year)
        if request.House is None or request.CalcSpec is None:
            raise ValueError(f"pylpg's default settings for {year} hold no house or no calculation spec: {request!r}")
        request.CalcSpec.RandomSeed = calcspec.random_seed
        request.House.HouseTypeCode = cls.HOUSE_TYPE

        request.House.Households.append(
            lpg_execution.HouseholdData(
                HouseholdDataPersonSpec=None,
                HouseholdTemplateSpec=None,
                HouseholdNameSpec=lpg_execution.HouseholdNameSpecification(calcspec.household.json_reference()),
                UniqueHouseholdId="hhid",
                Name="hhname",
                ChargingStationSet=None if calcspec.charging_station_set is None else calcspec.charging_station_set.json_reference(),
                TransportationDeviceSet=None if calcspec.transportation_device_set is None else calcspec.transportation_device_set.json_reference(),
                TravelRouteSet=None if calcspec.travel_route_set is None else calcspec.travel_route_set.json_reference(),
                TransportationDistanceModifiers=None,
                HouseholdDataSpecification=lpg_execution.HouseholdDataSpecificationType.ByHouseholdName,
            )
        )
        request.CalcSpec.set_StartDate(calcspec.first_day)
        request.CalcSpec.set_EndDate(calcspec.last_day)
        request.CalcSpec.EnergyIntensityType = calcspec.energy_intensity
        request.CalcSpec.GeographicLocation = None
        request.CalcSpec.set_EnableFlexibility(True)
        request.CalcSpec.CalcOptions = list(cls.CALC_OPTIONS)
        if calcspec.has_mobility:
            request.CalcSpec.set_EnableTransportation(True)
            request.CalcSpec.CalcOptions.append(cls.TRANSPORTATION_CALC_OPTION)
        request.CalcSpec.ExternalTimeResolution = cls.EXTERNAL_TIME_RESOLUTION
        return request
