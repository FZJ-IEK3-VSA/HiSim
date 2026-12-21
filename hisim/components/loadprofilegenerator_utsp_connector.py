"""Contains a component that provides LoadProfileGenerator data, computed locally or from shipped profiles."""

import datetime
import os
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Optional, Sequence, Tuple, Union
import copy
import enum
import numpy as np
import pandas as pd
from dataclasses_json import dataclass_json

from pylpg.lpgdata import (
    ChargingStationSets,
    Households,
    TransportationDeviceSets,
    TravelRouteSets,
    EnergyIntensityType,
)
from pylpg.lpgpythonbindings import JsonReference

from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig
# Owned
from hisim import component as cp
from hisim import loadtypes as lt
from hisim import log, utils
from hisim.components.shared import HouseholdWarmWaterDemandConfig
from hisim.components.configuration import PhysicsConfig
from hisim.simulationparameters import SimulationParameters
from hisim.component import OpexCostDataClass
from hisim.config import ConfigBase, ComponentID, DisplayConfig, FactContribution, constructor, preset
from hisim.components.shared.lpg_car_information import CarProfileHandover, GenericCarInformation
from hisim.economics.facts import CostRelevance
from hisim.energy_port import EnergyPort
from hisim.lpg import duplicate_seeding, result_files, run_series
from hisim.lpg.calcspec import LpgCalcSpec, LpgCatalogueReference
from hisim.lpg.local_time import LpgLocalTime
from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.run_series import HouseholdRunSeries, HouseholdRunSeriesRequest, SummedOccupancySeries
from hisim.lpg.sources import ShippedProfileRequest, ShippedProfileSource
from hisim.lpg.store import LpgProfileStore
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.step import PreparationStep, PreparedKind
from hisim.preparation.store import SeriesNotPreparedError

# Constants for warm water fallback values used in i_simulate
DEFAULT_WW_TEMPERATURE_INPUT: float = 40.45  # °C - default warm water temperature fallback
DEFAULT_WW_MASS_INPUT: float = 9.3  # kg/s - default warm water mass input fallback


class LpgDataAcquisitionMode(enum.Enum):
    """Set LPG Data Acquisition Mode."""

    USE_PREDEFINED_PROFILE = "use_predefined_profile"
    USE_LOCAL_LPG = "use_local_lpg"


@dataclass_json
@dataclass
class UtspLpgConnectorConfig(ConfigBase):
    """Config class for UtspLpgConnector. Contains the LoadProfileGenerator parameters and where the profile comes from.

    The one preset is :meth:`preset_couple_both_at_work`, the household every example and every
    fixture of this repository runs; any other household of the LoadProfileGenerator catalogue
    comes from :meth:`for_household`.
    """

    MAIN_CLASS = "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector"

    component_id: ComponentID
    #: Where the profile comes from: the shipped predefined one or a local LoadProfileGenerator.
    data_acquisition_mode: LpgDataAcquisitionMode
    #: The catalogue household to simulate, or one reference per apartment. In ``USE_LOCAL_LPG`` mode the first
    #: occurrence of each household type keeps the generator default seed while later duplicates get distinct
    #: deterministic seeds derived from their guids.
    household: Union[JsonReference, List[JsonReference]]
    energy_intensity: EnergyIntensityType
    travel_route_set: Optional[JsonReference]
    transportation_device_set: Optional[JsonReference]
    charging_station_set: Optional[JsonReference]
    profile_with_washing_machine_and_dishwasher: bool
    predictive_control: bool
    #: Where the result file is written. Not part of the cache key; see
    #: :meth:`_clear_non_key_fields`.
    result_dir_path: str
    name_of_predefined_loadprofile: Optional[str] = "CHR01 Couple both at Work"
    predefined_loadprofile_filepaths: Optional[str] = None
    guid: str = ""
    calculation_index_for_local_lpg: Optional[int] = None
    cars: Optional[List[str]] = None

    def identity(self) -> str:
        """Return a string that says which occupancy this is: everything that decides the LoadProfileGenerator run.

        The car component stores this string in its configuration, sized from the occupancy through the
        sizing engine, so that its cache key includes which occupancy produced its driving profile. The
        household name alone is not enough: the energy intensity, the travel-route and device sets, the
        appliance flag, the predefined profile (name and file) and the request guid all change the
        profile. In ``USE_LOCAL_LPG`` mode, duplicated households derive deterministic per-occurrence
        random seeds from their request guids (first occurrence of each type stays unseeded) for local
        generation and minute-profile cache keys; ``identity()`` stays type-level because those seeds are
        derived from the household list and request guid already captured here.
        ``calculation_index_for_local_lpg`` is deliberately not part of it either: it selects the
        scratch directory a profile is computed in, not the profile's content, and parallel drivers
        vary it per worker slot.

        Catalogue references are named by their ``Name``, which is unique within the generator's catalogue
        and readable; the string is written into every recorded energy-system file.

        Returns:
            str: the acquisition mode, household names, energy intensity, the three sets, the appliance flag,
            the predefined profile name, the predefined profile file and the request guid, separated by ``/``.
        """
        households = self.household if isinstance(self.household, list) else [self.household]
        parts = [
            str(self.data_acquisition_mode.value),
            "+".join(self._reference_name(household) for household in households),
            str(self.energy_intensity.value),
            self._reference_name(self.travel_route_set),
            self._reference_name(self.transportation_device_set),
            self._reference_name(self.charging_station_set),
            "with-appliances" if self.profile_with_washing_machine_and_dishwasher else "no-appliances",
            str(self.name_of_predefined_loadprofile) if self.name_of_predefined_loadprofile else "-",
            os.path.basename(str(self.predefined_loadprofile_filepaths)) if self.predefined_loadprofile_filepaths else "-",
            self.guid or "-",
        ]
        return "/".join(parts)

    @staticmethod
    def _reference_name(reference: Any) -> str:
        """Return the ``Name`` of a catalogue reference, or ``-`` if the reference is ``None``.

        Args:
            reference: a ``JsonReference`` or ``None``.

        Returns:
            str: the name.
        """
        return "-" if reference is None else str(getattr(reference, "Name", reference))

    @staticmethod
    def identity_facts(config: "UtspLpgConnectorConfig", ctx: Any) -> Dict[str, Any]:
        """Provide :meth:`identity` as the sizing fact ``occupancy_identity``.

        Registered in :attr:`SIZING_CONTRIBUTIONS`; the sizing engine calls it with the resolved config.

        Args:
            config: this connector configuration.
            ctx: the sizing context; unused.

        Returns:
            Dict[str, Any]: ``{"occupancy_identity": config.identity()}``.
        """
        del ctx
        return {"occupancy_identity": config.identity()}

    @staticmethod
    def household_electricity_facts(config: "UtspLpgConnectorConfig", ctx: Any) -> Dict[str, Any]:
        """Provide the household's yearly electricity, the sum of its own profile over the run's calendar year, in kWh.

        Registered in :attr:`SIZING_CONTRIBUTIONS` as an on-demand contribution: the sizing engine calls it only when a
        law reads ``household_electricity_consumption_in_kwh_per_year``. It loads nothing: it reads the household's
        prepared ``LPG_HOUSEHOLD_RESULT`` (``ctx.prepared_series``), one minute profile per household, lays each onto the
        whole calendar year whatever the run's window, clipped to the minutes the profile delivers, and sums the
        households in list order. It always sums the electricity with the flexible appliances, because the fact means
        the household's whole electricity, whoever books it (``roadmap/preparation_phase_spec.md``, D20). A leap year
        sums what the profile has: the shipped profiles have 365 days, so a leap year sums them from 1 January to
        30 December, about the same kWh as any other year; a profile the LoadProfileGenerator computes covers the whole
        requested year and is summed over all its 366 days.

        An energy-system run prepares the household before it sizes. A Python setup prepares it first and passes the
        simulator's store::

            my_sim.prepare_series([my_occupancy_config])
            UtspLpgConnectorConfig.household_electricity_facts(
                my_occupancy_config,
                ContributionContext(simulation_year=my_simulation_parameters.year, prepared_series=my_sim.prepared_series),
            )

        Example: the shipped CHR01 profile gives 2,972 kWh in 2021, for a one-day run of 2021 too, and in 2024.

        Args:
            config: this connector configuration.
            ctx: the contribution's context (:class:`hisim.config.ContributionContext`), carrying ``simulation_year``
                and the calculation's prepared series.

        Returns:
            Dict[str, Any]: ``{"household_electricity_consumption_in_kwh_per_year": <kWh>}``.

        Raises:
            SeriesNotPreparedError: if the context carries no prepared series, or none of this household.
        """
        name = config.component_id.key
        if ctx.prepared_series is None:
            raise SeriesNotPreparedError(
                f"The yearly electricity of {name} reads its prepared LPG_HOUSEHOLD_RESULT, and the sizing was given no "
                "prepared series: a Python setup calls Simulator.prepare_series([...]) and passes "
                "ContributionContext(prepared_series=my_sim.prepared_series)."
            )
        seconds = LpgLocalTime.SECONDS_PER_MINUTE
        parameters = SimulationParameters.full_year(year=int(ctx.one("simulation_year")), seconds_per_timestep=seconds)
        series = SummedOccupancySeries.sum_of(
            [
                HouseholdRunSeries.of_household(
                    minute_profile,
                    year=parameters.year,
                    window_start=parameters.start_date,
                    window_end=parameters.end_date,
                    seconds_per_timestep=seconds,
                    clipped_to_the_profile=True,
                    with_flexible_appliances=True,
                    source=f"The LoadProfileGenerator profile of {name}",
                )
                for minute_profile in ctx.prepared_series.results_for(name, PreparedKind.LPG_HOUSEHOLD_RESULT)
            ]
        )
        # Python floats, summed by the built-in sum as before: a sum over numpy scalars would add them in another way.
        watts = series.electricity_consumption_in_watt.tolist()
        return {"household_electricity_consumption_in_kwh_per_year": sum(watts) * seconds / 3_600_000}

    #: How a request names its first and last day to the LoadProfileGenerator: ISO 8601, which it reads
    #: unambiguously. A day-first ``01-07-2021`` is read month-first, as 7 January.
    LPG_DATE_FORMAT: ClassVar[str] = "%Y-%m-%d"

    @staticmethod
    def lpg_requests_of(config: Any, simulation_parameters: SimulationParameters, upstream: Any) -> List[Union[LpgCalcSpec, ShippedProfileRequest]]:
        """Return the requests of the household step ``LPG_HOUSEHOLD_RESULT``: the shipped profile, or one calcspec per household.

        A configuration of the predefined mode requests its shipped profile, found by name
        (:meth:`hisim.lpg.sources.ShippedProfileSource.result_files`), so a shipped profile that does not exist refuses
        the configuration in the preparation phase. A computing configuration requests the calcspec of every household
        (:meth:`calcspecs_of_the_households`).

        Args:
            config: the configuration, as the phase's unsized view.
            simulation_parameters: the run's parameters, for the calendar year.
            upstream: unused; the step reads no other kind.

        Returns:
            The requests, in list order.

        Raises:
            ValueError: if the configuration states ``calculation_index_for_local_lpg``, which the phase no longer reads.
        """
        del upstream
        if config.data_acquisition_mode == LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE:
            profile_name = config.name_of_predefined_loadprofile
            if profile_name is None:
                profile_name = ShippedProfileSource.DEFAULT_PROFILE_NAME
                log.information(
                    f"You choose {config.data_acquisition_mode}, but did not specify a predefined loadprofile. "
                    f"Using default profile {profile_name}."
                )
            return [ShippedProfileRequest(profile_name, ShippedProfileSource.result_files(profile_name, config.predefined_loadprofile_filepaths))]
        if config.calculation_index_for_local_lpg is not None:
            raise ValueError(
                f"{config.component_id.key} states calculation_index_for_local_lpg={config.calculation_index_for_local_lpg}, "
                "which is no longer read: the preparation phase computes every household of a calculation in one batch, "
                "in working directories numbered from PylpgWorkspace.default_base_index(). Remove the field, or set "
                f"{PylpgWorkspace.INDEX_ENVIRONMENT_VARIABLE} to choose the base index."
            )
        return list(UtspLpgConnectorConfig.calcspecs_of_the_households(config, simulation_parameters))

    @staticmethod
    def run_series_requests_of(config: Any, simulation_parameters: SimulationParameters, upstream: Any) -> List[HouseholdRunSeriesRequest]:
        """Return the request of the household step ``HOUSEHOLD_RUN_SERIES``: its LPG results, the run's window and timestep.

        Example: an occupancy of two households run as a week at 900 s asks for the keys of both results, the week
        and 900; the producer cuts both profiles to the week and sums them in list order.

        Args:
            config: the configuration, as the phase's unsized view, for the appliance flag.
            simulation_parameters: the run's parameters.
            upstream: the occupancy's own ``LPG_HOUSEHOLD_RESULT`` results, in list order.

        Returns:
            One request.
        """
        lpg_results = upstream[PreparedKind.LPG_HOUSEHOLD_RESULT]
        return [
            HouseholdRunSeriesRequest(
                lpg_result_keys=tuple(prepared.key for prepared in lpg_results),
                year=simulation_parameters.year,
                window_start=simulation_parameters.start_date.isoformat(),
                window_end=simulation_parameters.end_date.isoformat(),
                seconds_per_timestep=simulation_parameters.seconds_per_timestep,
                with_flexible_appliances=config.profile_with_washing_machine_and_dishwasher,
                minute_profiles=tuple(prepared.result for prepared in lpg_results),
            )
        ]

    #: The household's two preparation steps (``roadmap/preparation_phase_spec.md`` §4.2): its LPG results, keyed by
    #: calcspec and the reader's code (D16) and filed in the cache when computed, and its run series, summed over the
    #: households and held in memory (D11).
    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
        PreparationStep(
            kind=PreparedKind.LPG_HOUSEHOLD_RESULT,
            requests_of=lpg_requests_of,
            produce_missing=LpgProfileStore.produce_household_results,
            key_module=result_files,
            filed_request_types=(LpgCalcSpec,),
        ),
        PreparationStep(
            kind=PreparedKind.HOUSEHOLD_RUN_SERIES,
            reads=(PreparedKind.LPG_HOUSEHOLD_RESULT,),
            requests_of=run_series_requests_of,
            produce_missing=HouseholdRunSeries.produce_missing,
            key_module=run_series,
        ),
    )

    #: A scenario normally has one occupancy, so the bare fact ``occupancy_identity`` binds
    #: without the car naming a source; a scenario with several names the one its car belongs to
    #: in the car's ``sizing_sources``, which is exactly the case the engine refuses to guess.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(facts=("occupancy_identity",), compute=identity_facts),
        FactContribution(
            facts=("household_electricity_consumption_in_kwh_per_year",),
            compute=household_electricity_facts,
            reads=("simulation_year",),
            prepared=(PreparedKind.LPG_HOUSEHOLD_RESULT,),
            on_demand=True,
        ),
    )

    @staticmethod
    def calcspecs_of_the_households(config: Any, simulation_parameters: SimulationParameters) -> Tuple[LpgCalcSpec, ...]:
        """Return the calcspec of every household the LoadProfileGenerator computes for an occupancy, in list order.

        Each household of a list is a calcspec of its own. The calcspecs keep the seeds the occupancy has always
        used: the first occurrence of each household type carries pylpg's default seed
        (:attr:`LpgCalcSpec.UNSEEDED_RANDOM_SEED`), and every later duplicate the seed of its request guid
        (:func:`hisim.lpg.duplicate_seeding.local_lpg_random_seeds_of_households`). The guids are varied per
        duplicate when the configuration states none (:meth:`varied_guids_of`), and are the configuration's guid
        otherwise. The days are the run's calendar year (:meth:`lpg_request_days`); the run's window and timestep are
        not part of a calcspec, because they are applied when the run series are cut from the profile.

        Example: ``[CHR01, CHR01]`` without a guid gives two calcspecs of CHR01, with the seeds 0 and
        ``seed_of("1")``.

        Args:
            config: the occupancy configuration, or its unsized view.
            simulation_parameters: the run's parameters, for the calendar year.

        Returns:
            Tuple[LpgCalcSpec, ...]: one calcspec per household.
        """
        if isinstance(config.household, list):
            households = config.household
            guids = UtspLpgConnectorConfig.varied_guids_of(households) if config.guid == "" else [config.guid] * len(households)
            seeds = duplicate_seeding.local_lpg_random_seeds_of_households(households, guids)
        else:
            households = [config.household]
            seeds = [None]
        first_day, last_day = UtspLpgConnectorConfig.lpg_request_days(simulation_parameters)
        lpg_release = PylpgWorkspace.lpg_release()
        mobility_sets = [
            None if mobility_set is None else LpgCatalogueReference.of(mobility_set)
            for mobility_set in (config.travel_route_set, config.transportation_device_set, config.charging_station_set)
        ]
        return tuple(
            LpgCalcSpec(
                household=LpgCatalogueReference.of(household),
                energy_intensity=config.energy_intensity,
                travel_route_set=mobility_sets[0],
                transportation_device_set=mobility_sets[1],
                charging_station_set=mobility_sets[2],
                first_day=first_day,
                last_day=last_day,
                random_seed=LpgCalcSpec.UNSEEDED_RANDOM_SEED if seed is None else seed,
                lpg_release=lpg_release,
            )
            for household, seed in zip(households, seeds)
        )

    @staticmethod
    def varied_guids_of(households: Sequence[Any]) -> List[str]:
        """Return one guid per household of a list, so that duplicate household types get distinct seeds.

        A household that occurs once gets ``"1"``; the occurrences of a duplicate get the number of occurrences still
        ahead of them, counting down. The guids drive deterministic per-duplicate random seeds through
        :func:`hisim.lpg.duplicate_seeding.seed_of`, while each household type's first occurrence stays unseeded.

        Example: ``[CHR01, CHR02, CHR01]`` gives ``["2", "1", "1"]``.

        Args:
            households: the household list of a configuration.

        Returns:
            List[str]: one guid per household.
        """
        copied_households = copy.deepcopy(list(households))
        guid_list = []
        for household in households:
            number_of_duplicated_households = copied_households.count(household)
            if number_of_duplicated_households == 1:
                guid_list.append(str(1))
            elif number_of_duplicated_households > 1:
                guid_list.append(str(number_of_duplicated_households))
                copied_households.remove(household)
        return guid_list

    @classmethod
    def lpg_request_days(cls, parameters: SimulationParameters) -> Tuple[str, str]:
        """Return the first and the last day the LoadProfileGenerator simulates for a run, as it reads them.

        The generator always simulates the run's whole calendar year, whatever the run's length or start, and the
        run's window is cut from that year when the run series are made (:mod:`hisim.lpg.run_series`). The household
        a generator simulates depends on how many days it simulates, so a week asked for on its own differs from the
        same week of the year; with the year always asked for, a window gets the same profile as the same days of a
        full-year run (owner decision of 2026-10-19).

        The request starts on 1 January of the run's year and ends on 1 January of the next year, that day
        included, as the generator simulates its end day. The extra 1 January is the end day the local full-year
        request always had, so a local full-year run's request, and its profile, stay as they were. No window needs
        it to cover the hour the wall clock runs ahead in summer: a run lies within one calendar year
        (:class:`hisim.simulationparameters.SimulationParameters` refuses one that does not), and its last
        minute, on 31 December at the latest, is on standard time.

        Example: a day, a week, a July week and the whole of 2021 are all requested as
        ``("2021-01-01", "2022-01-01")``. Written day-first, ``08-01-2021`` was read as 1 August.

        Args:
            parameters: the run's simulation parameters.

        Returns:
            Tuple[str, str]: the first and the last day, in :attr:`LPG_DATE_FORMAT`.
        """
        first_day = datetime.date(parameters.start_date.year, 1, 1)
        last_day = datetime.date(parameters.start_date.year + 1, 1, 1)
        return first_day.strftime(cls.LPG_DATE_FORMAT), last_day.strftime(cls.LPG_DATE_FORMAT)

    @preset(note="CHR01, a couple both at work, on the shipped predefined profile")
    @classmethod
    def preset_couple_both_at_work(cls, name: str) -> "UtspLpgConnectorConfig":
        """The reference household of this repository: CHR01, a couple both at work.

        Every example household and every occupancy fixture in HiSim runs this profile, and it
        is shipped with the repository as a predefined result so that a simulation needs no
        local LoadProfileGenerator installation. Any other household
        of the LoadProfileGenerator catalogue is an identifier rather than a variant, which is
        why this class ships this one preset and :meth:`for_household` for everything else.
        """
        return cls.for_household(name, household=Households.CHR01_Couple_both_at_Work)

    @classmethod
    def predefined_households(cls) -> Tuple[str, ...]:
        """Names the LoadProfileGenerator households whose profiles ship with the repository.

        The predefined mode reads a precomputed profile out of ``hisim/inputs/loadprofiles``
        instead of asking the LoadProfileGenerator for one, which is what lets the examples and
        the test suite run without a local installation. Only a household whose profile is
        actually shipped can be simulated that way; every other household of the catalogue has
        to be computed by the LoadProfileGenerator.

        Returns:
            The names, sorted, of the catalogue households the predefined mode can serve.
        """
        catalogue = {
            reference.Name
            for reference in vars(Households).values()
            if isinstance(reference, JsonReference) and reference.Name is not None
        }
        return tuple(sorted(catalogue & set(utils.HISIMPATH["occupancy"])))

    @classmethod
    def predefined_profile_of(
        cls,
        household: Union[JsonReference, List[JsonReference]],
        data_acquisition_mode: LpgDataAcquisitionMode,
    ) -> Optional[str]:
        """Returns the predefined profile that serves one household, or ``None``.

        Only the predefined mode reads a profile by name; the computing mode hands the
        household references to the LoadProfileGenerator itself and leave the name empty. The
        check exists because the name, not the household, decides what the predefined mode
        actually simulates: without it, asking for a household whose profile is not shipped
        would quietly produce the profile of a different household.

        Args:
            household: The catalogue household, or one reference per apartment.
            data_acquisition_mode: Where the profile comes from.

        Returns:
            The name of the profile to read, or ``None`` when the LoadProfileGenerator computes
            the household.

        Raises:
            ValueError: If the predefined mode cannot serve the request, because several
                households were given or because no profile for this one is shipped.
        """
        if data_acquisition_mode is not LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE:
            return None
        computing_modes = ", ".join(
            mode.value
            for mode in LpgDataAcquisitionMode
            if mode is not LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE
        )
        if isinstance(household, list):
            raise ValueError(
                f"{len(household)} households were given, and only the LoadProfileGenerator itself "
                f"can simulate more than one; pass data_acquisition_mode as one of "
                f"{computing_modes}."
            )
        shipped = cls.predefined_households()
        if household.Name not in shipped:
            raise ValueError(
                f"no predefined profile for the household '{household.Name}' ships with this "
                f"repository, and the predefined mode would therefore simulate a different "
                f"household; shipped households: {', '.join(shipped)}. Pass "
                f"data_acquisition_mode as one of {computing_modes} to have the "
                f"LoadProfileGenerator compute this household."
            )
        # pylpg ships no type information, so the name is typed here.
        name: str = household.Name
        return name

    def _clear_non_key_fields(self, view: "UtspLpgConnectorConfig") -> None:
        """Clear the fields that only place the run from the copy hashed into the occupancy cache key.

        ``result_dir_path`` (where the result file is written) and ``calculation_index_for_local_lpg``
        (which working directory the generator used) do not change the profile. The first is an absolute path that
        differs between machines, which is why an occupancy entry computed on one machine was never found on another.
        Every other field stays key material, including ``predefined_loadprofile_filepaths``: an external profile
        directory decides the result, and it is machine-specific by nature, so an entry computed from one is not
        portable.

        Args:
            view: the copy to adjust.
        """
        view.result_dir_path = ""
        view.calculation_index_for_local_lpg = None

    @constructor(note="the household catalogue of the LoadProfileGenerator")
    @classmethod
    def for_household(
        cls,
        name: str,
        household: Union[JsonReference, List[JsonReference]],
        data_acquisition_mode: LpgDataAcquisitionMode = LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE,
        energy_intensity: EnergyIntensityType = EnergyIntensityType.EnergySaving,
        travel_route_set: Optional[JsonReference] = None,
        transportation_device_set: Optional[JsonReference] = None,
        charging_station_set: Optional[JsonReference] = None,
    ) -> "UtspLpgConnectorConfig":
        """Builds an occupancy reading one household — or several — of the LPG catalogue.

        The LoadProfileGenerator's households are a catalogue of hundreds of references, and a
        multi-apartment building passes a list of them for one occupancy component, so the
        household is an identifier space rather than a set of variants. The mobility references
        default to the ones every HiSim setup uses, because they only matter once a car or a
        charging station is part of the system and are then usually left as they are.

        The household is only honoured as far as the chosen mode can honour it. In the default
        predefined mode the profile is read from disk by name, so the household must be one of
        the shipped ones (:meth:`predefined_households`) and anything else is refused rather
        than silently replaced; the computing mode passes the references to the
        LoadProfileGenerator and accept the whole catalogue, a list of apartments included.

        Args:
            name: Instance name of the component being configured; it becomes its identity.
            household: The catalogue household to simulate, or one reference per apartment.
            data_acquisition_mode: Where the profile comes from — the shipped predefined
                profile or a local LoadProfileGenerator.
            energy_intensity: How economically the residents are assumed to behave.
            travel_route_set: Commuting distances of the residents; the ten-kilometre set when
                omitted.
            transportation_device_set: Vehicles available to the residents; a bus and one small
                car when omitted.
            charging_station_set: Charging equipment at home; the 11 kW home charger when
                omitted.

        Returns:
            A configuration simulating that household in the requested mode.

        Raises:
            ValueError: If the predefined mode cannot serve the requested household.
        """
        return cls(
            component_id=ComponentID(name=name),
            data_acquisition_mode=data_acquisition_mode,
            name_of_predefined_loadprofile=cls.predefined_profile_of(household, data_acquisition_mode),
            household=household,
            result_dir_path=utils.HISIMPATH["utsp_results"],
            energy_intensity=energy_intensity,
            travel_route_set=(
                travel_route_set
                if travel_route_set is not None
                else TravelRouteSets.Travel_Route_Set_for_10km_Commuting_Distance
            ),
            transportation_device_set=(
                transportation_device_set
                if transportation_device_set is not None
                else TransportationDeviceSets.Bus_and_one_30_km_h_Car
            ),
            charging_station_set=(
                charging_station_set
                if charging_station_set is not None
                else ChargingStationSets.Charging_At_Home_with_11_kW
            ),
            profile_with_washing_machine_and_dishwasher=True,
            predictive_control=False,
        )


class UtspLpgConnector(cp.DataSourceComponent):
    """Component that provides data from the LoadProfileGenerator.

    This component provides the heating generated, the electricity and water consumed
    by the residents. Furthermore, transportation and device flexibility data is stored
    in separate files, configurable via the config object.
    The data is computed by a local LoadProfileGenerator, which simulates the specified
    household, or read from a profile shipped with the repository.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    WW_MassInput: str = "WarmWaterMassInput"  # kg/s
    WW_TemperatureInput: str = "WarmWaterTemperatureInput"  # °C

    # Outputs
    WW_MassOutput: str = "MassOutput"  # kg/s
    WW_TemperatureOutput: str = "TemperatureOutput"  # °C
    EnergyDischarged: str = "EnergyDischarged"  # W
    DemandSatisfied: str = "DemandSatisfied"  # 0 or 1

    NumberOfResidents: str = "NumberOfResidents"
    HeatingByResidents: str = "HeatingByResidents"
    HeatingByDevices: str = "HeatingByDevices"
    ElectricalPowerConsumption: str = "ElectricalPowerConsumption"
    ElectricalEnergyConsumption: str = "ElectricalEnergyConsumption"
    WaterConsumption: str = "WaterConsumption"
    #: The residents' body heat, released into the building, in W; equal to ``HeatingByResidents``.
    BodyHeatToBuildingInWatt: str = "BodyHeatToBuildingInWatt"
    #: The appliances' electricity that does not heat the building, in W: consumption minus device heat gains.
    ApplianceElectricityNotReleasedIndoorsInWatt: str = "ApplianceElectricityNotReleasedIndoorsInWatt"

    Electricity_Demand_Forecast_24h: str = "Electricity_Demand_Forecast_24h"

    #: Number of leading SHA-256 bytes reduced to a local duplicate's random seed.
    LOCAL_LPG_SEED_HASH_BYTES: ClassVar[int] = duplicate_seeding.LOCAL_LPG_SEED_HASH_BYTES
    #: Mask keeping a local duplicate's random seed in pylpg's non-negative signed 32-bit seed range.
    LOCAL_LPG_SEED_MASK: ClassVar[int] = duplicate_seeding.LOCAL_LPG_SEED_MASK

    @staticmethod
    def seed_of(guid: str) -> int:
        """Return a stable non-negative 32-bit random seed derived from a request guid."""
        return duplicate_seeding.seed_of(guid)

    @staticmethod
    def local_lpg_random_seeds_of_households(
        households: Sequence[Any], guids: Sequence[str]
    ) -> List[Optional[int]]:
        """Return one stable local-LPG random seed per household, ``None`` for each type's first occurrence."""
        return duplicate_seeding.local_lpg_random_seeds_of_households(households, guids)

    # Similar components to connect to:
    # None
    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: UtspLpgConnectorConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initializes the component; it looks its series up when the run prepares it (:meth:`i_prepare_simulation`).

        Args:
            my_simulation_parameters: the run's parameters.
            config: the occupancy configuration.
            my_display_config: how the component is shown in the results.
        """
        self.utsp_config: UtspLpgConnectorConfig = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        # The run's series, looked up in the run's preparation (:meth:`i_prepare_simulation`): read-only arrays the
        # preparation phase made, kept by reference. Empty until then.
        self.electricity_consumption: np.ndarray = np.zeros(0)
        self.heating_by_devices: np.ndarray = np.zeros(0)
        self.water_consumption: np.ndarray = np.zeros(0)
        self.heating_by_residents: np.ndarray = np.zeros(0)
        self.number_of_residents: np.ndarray = np.zeros(0)

        # dummy value as long as there is no way to consider multiple households in one house
        self.scaling_factor_according_to_number_of_apartments: float = 1.0

        # Inputs - Not Mandatory
        self.ww_mass_input_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WW_MassInput,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            False,
        )
        self.ww_temperature_input_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WW_TemperatureInput,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )

        self.number_of_residents_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.NumberOfResidents,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Number of people at home.",
        )
        self.heating_by_residents_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatingByResidents,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for LPG {self.HeatingByResidents} will follow.",
            energy_port=EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE,
        )
        self.heating_by_devices_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatingByDevices,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="Inner device heat gains, which heat the building (not intentionally)",
            energy_port=EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE,
        )
        self.electricity_output_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricalPowerConsumption,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT,
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            output_description="Electrical power consumption by residents.",
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )

        self.electricity_energy_output_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricalEnergyConsumption,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT_HOUR,
            postprocessing_flag=[lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
            output_description="Electrical energy consumption by residents.",
        )

        self.water_consumption_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.WaterConsumption,
            lt.LoadTypes.WARM_WATER,
            lt.Units.LITER,
            output_description=f"here a description for LPG {self.WaterConsumption} will follow.",
        )

        # The occupancy moves energy (complete Sankey spec, §5.3): it takes the appliances' electricity from the
        # electricity meter that reads it and the residents' body heat from the residents, and releases the device heat
        # gains and the body heat into the building, which reads both. The LoadProfileGenerator gives the device
        # heat gains as a profile of its own, so the electricity they do not account for leaves the house with
        # waste water, exhaust air and light. An output carries one port, so the body heat is booked on two: its way
        # out to the building on HeatingByResidents, which the building reads, and its way in from the residents on
        # an output of its own, which needs no reader.
        self.body_heat_to_building_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.BodyHeatToBuildingInWatt,
            load_type=lt.LoadTypes.HEATING,
            unit=lt.Units.WATT,
            output_description=(
                "The residents' body heat the occupancy takes in from the residents, in W; equal to "
                "HeatingByResidents, which the building reads as its gain."
            ),
            energy_port=EnergyPort(
                lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT, environment=lt.EnvironmentNode.RESIDENTS
            ),
        )
        self.appliance_electricity_not_released_indoors_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ApplianceElectricityNotReleasedIndoorsInWatt,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT,
            output_description=(
                "The appliances' electricity that does not become a heat gain of the building, in W: the electrical "
                "power consumption minus the device heat gains. It leaves the house with waste water, exhaust air "
                "and light."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
        )

    def i_save_state(self) -> None:
        """Empty method as component has no state."""
        pass

    def i_restore_state(self) -> None:
        """Empty method as component has no state."""
        pass

    def i_prepare_simulation(self) -> None:
        """Looks the occupancy's run series up in the calculation's prepared series, then publishes the driving profile of every car.

        The preparation phase made the series before sizing (``HOUSEHOLD_RUN_SERIES``,
        :meth:`UtspLpgConnectorConfig.run_series_requests_of`); the component keeps a reference to them and computes
        nothing. A component whose configuration did not pass the phase raises
        :class:`hisim.preparation.store.SeriesNotPreparedError`.

        The car components are built from their configurations alone and therefore cannot be
        handed a time series through their constructors; they look their own profile up in the
        simulation repository instead, and this is where those profiles get there. Publishing in
        the preparation phase rather than in ``__init__`` is necessary because the repository only
        reaches a component once it has been registered with a simulator.

        An occupancy reading a predefined profile carries no car data at all, which is a perfectly
        ordinary household that simply owns no simulated car; it publishes nothing and stays
        silent. The complaint belongs to the car that cannot find itself, not to the occupancy.
        """
        series: SummedOccupancySeries = self.prepared_series.result_for(self.component_name, PreparedKind.HOUSEHOLD_RUN_SERIES)
        self.electricity_consumption = series.electricity_consumption_in_watt
        self.heating_by_devices = series.heating_by_devices_in_watt
        self.water_consumption = series.water_consumption_in_liter
        self.heating_by_residents = series.heating_by_residents_in_watt
        self.number_of_residents = series.number_of_residents
        if not GenericCarInformation.has_car_data(self.car_data_dict):
            return
        CarProfileHandover.publish(
            repository=self.simulation_repository,
            profiles=GenericCarInformation(my_occupancy_instance=self).data_dict_for_car_component,
        )

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Gets called after the iterations are finished at each time step for potential debugging purposes."""
        pass

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Sets the current output values with the series read in the preparation (:meth:`i_prepare_simulation`)."""
        if self.ww_mass_input_channel.source_output is not None:
            # ww demand
            ww_temperature_demand = HouseholdWarmWaterDemandConfig.ww_temperature_demand

            # From Thermal Energy Storage
            ww_mass_input_per_sec = stsv.get_input_value(self.ww_mass_input_channel)  # kg/s
            # ww_mass_input = ww_mass_input_per_sec * self.seconds_per_timestep           # kg
            ww_mass_input: float = ww_mass_input_per_sec
            ww_temperature_input = stsv.get_input_value(self.ww_temperature_input_channel)  # °C

            # Information import
            freshwater_temperature = HouseholdWarmWaterDemandConfig.freshwater_temperature
            temperature_difference_cold = HouseholdWarmWaterDemandConfig.temperature_difference_cold
            energy_losses = 0
            specific_heat = 4180 / 3600

            ww_energy_demand = (
                specific_heat * self.water_consumption[timestep] * (ww_temperature_demand - freshwater_temperature)
            )

            if ww_energy_demand > 0 and (ww_mass_input == 0 and ww_temperature_input == 0):
                # nothing published yet --> placeholder values: the first pass of step 0 starts from zeros, so this
                # connector reads 0 from a warm-water storage later in the order, which has not published yet; every
                # later step starts from the values the previous step converged to (the simulator's warm start)
                ww_temperature_input = DEFAULT_WW_TEMPERATURE_INPUT
                ww_mass_input = DEFAULT_WW_MASS_INPUT

            # Warm water is provided by the warmwater stoage.
            # The household needs water at a certain temperature. To get the correct temperature the amount of water from
            # the wws is regulated and is depending on the temperature provided by the wws. The backflowing water to wws
            # is cooled down to the temperature of (freshwater+temperature_difference_cold) --> ww_temperature_output.
            if ww_energy_demand > 0:
                # heating up the freshwater. The mass is consistent
                energy_discharged = ww_energy_demand + energy_losses
                ww_temperature_output: float = freshwater_temperature + temperature_difference_cold
                ww_mass_input = energy_discharged / (
                    PhysicsConfig.get_properties_for_energy_carrier(
                        energy_carrier=lt.LoadTypes.WATER
                    ).specific_heat_capacity_in_joule_per_kg_per_kelvin
                    * (ww_temperature_input - ww_temperature_output)
                )
            else:
                ww_temperature_output = ww_temperature_input
                ww_mass_input = 0
                energy_discharged = 0

        stsv.set_output_value(self.number_of_residents_channel, self.number_of_residents[timestep])
        stsv.set_output_value(self.heating_by_residents_channel, self.heating_by_residents[timestep])
        stsv.set_output_value(self.heating_by_devices_channel, self.heating_by_devices[timestep])
        stsv.set_output_value(self.electricity_output_channel, self.electricity_consumption[timestep])
        stsv.set_output_value(self.body_heat_to_building_channel, self.heating_by_residents[timestep])
        stsv.set_output_value(
            self.appliance_electricity_not_released_indoors_channel,
            self.electricity_consumption[timestep] - self.heating_by_devices[timestep],
        )
        stsv.set_output_value(
            self.electricity_energy_output_channel,
            self.electricity_consumption[timestep] * self.my_simulation_parameters.seconds_per_timestep / 3600,
        )
        stsv.set_output_value(self.water_consumption_channel, self.water_consumption[timestep])

        if self.config.predictive_control:
            last_forecast_timestep = int(timestep + 24 * 3600 / self.my_simulation_parameters.seconds_per_timestep)
            if last_forecast_timestep > len(self.electricity_consumption):
                last_forecast_timestep = len(self.electricity_consumption)
            demandforecast = self.electricity_consumption[timestep:last_forecast_timestep]
            self.simulation_repository.set_entry(self.Electricity_Demand_Forecast_24h, demandforecast)

    @property
    def car_data_dict(self) -> Dict[str, Any]:
        """The occupancy's raw LPG car report, from its prepared household results.

        The report holds ``car_states``, ``car_locations`` and ``driving_distances``, each a list with one entry per
        household the LoadProfileGenerator computed, and empty lists for a shipped profile, which has no cars. It is
        what :class:`~hisim.components.shared.lpg_car_information.GenericCarInformation` reads
        (:class:`~hisim.components.shared.lpg_car_information.CarDataProvider`), in the run's preparation and in a setup
        that counts the cars before the run, which prepares the occupancy first (``Simulator.prepare_series``).

        Raises:
            SeriesNotPreparedError: if the occupancy's configuration did not pass the preparation phase.
        """
        minute_profiles = self.computed_minute_profiles()
        return {
            "car_states": [minute_profile.car_states for minute_profile in minute_profiles],
            "car_locations": [minute_profile.car_locations for minute_profile in minute_profiles],
            "driving_distances": [minute_profile.driving_distances for minute_profile in minute_profiles],
        }

    @property
    def flexibility_data_dict(self) -> Dict[str, Any]:
        """The flexibility events the LoadProfileGenerator reported, one entry per computed household; empty for a shipped profile.

        Raises:
            SeriesNotPreparedError: if the occupancy's configuration did not pass the preparation phase.
        """
        return {"flexibility": [minute_profile.flexibility for minute_profile in self.computed_minute_profiles()]}

    def computed_minute_profiles(self) -> Tuple[LpgMinuteProfile, ...]:
        """Return the prepared minute profiles of the households the LoadProfileGenerator computed; none for a shipped profile.

        Raises:
            SeriesNotPreparedError: if the occupancy's configuration did not pass the preparation phase.
        """
        minute_profiles = self.prepared_series.results_for(self.component_name, PreparedKind.LPG_HOUSEHOLD_RESULT)
        if self.utsp_config.data_acquisition_mode == LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE:
            return ()
        return minute_profiles

    def write_to_report(self):
        """Adds a report entry for this component."""
        return self.utsp_config.get_string_dict()

    def get_component_kpi_entries(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        occupancy_total_electricity_consumption_in_kilowatt_hour: Optional[float] = None
        occupancy_total_water_consumption_in_liter: Optional[float] = None
        occupancy_total_water_consumption_in_kwh: Optional[float] = None
        list_of_kpi_entries: List[KpiEntry] = []
        for index, output in enumerate(all_outputs):
            if output.component_name == self.component_name:
                if output.field_name == self.ElectricalPowerConsumption and output.unit == lt.Units.WATT:
                    occupancy_total_electricity_consumption_in_watt_series = postprocessing_results.iloc[:, index]
                    occupancy_total_electricity_consumption_in_kilowatt_hour = (
                        KpiHelperClass.compute_total_energy_from_power_timeseries(
                            power_timeseries_in_watt=occupancy_total_electricity_consumption_in_watt_series,
                            time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                        )
                    )
                if output.field_name == self.WaterConsumption and output.unit == lt.Units.LITER:
                    occupancy_total_water_consumption_in_liter = round(sum(postprocessing_results.iloc[:, index]), 1)
                    # calculate warm water energy consumption
                    if occupancy_total_water_consumption_in_liter is not None:
                        # https://www.internetchemie.info/chemie-lexikon/daten/w/wasser-dichtetabelle.php
                        density_water_at_40_degree_celsius_in_kg_per_liter = 0.992
                        drain_water_temperature = HouseholdWarmWaterDemandConfig.freshwater_temperature
                        warm_water_temperature = (
                            HouseholdWarmWaterDemandConfig.ww_temperature_demand
                            - HouseholdWarmWaterDemandConfig.temperature_difference_hot
                        )
                        specific_heat_capacity_of_water_in_watthour_per_kilogram_per_celsius = (
                            PhysicsConfig.get_properties_for_energy_carrier(
                                energy_carrier=lt.LoadTypes.WATER
                            ).specific_heat_capacity_in_watthour_per_kg_per_kelvin
                        )
                        occupancy_total_water_consumption_in_kwh = (
                            1e-3
                            * specific_heat_capacity_of_water_in_watthour_per_kilogram_per_celsius
                            * occupancy_total_water_consumption_in_liter
                            * density_water_at_40_degree_celsius_in_kg_per_liter
                            * (warm_water_temperature - drain_water_temperature)
                        )

        # make kpi entry
        occupancy_total_electricity_consumption_entry = KpiEntry(
            name="Residents' total electricity consumption",
            unit="kWh",
            value=occupancy_total_electricity_consumption_in_kilowatt_hour,
            tag=KpiTagEnumClass.RESIDENTS,
            description=self.component_name,
        )
        occupancy_total_water_consumption_entry = KpiEntry(
            name="Residents' total warm water consumption",
            unit="l",
            value=occupancy_total_water_consumption_in_liter,
            tag=KpiTagEnumClass.RESIDENTS,
            description=self.component_name,
        )
        occupancy_total_water_consumption_energy_entry = KpiEntry(
            name="Residents' total warm water energy consumption",
            unit="kWh",
            value=occupancy_total_water_consumption_in_kwh,
            tag=KpiTagEnumClass.RESIDENTS,
            description=self.component_name,
        )

        list_of_kpi_entries = [
            occupancy_total_electricity_consumption_entry,
            occupancy_total_water_consumption_entry,
            occupancy_total_water_consumption_energy_entry,
        ]
        return list_of_kpi_entries

    @staticmethod
    def get_cost_capex(
        config: UtspLpgConnectorConfig, simulation_parameters: SimulationParameters
    ) -> cp.CapexCostDataClass:  # pylint: disable=unused-argument
        """Returns investment cost, CO2 emissions and lifetime."""
        capex_cost_data_class = cp.CapexCostDataClass.get_default_capex_cost_data_class()
        return capex_cost_data_class

    def get_cost_opex(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, snd write total energy consumption to component-config.

        No electricity costs for components except for Electricity Meter,
        because part of electricity consumption is feed by PV
        """
        consumption_in_kwh: float = 0.0
        for index, output in enumerate(all_outputs):
            if (
                output.component_name == self.component_name
                and output.load_type == lt.LoadTypes.ELECTRICITY
                and output.field_name == self.ElectricalPowerConsumption
                and output.unit == lt.Units.WATT
            ):
                occupancy_total_electricity_consumption_in_watt_series = postprocessing_results.iloc[:, index]
                consumption_in_kwh = KpiHelperClass.compute_total_energy_from_power_timeseries(
                    power_timeseries_in_watt=occupancy_total_electricity_consumption_in_watt_series,
                    time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                )
        emissions_and_cost_factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(
            self.my_simulation_parameters.year, self.my_simulation_parameters.country
        )
        co2_per_unit = emissions_and_cost_factors.electricity_footprint_in_kg_per_kwh
        euro_per_unit = emissions_and_cost_factors.electricity_costs_in_euro_per_kwh
        co2_per_simulated_period_in_kg = consumption_in_kwh * co2_per_unit
        opex_energy_cost_per_simulated_period_in_euro = consumption_in_kwh * euro_per_unit
        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=opex_energy_cost_per_simulated_period_in_euro,
            opex_maintenance_cost_in_euro=0,
            co2_footprint_in_kg=co2_per_simulated_period_in_kg,
            total_consumption_in_kwh=consumption_in_kwh,
            loadtype=lt.LoadTypes.ELECTRICITY,
            kpi_tag=KpiTagEnumClass.RESIDENTS,
        )

        return opex_cost_data_class
