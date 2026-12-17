"""Postprocessing option computes overall consumption, production,self-consumption and injection as well as selfconsumption rate and self-sufficiency rate.

KPis for PV-battery systems in houses:
https://solar.htw-berlin.de/wp-content/uploads/WENIGER-2017-Vergleich-verschiedener-Kennzahlen-zur-Bewertung-von-PV-Batteriesystemen.pdf.
"""

import os
from types import MappingProxyType
from typing import Any, ClassVar, List, Mapping, Tuple, Dict, Optional
from pathlib import Path
import pandas as pd
from hisim.component import ComponentOutput
from hisim.component_wrapper import ComponentWrapper
from hisim.loadtypes import ComponentType, InandOutputType, DistrictNames, Units
from hisim import log
from hisim.components.electricity_meter import ElectricityMeter
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.postprocessing.kpi_computation.kpi_structure import KpiTagEnumClass, KpiEntry, KpiSource, KpiHelperClass
from hisim.postprocessing.kpi_computation.kpi_address import KpiAddress, KpiFinder


class KpiPreparation:
    """Class for generating and calculating key performance indicators."""

    #: The factor from each unit a power column flagged for the electricity KPIs may carry into watt.
    WATT_PER_POWER_UNIT: ClassVar[Mapping[Units, float]] = MappingProxyType({Units.WATT: 1.0, Units.KILOWATT: 1000.0})
    #: The factor from each unit a stored-energy-increase column may carry into watt-hours.
    WATT_HOUR_PER_ENERGY_UNIT: ClassVar[Mapping[Units, float]] = MappingProxyType(
        {Units.WATT_HOUR: 1.0, Units.KWH: 1000.0}
    )
    #: Half the step the total electricity consumption is rounded to, in kWh (it is rounded to one decimal): the most
    #: the rounded total can fall short of the unrounded self-consumption it bounds.
    CONSUMPTION_ROUNDING_IN_KILOWATT_HOUR: ClassVar[float] = 0.05

    def __init__(
        self, post_processing_data_transfer: PostProcessingDataTransfer, building_objects_in_district_list: list
    ):
        """Initialize further variables."""
        self.post_processing_data_transfer = post_processing_data_transfer
        self.building_objects_in_district_list = building_objects_in_district_list
        self.kpi_collection_dict_unsorted: Dict = {}
        #: The tag-sorted collection, ``building -> tag -> key -> entry``; set by ``KpiGenerator``
        #: once every KPI is computed, and read through :attr:`finder`.
        self.kpi_collection_dict_sorted: Optional[Dict[str, Dict[Any, Dict[str, Any]]]] = None
        #: The finder over the sorted collection and the collection object it indexes; rebuilt by
        #: :attr:`finder` only when ``kpi_collection_dict_sorted`` is reassigned.
        self._finder: Optional[KpiFinder] = None
        self._finder_collection: Optional[Dict[str, Dict[Any, Dict[str, Any]]]] = None
        # get important variables
        self.wrapped_components = self.post_processing_data_transfer.wrapped_components
        self.results = self.post_processing_data_transfer.results
        self.all_outputs = self.post_processing_data_transfer.all_outputs
        self.simulation_parameters = self.post_processing_data_transfer.simulation_parameters
        self.get_all_component_kpis(wrapped_components=self.wrapped_components)

    @property
    def finder(self) -> KpiFinder:
        """A :class:`KpiFinder` over the tag-sorted collection, the way to look a KPI up by its fields.

        Built once per collection object: the index is rebuilt when ``kpi_collection_dict_sorted``
        is assigned a new collection, not on every access. The sorted collection is complete when
        it is assigned and is not changed in place afterwards.

        Raises:
            RuntimeError: If the collection has not been sorted yet: the finder reads what
                ``all_kpis.json`` will hold, and a half-built collection is not that.
        """
        if self.kpi_collection_dict_sorted is None:
            raise RuntimeError(
                "The KPI collection is not sorted by tag yet; KpiGenerator sorts it once every KPI "
                "is computed, and only then can it be searched."
            )
        if self._finder is None or self._finder_collection is not self.kpi_collection_dict_sorted:
            self._finder = KpiFinder(self.kpi_collection_dict_sorted)
            self._finder_collection = self.kpi_collection_dict_sorted
        return self._finder

    def filter_results_according_to_postprocessing_flags(
        self,
        all_outputs: List,
        results: pd.DataFrame,
        building_objects_in_district: str,
    ) -> pd.DataFrame:
        """Filter results according to postprocessing flags and get consumption, production, battery charge and battery discharge.

        Also evaluates battery charge and discharge, because it is relevant for self consumption rates.
        To be recognised as production the connected outputs need a postprocessing flag: InandOutputType.ELECTRICITY_PRODUCTION,
        consumption is flagged with either InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED or InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED,
        storage charge/discharge is flagged with InandOutputType.CHARGE_DISCHARGE. For batteries to be considered as wished, they additionally need the
        Component itself as postprocesessing flag: ComponentType.CAR_BATTERY or ComponentType.BATTERY

        A battery's standby draw (``STANDBY_CONSUMPTION`` and ``ComponentType.BATTERY``) is a part of its positive
        charge-discharge power; it is taken out of the battery charge and added to the total consumption, so the
        battery's charging, losses and round trip leave it out while the grid balance keeps it.

        A negative value of a production column is electricity the producer draws, such as a PV inverter's 10 W at
        night: it is added to the total consumption, as the electricity meter nets it against the production. Clipped
        away, it went missing from the consumption, and a battery that covered it showed it as grid injection.

        Every power column is converted from the unit its output declares into W before the columns are summed
        (``WATT_PER_POWER_UNIT``), and every stored-energy column into Wh (``WATT_HOUR_PER_ENERGY_UNIT``), so a
        component publishing kW, such as the transformer, counts at its true size. An output in any other unit
        is refused.
        """

        # initialize columns consumption, production, battery_charge, battery_discharge, storage
        total_consumption_ids = []
        total_production_ids = []
        buildings_production_ids = []
        pv_production_ids = []
        windturbine_production_ids = []
        battery_charge_discharge_ids = []
        battery_standby_ids = []
        battery_stored_energy_increase_ids = []
        buildings_consumption_ids = []

        index: int
        output: ComponentOutput

        for index, output in enumerate(all_outputs):
            # Each output knows the structured identity of the component that produced it, so the
            # building it belongs to is read from that identity instead of being recovered by
            # splitting the runtime name apart.
            if building_objects_in_district == output.building_label:
                if output.postprocessing_flag is not None:
                    if InandOutputType.ELECTRICITY_PRODUCTION in output.postprocessing_flag:
                        total_production_ids.append(index)
                        if ComponentType.PV in output.postprocessing_flag:
                            pv_production_ids.append(index)
                        elif ComponentType.WINDTURBINE in output.postprocessing_flag:
                            windturbine_production_ids.append(index)
                        elif ComponentType.BUILDINGS in output.postprocessing_flag:
                            buildings_production_ids.append(index)
                    if (
                        InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED in output.postprocessing_flag
                        or InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED in output.postprocessing_flag
                    ):
                        if ComponentType.BUILDINGS not in output.postprocessing_flag:
                            total_consumption_ids.append(index)
                            log.information(
                                "Output considered in total electricity consumption "
                                + output.full_name
                                + " "
                                + str(output.unit)
                            )
                        if ComponentType.BUILDINGS in output.postprocessing_flag:
                            buildings_consumption_ids.append(index)
                            log.debug(
                                "Output considered in BUILDINGS electricity consumption "
                                + output.full_name
                                + " "
                                + str(output.unit)
                            )

                    if (
                        InandOutputType.STORED_ENERGY_INCREASE in output.postprocessing_flag
                        and ComponentType.BATTERY in output.postprocessing_flag
                    ):
                        battery_stored_energy_increase_ids.append(index)
                    if (
                        InandOutputType.STANDBY_CONSUMPTION in output.postprocessing_flag
                        and ComponentType.BATTERY in output.postprocessing_flag
                    ):
                        battery_standby_ids.append(index)
                    if InandOutputType.CHARGE_DISCHARGE in output.postprocessing_flag:
                        if ComponentType.BATTERY in output.postprocessing_flag:
                            battery_charge_discharge_ids.append(index)
                        elif ComponentType.CAR_BATTERY in output.postprocessing_flag:
                            total_consumption_ids.append(index)
                            log.debug(
                                "Output considered in total electricity consumption "
                                + output.full_name
                                + " "
                                + str(output.unit)
                            )
                else:
                    continue

        self._refuse_batteries_without_stored_energy_increase(
            all_outputs=all_outputs,
            battery_charge_discharge_ids=battery_charge_discharge_ids,
            battery_stored_energy_increase_ids=battery_stored_energy_increase_ids,
        )
        self._refuse_unpaired_battery_standby(
            all_outputs=all_outputs,
            battery_charge_discharge_ids=battery_charge_discharge_ids,
            battery_standby_ids=battery_standby_ids,
        )

        def in_watt(column_ids: List[int]) -> pd.DataFrame:
            """Return the columns at these positions, each converted from its declared power unit into W."""
            return self._columns_in_unit(results, all_outputs, column_ids, self.WATT_PER_POWER_UNIT, "W")

        result_dataframe = pd.DataFrame()
        production_in_watt = in_watt(total_production_ids)
        building_production_in_watt = in_watt(buildings_production_ids)
        # A producer's negative output is electricity it draws, such as a PV inverter's consumption at night; the meter
        # nets it against the production, so the KPIs count it as consumption rather than drop it.
        # A battery's standby draw is a part of its charge-discharge column; it is consumption, not charging.
        battery_standby_in_watt = (
            in_watt(battery_standby_ids).clip(lower=0).sum(axis=1)
            if battery_standby_ids
            else pd.Series(0.0, index=results.index)
        )
        result_dataframe["total_consumption"] = (
            in_watt(total_consumption_ids).clip(lower=0).sum(axis=1)
            - production_in_watt.clip(upper=0).sum(axis=1)
            + battery_standby_in_watt
        )
        result_dataframe["building_consumption"] = (
            in_watt(buildings_consumption_ids).clip(lower=0).sum(axis=1)
            - building_production_in_watt.clip(upper=0).sum(axis=1)
        )
        result_dataframe["total_production"] = production_in_watt.clip(lower=0).sum(axis=1)
        result_dataframe["building_production"] = building_production_in_watt.clip(lower=0).sum(axis=1)
        result_dataframe["pv_production"] = in_watt(pv_production_ids).clip(lower=0).sum(axis=1)
        result_dataframe["windturbine_production"] = in_watt(windturbine_production_ids).clip(lower=0).sum(axis=1)
        result_dataframe["battery_charge"] = (
            in_watt(battery_charge_discharge_ids).clip(lower=0).sum(axis=1) - battery_standby_in_watt
        ).clip(lower=0.0)
        result_dataframe["battery_discharge"] = in_watt(battery_charge_discharge_ids).clip(upper=0).sum(axis=1) * (-1)
        result_dataframe["battery_stored_energy_increase_in_watt_hour"] = self._columns_in_unit(
            results, all_outputs, battery_stored_energy_increase_ids, self.WATT_HOUR_PER_ENERGY_UNIT, "Wh"
        ).sum(axis=1)

        return result_dataframe

    @staticmethod
    def _refuse_batteries_without_stored_energy_increase(
        all_outputs: List,
        battery_charge_discharge_ids: List[int],
        battery_stored_energy_increase_ids: List[int],
    ) -> None:
        """Refuse a battery whose charging power is counted but whose stored-energy change is not.

        The battery losses are charged minus discharged energy minus the increase of the stored energy
        (:meth:`compute_battery_kpis`). A battery that flags its charging power with ``CHARGE_DISCHARGE`` and
        ``ComponentType.BATTERY`` but publishes no ``STORED_ENERGY_INCREASE`` output would add nothing to the
        stored-energy column, so the energy it holds at the end would silently be booked as lost. The reverse, a
        stored-energy output without a counted charging power, would subtract energy that was never charged.

        Args:
            all_outputs: Every output of the run, in column order.
            battery_charge_discharge_ids: The columns of the batteries' charging power in one building.
            battery_stored_energy_increase_ids: The columns of the batteries' stored-energy increase in that building.

        Raises:
            ValueError: If the components behind the two lists differ.
        """
        charging_batteries = {all_outputs[index].component_name for index in battery_charge_discharge_ids}
        storing_batteries = {all_outputs[index].component_name for index in battery_stored_energy_increase_ids}
        if charging_batteries != storing_batteries:
            raise ValueError(
                "Every battery whose charging power counts in the KPIs (CHARGE_DISCHARGE and BATTERY) must publish "
                "the increase of its stored energy (STORED_ENERGY_INCREASE and BATTERY), and the other way round. "
                f"Charging power only: {sorted(charging_batteries - storing_batteries)}; stored energy only: "
                f"{sorted(storing_batteries - charging_batteries)}."
            )

    @staticmethod
    def _refuse_unpaired_battery_standby(
        all_outputs: List,
        battery_charge_discharge_ids: List[int],
        battery_standby_ids: List[int],
    ) -> None:
        """Refuse a battery that publishes ``STANDBY_CONSUMPTION`` without a paired ``CHARGE_DISCHARGE`` output."""
        charging_batteries = {all_outputs[index].component_name for index in battery_charge_discharge_ids}
        standby_batteries = {all_outputs[index].component_name for index in battery_standby_ids}
        unpaired = standby_batteries - charging_batteries
        if unpaired:
            raise ValueError(
                "Every battery publishing STANDBY_CONSUMPTION must also publish CHARGE_DISCHARGE and BATTERY so "
                f"standby can be subtracted from its charging column. Standby without charging power: {sorted(unpaired)}."
            )

    @staticmethod
    def _columns_in_unit(
        results: pd.DataFrame,
        all_outputs: List,
        column_ids: List[int],
        factor_per_unit: Mapping[Units, float],
        target_unit_symbol: str,
    ) -> pd.DataFrame:
        """Return the chosen result columns, each converted from the unit its output declares into one unit.

        The KPI sums add the flagged columns of different components and then integrate them as watt (or
        watt-hour) series. A column published in kW, such as the transformer's output, has to be scaled by
        1000 first; summed as it stands it would count 1000 times too little. Example: a transformer column of
        10 (kW) with ``WATT_PER_POWER_UNIT`` becomes 10 000 (W).

        Args:
            results: The per-timestep values of every output of the run.
            all_outputs: Every output of the run, in column order; each one's ``unit`` gives its factor.
            column_ids: The positions of the columns to convert.
            factor_per_unit: The factor from each accepted unit into the target unit.
            target_unit_symbol: The target unit's symbol, named in the error message.

        Returns:
            The selected columns in the target unit, in the order of ``column_ids``.

        Raises:
            ValueError: If an output declares a unit the mapping has no factor for: its column cannot be added
                to the others without guessing its scale.
        """
        factors = []
        for index in column_ids:
            output = all_outputs[index]
            if output.unit not in factor_per_unit:
                raise ValueError(
                    f"The output {output.full_name} counts in the electricity KPIs but is published in "
                    f"{output.unit}, which has no conversion to {target_unit_symbol}; accepted units: "
                    f"{sorted(unit.value for unit in factor_per_unit)}."
                )
            factors.append(factor_per_unit[output.unit])
        return pd.DataFrame(results.iloc[:, column_ids]) * factors

    def compute_total_energy_from_power_timeseries(
        self, power_timeseries_in_watt: pd.Series, timeresolution: int
    ) -> float:
        """Computes the energy in kWh from a power timeseries in W."""
        if power_timeseries_in_watt.empty:
            return 0.0

        energy_in_kilowatt_hour = float(power_timeseries_in_watt.sum() * timeresolution / 3.6e6)
        return energy_in_kilowatt_hour

    def compute_electricity_consumption_and_production_and_battery_kpis(
        self,
        result_dataframe: pd.DataFrame,
        building_objects_in_district: str,
        kpi_tag: KpiTagEnumClass,
    ) -> Tuple[float, float, float, float, float]:
        """Compute electricity consumption and production and battery kpis."""

        # sum consumption and production over time
        total_electricity_consumption_in_kilowatt_hour = round(
            self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["total_consumption"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            ),
            1,
        )
        building_electricity_consumption_in_kilowatt_hour = round(
            self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["building_consumption"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            ),
            1,
        )

        total_electricity_production_in_kilowatt_hour = round(
            self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["total_production"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            ),
            1,
        )
        pv_production_in_kilowatt_hour = round(
            self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["pv_production"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            ),
            1,
        )
        windturbine_production_in_kilowatt_hour = round(
            self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["windturbine_production"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            ),
            1,
        )
        building_production_in_kilowatt_hour = round(
            self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["building_production"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            ),
            1,
        )

        # compute battery kpis
        (
            battery_charging_energy_in_kilowatt_hour,
            battery_discharging_energy_in_kilowatt_hour,
            battery_losses_in_kilowatt_hour,
        ) = self.compute_battery_kpis(result_dataframe=result_dataframe)

        # if battery losses are not zero, add to total consumption because this is what is consumed by battery indepently from charging and discharging
        total_electricity_consumption_in_kilowatt_hour = (
            total_electricity_consumption_in_kilowatt_hour + battery_losses_in_kilowatt_hour
        )
        log.debug("Battery losses " + str(battery_losses_in_kilowatt_hour))
        log.debug(
            "Total electricity consumption (battery losses included) "
            + str(total_electricity_consumption_in_kilowatt_hour)
        )

        # make kpi entry
        total_consumtion_entry = KpiEntry(
            name="Total electricity consumption",
            unit="kWh",
            value=total_electricity_consumption_in_kilowatt_hour,
            tag=kpi_tag,
        )

        total_production_entry = KpiEntry(
            name="Total electricity production",
            unit="kWh",
            value=total_electricity_production_in_kilowatt_hour,
            tag=kpi_tag,
        )
        pv_production_entry = KpiEntry(
            name="PV production", unit="kWh", value=pv_production_in_kilowatt_hour, tag=kpi_tag
        )
        windturbine_production_entry = KpiEntry(
            name="Windturbine production", unit="kWh", value=windturbine_production_in_kilowatt_hour, tag=kpi_tag
        )
        if DistrictNames.is_district(building_objects_in_district):
            building_consumption_entry = KpiEntry(
                name="Total building electricity consumption",
                unit="kWh",
                value=building_electricity_consumption_in_kilowatt_hour,
                tag=kpi_tag,
            )

            building_production_entry = KpiEntry(
                name="Building production", unit="kWh", value=building_production_in_kilowatt_hour, tag=kpi_tag
            )
        battery_charging_entry = KpiEntry(
            name="Battery charging energy",
            unit="kWh",
            value=battery_charging_energy_in_kilowatt_hour,
            tag=KpiTagEnumClass.BATTERY,
        )
        battery_discharging_entry = KpiEntry(
            name="Battery discharging energy",
            unit="kWh",
            value=battery_discharging_energy_in_kilowatt_hour,
            tag=KpiTagEnumClass.BATTERY,
        )
        battery_losses_entry = KpiEntry(
            name="Battery losses",
            unit="kWh",
            value=battery_losses_in_kilowatt_hour,
            tag=KpiTagEnumClass.BATTERY,
        )

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[building_objects_in_district].update(
            {
                total_consumtion_entry.name: total_consumtion_entry.to_dict(),
                total_production_entry.name: total_production_entry.to_dict(),
                pv_production_entry.name: pv_production_entry.to_dict(),
                windturbine_production_entry.name: windturbine_production_entry.to_dict(),
                battery_charging_entry.name: battery_charging_entry.to_dict(),
                battery_discharging_entry.name: battery_discharging_entry.to_dict(),
                battery_losses_entry.name: battery_losses_entry.to_dict(),
            }
        )
        if DistrictNames.is_district(building_objects_in_district):
            self.kpi_collection_dict_unsorted[building_objects_in_district].update(
                {
                    building_production_entry.name: building_production_entry.to_dict(),
                    building_consumption_entry.name: building_consumption_entry.to_dict(),
                }
            )

        return (
            total_electricity_consumption_in_kilowatt_hour,
            total_electricity_production_in_kilowatt_hour,
            pv_production_in_kilowatt_hour,
            windturbine_production_in_kilowatt_hour,
            building_production_in_kilowatt_hour,
        )

    @classmethod
    def self_sufficiency_within_rounding(
        cls,
        self_sufficiency_rate_in_percent: float,
        self_consumption_in_kilowatt_hour: float,
        electricity_consumption_in_kilowatt_hour: float,
    ) -> float:
        """Return the self-sufficiency rate, 100 % where it exceeds it only by the rounding of the consumption.

        The self-consumption is the per-step minimum of production and consumption, so it never exceeds the
        consumption; but the consumption it is divided by is rounded to 0.1 kWh, and a run whose production covers
        its consumption in every step can come out a hair above 100 %. For example, 5,272,971.74 kWh self-consumed
        against the same consumption rounded to 5,272,971.7 kWh is 100.0000008 %, which is 100 %. A self-consumption beyond the
        consumption by more than its rounding is a fault of the computation and is refused.

        Args:
            self_sufficiency_rate_in_percent: The self-consumption divided by the rounded consumption, in %.
            self_consumption_in_kilowatt_hour: The self-consumption, in kWh, unrounded.
            electricity_consumption_in_kilowatt_hour: The consumption, in kWh, rounded to one decimal.

        Returns:
            The rate, at most 100 %.

        Raises:
            ValueError: If the self-consumption exceeds the consumption by more than :attr:`CONSUMPTION_ROUNDING_IN_KILOWATT_HOUR`.
        """
        if self_sufficiency_rate_in_percent <= 100:
            return self_sufficiency_rate_in_percent
        if self_consumption_in_kilowatt_hour - electricity_consumption_in_kilowatt_hour <= cls.CONSUMPTION_ROUNDING_IN_KILOWATT_HOUR:
            return 100.0
        raise ValueError(
            "The self-sufficiency rate should not be over 100 %. Something is wrong here. Please check your code."
        )

    def compute_self_consumption_injection_self_sufficiency(
        self,
        result_dataframe: pd.DataFrame,
        electricity_production_in_kilowatt_hour: float,
        electricity_consumption_in_kilowatt_hour: float,
        building_objects_in_district: str,
        kpi_tag: KpiTagEnumClass,
    ) -> pd.DataFrame:
        """Computes the self consumption, grid injection, self-sufficiency and battery losses if electricity production is bigger than zero."""

        if electricity_production_in_kilowatt_hour > 0:
            # account for battery
            production_with_battery = result_dataframe["total_production"] + result_dataframe["battery_discharge"]
            consumption_with_battery = result_dataframe["total_consumption"] + result_dataframe["battery_charge"]

            # evaluate injection and sum over time
            grid_injection_series_in_watt: pd.Series = production_with_battery - consumption_with_battery

            # evaluate self consumption and immidiately sum over time
            # battery is charged (counting to consumption) and discharged (counting to production)
            # -> only one direction can be counted, otherwise the self-consumption can be greater than 100.
            # Here the production side is counted (battery_discharge).
            self_consumption_series_in_watt: pd.Series = (
                pd.concat(
                    (
                        production_with_battery[production_with_battery <= result_dataframe["total_consumption"]],
                        result_dataframe["total_consumption"][
                            result_dataframe["total_consumption"] < production_with_battery
                        ],
                    )
                )
                .groupby(level=0)
                .sum()
            )

            grid_injection_in_kilowatt_hour = self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=grid_injection_series_in_watt[grid_injection_series_in_watt > 0],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            )

            self_consumption_in_kilowatt_hour = self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=self_consumption_series_in_watt,
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            )

            # compute self consumption rate and autarkie rate. A system can produce without
            # consuming anything -- a bare generation chain feeding a converter, like the
            # electrolyzer setup -- and a rate over zero consumption would raise a
            # ZeroDivisionError; it is reported as zero, matching the no-production branch below.
            self_consumption_rate_in_percent = 100 * (
                self_consumption_in_kilowatt_hour / electricity_production_in_kilowatt_hour
            )
            self_sufficiency_rate_in_percent = (
                100 * (self_consumption_in_kilowatt_hour / electricity_consumption_in_kilowatt_hour)
                if electricity_consumption_in_kilowatt_hour > 0
                else 0
            )
            self_sufficiency_rate_in_percent = self.self_sufficiency_within_rounding(
                self_sufficiency_rate_in_percent, self_consumption_in_kilowatt_hour, electricity_consumption_in_kilowatt_hour
            )

        else:
            self_consumption_series_in_watt = pd.Series([])
            grid_injection_series_in_watt = pd.Series([])
            self_consumption_in_kilowatt_hour = 0
            grid_injection_in_kilowatt_hour = 0
            self_consumption_rate_in_percent = 0
            self_sufficiency_rate_in_percent = 0

        # add injection and self-consumption timeseries to result dataframe
        result_dataframe["self_consumption_in_watt"] = self_consumption_series_in_watt
        result_dataframe["grid_injection_in_watt"] = grid_injection_series_in_watt

        # make kpi entry
        grid_injection_entry = KpiEntry(
            name="Grid injection of electricity", unit="kWh", value=grid_injection_in_kilowatt_hour, tag=kpi_tag
        )
        self_consumption_entry = KpiEntry(
            name="Self-consumption of electricity", unit="kWh", value=self_consumption_in_kilowatt_hour, tag=kpi_tag
        )
        self_consumption_rate_entry = KpiEntry(
            name="Self-consumption rate of electricity", unit="%", value=self_consumption_rate_in_percent, tag=kpi_tag
        )
        self_sufficiency_rate_entry = KpiEntry(
            name="Self-sufficiency rate of electricity", unit="%", value=self_sufficiency_rate_in_percent, tag=kpi_tag
        )

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[building_objects_in_district].update(
            {
                grid_injection_entry.name: grid_injection_entry.to_dict(),
                self_consumption_entry.name: self_consumption_entry.to_dict(),
                self_consumption_rate_entry.name: self_consumption_rate_entry.to_dict(),
                self_sufficiency_rate_entry.name: self_sufficiency_rate_entry.to_dict(),
            }
        )
        return result_dataframe

    def compute_battery_kpis(self, result_dataframe: pd.DataFrame) -> Tuple[float, float, float]:
        """Return the batteries' charged energy, discharged energy and losses over the run, in kWh.

        The losses are the charged minus the discharged energy minus the increase of the stored energy
        (:meth:`KpiHelperClass.compute_storage_losses_in_kilowatt_hour`), so a battery that ends the run fuller than it
        started does not report the energy it still holds as lost, and one that ends emptier does not report the
        energy it held at the start as a negative loss.

        Args:
            result_dataframe: The frame of :meth:`filter_results_according_to_postprocessing_flags`, with the columns
                ``battery_charge`` and ``battery_discharge`` in W and ``battery_stored_energy_increase_in_watt_hour``
                in Wh per step.

        Returns:
            The charged energy, the discharged energy and the losses, in kWh.
        """

        if not result_dataframe["battery_charge"].empty:
            battery_charging_energy_in_kilowatt_hour = self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["battery_charge"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            )
            battery_discharging_energy_in_kilowatt_hour = self.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=result_dataframe["battery_discharge"],
                timeresolution=self.simulation_parameters.seconds_per_timestep,
            )
            stored_energy_increase_in_kilowatt_hour = (
                float(result_dataframe["battery_stored_energy_increase_in_watt_hour"].sum()) / 1e3
            )
            battery_losses_in_kilowatt_hour = KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
                charged_energy_in_kilowatt_hour=battery_charging_energy_in_kilowatt_hour,
                discharged_energy_in_kilowatt_hour=battery_discharging_energy_in_kilowatt_hour,
                stored_energy_increase_in_kilowatt_hour=stored_energy_increase_in_kilowatt_hour,
            )
        else:
            battery_charging_energy_in_kilowatt_hour = 0.0
            battery_discharging_energy_in_kilowatt_hour = 0.0
            battery_losses_in_kilowatt_hour = 0.0

        return (
            battery_charging_energy_in_kilowatt_hour,
            battery_discharging_energy_in_kilowatt_hour,
            battery_losses_in_kilowatt_hour,
        )

    def get_electricity_to_and_from_grid_from_electricity_meter(
        self,
        building_objects_in_district: str,
    ) -> Tuple[Optional[float], Optional[float]]:
        """Get electricity to and from grid from electricity meter."""

        total_energy_from_grid_in_kwh: Optional[float] = None
        total_energy_to_grid_in_kwh: Optional[float] = None
        for kpi_entry in self.kpi_collection_dict_unsorted[building_objects_in_district].values():
            if (
                isinstance(kpi_entry["description"], str)
                and ElectricityMeter.get_classname() in kpi_entry["description"]
            ):
                if kpi_entry["name"] == "Total energy from grid" and kpi_entry["unit"] == "kWh":
                    total_energy_from_grid_in_kwh = kpi_entry["value"]
                elif kpi_entry["name"] == "Total energy to grid" and kpi_entry["unit"] == "kWh":
                    total_energy_to_grid_in_kwh = kpi_entry["value"]
            else:
                continue

        return total_energy_from_grid_in_kwh, total_energy_to_grid_in_kwh

    def compute_relative_electricity_demand(
        self,
        total_electricity_consumption_in_kilowatt_hour: float,
        electricity_from_grid_in_kilowatt_hour: Optional[float],
        building_objects_in_district: str,
        kpi_tag: KpiTagEnumClass,
        name: str = "Relative electricity demand from grid",
    ) -> Optional[float]:
        """Return the relative electricity demand: the electricity bought from the grid per electricity consumed, in %.

        A run that consumes nothing and buys nothing (both round to 0.0 kWh) has no relative demand: the entry is
        emitted with no value, as :meth:`compute_ratio_between_two_values_and_set_as_kpi` does for a total
        consumption of zero, because 0/0 is undefined, not 0 % or 100 %. For example, the simple air conditioner's
        household in a January week neither cools nor consumes. A run that buys electricity it does not count as
        consumed still fails below: that is a consumer the KPIs miss.
        """

        relative_electricity_demand_from_grid_in_percent: Optional[float]
        if electricity_from_grid_in_kilowatt_hour is None or (
            round(electricity_from_grid_in_kilowatt_hour, 1) == 0 and round(total_electricity_consumption_in_kilowatt_hour, 1) == 0
        ):
            relative_electricity_demand_from_grid_in_percent = None
        else:
            relative_electricity_demand_from_grid_in_percent = (
                round(electricity_from_grid_in_kilowatt_hour, 1)
                / round(total_electricity_consumption_in_kilowatt_hour, 1)
                * 100
            )
            if relative_electricity_demand_from_grid_in_percent > 100:
                raise ValueError(
                    "The relative elecricity demand should not be over 100 %. Something is wrong here. Please check your code."
                    f"Electricity from grid {electricity_from_grid_in_kilowatt_hour} kWh, "
                    f"total electricity consumption {total_electricity_consumption_in_kilowatt_hour} kWh."
                )

        # make kpi entry
        relative_electricity_demand_entry = KpiEntry(
            name=name, unit="%", value=relative_electricity_demand_from_grid_in_percent, tag=kpi_tag
        )

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[building_objects_in_district].update(
            {relative_electricity_demand_entry.name: relative_electricity_demand_entry.to_dict()}
        )

        return relative_electricity_demand_from_grid_in_percent

    def compute_self_sufficiency_according_to_solar_htw_berlin(
        self,
        relative_electricity_demand_in_percent: Optional[float],
        building_objects_in_district: str,
        kpi_tag: KpiTagEnumClass,
        name: str = "Self-sufficiency rate according to solar htw berlin",
    ) -> None:
        """Return the self-sufficiency rate according to solar htw berlin.

        https://solar.htw-berlin.de/wp-content/uploads/WENIGER-2017-Vergleich-verschiedener-Kennzahlen-zur-Bewertung-von-PV-Batteriesystemen.pdf.
        """
        if relative_electricity_demand_in_percent is None:
            self_sufficiency_rate_in_percent = None
        else:
            self_sufficiency_rate_in_percent = 100 - relative_electricity_demand_in_percent
            if self_sufficiency_rate_in_percent > 100:
                raise ValueError(
                    "The self-sufficiency rate should not be over 100 %. Something is wrong here. Please check your code. "
                    f"The relative electricity demand is {relative_electricity_demand_in_percent} %. "
                )

        # make kpi entry
        self_sufficiency_rate_entry = KpiEntry(name=name, unit="%", value=self_sufficiency_rate_in_percent, tag=kpi_tag)

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[building_objects_in_district].update(
            {self_sufficiency_rate_entry.name: self_sufficiency_rate_entry.to_dict()}
        )

    def compute_self_consumption_rate_according_to_solar_htw_berlin(
        self,
        total_electricity_production_in_kilowatt_hour: float,
        electricity_to_grid_in_kilowatt_hour: Optional[float],
        building_objects_in_district: str,
        kpi_tag: KpiTagEnumClass,
        name: str = "Self-consumption rate according to solar htw berlin",
    ) -> None:
        """Return self-consumption according to solar htw berlin.

        https://solar.htw-berlin.de/wp-content/uploads/WENIGER-2017-Vergleich-verschiedener-Kennzahlen-zur-Bewertung-von-PV-Batteriesystemen.pdf.
        https://academy.dualsun.com/hc/en-us/articles/360018456939-How-is-the-self-consumption-rate-calculated-on-MyDualSun.
        """
        if electricity_to_grid_in_kilowatt_hour is None or total_electricity_production_in_kilowatt_hour == 0:
            self_consumption_rate_in_percent = None
        else:
            self_consumption_rate_in_percent = (
                (total_electricity_production_in_kilowatt_hour - electricity_to_grid_in_kilowatt_hour)
                / total_electricity_production_in_kilowatt_hour
                * 100
            )
            if self_consumption_rate_in_percent > 100:
                raise ValueError(
                    "The self-consumption rate should not be over 100 %. Something is wrong here. Please check your code."
                    f"Electricity to grid {electricity_to_grid_in_kilowatt_hour} kWh, "
                    f"total electricity production {total_electricity_production_in_kilowatt_hour} kWh."
                )

        # make kpi entry
        self_consumption_rate_entry = KpiEntry(
            name=name,
            unit="%",
            value=self_consumption_rate_in_percent,
            tag=kpi_tag,
        )

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[building_objects_in_district].update(
            {self_consumption_rate_entry.name: self_consumption_rate_entry.to_dict()}
        )

    def compute_ratio_between_two_values_and_set_as_kpi(
        self,
        denominator_value: float,
        numerator_value: float,
        kpi_name: str,
        building_objects_in_district: str,
        kpi_tag: KpiTagEnumClass,
    ) -> None:
        """Compute the ratio of two values.

        ratio = denominator / numerator * 100 [%].

        Every caller divides by a total consumption, and a system can legitimately consume nothing:
        a house without residents or generation whose air conditioner stays off on a winter day
        reports a total of zero, and the division ended the KPI run with ZeroDivisionError. The ratio
        there is not zero, it is undefined -- there is nothing for the numerator to be a proportion
        of -- and the entry is emitted with no value, which is what this module already does for a
        self-consumption rate when there is no production
        (:meth:`compute_self_consumption_rate_according_to_solar_htw_berlin`). Substituting zero
        would state a measurement nobody made.
        """
        ratio_in_percent: Optional[float]
        if numerator_value == 0:
            ratio_in_percent = None
        else:
            ratio_in_percent = denominator_value / numerator_value * 100
        # make kpi entry
        ratio_in_percent_entry = KpiEntry(
            name=kpi_name,
            unit="%",
            value=ratio_in_percent,
            tag=kpi_tag,
        )

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[building_objects_in_district].update(
            {ratio_in_percent_entry.name: ratio_in_percent_entry.to_dict()}
        )

    def get_total_energy_self_sufficiency(
        self,
        self_sufficency_rate_for_electricity_in_percent: Optional[float],
        total_electricity_consumption_in_kwh: float,
        gas_demand_from_grid_in_kwh: float,
        total_gas_consumption_in_kwh: float,
        other_fuel_consumption_in_kwh: float,
    ) -> Optional[float]:
        """Calculate self-sufficiency including all energy consumptions for all loadtypes.

        Please note that the fuel meter has a self-sufficiency of 0% (all energy is pruchased).

        Two of the three inputs can legitimately be absent, and this used to assume neither was.
        The electricity rate is ``None`` for a system with no electricity meter, because the grid
        exchange is then unknown -- the two functions that produce it say so deliberately -- and
        multiplying that ``None`` was the TypeError that stopped every meterless setup in
        post-processing. The total consumption is zero for a system that consumes no energy at all,
        and dividing by it is the ZeroDivisionError beside it.

        Both cases mean the same thing: the figure is undefined rather than zero, and the entry is
        emitted without a value. A system whose electricity balance is unknown does not have a
        known total-energy self-sufficiency, and reporting one would be inventing it.
        """
        if self_sufficency_rate_for_electricity_in_percent is None:
            return None
        total_energy_consumption_in_kwh = (
            total_electricity_consumption_in_kwh + total_gas_consumption_in_kwh + other_fuel_consumption_in_kwh
        )
        self_sufficiency_gas_in_percent = (
            (1 - gas_demand_from_grid_in_kwh / total_gas_consumption_in_kwh) * 100
            if total_gas_consumption_in_kwh != 0
            else 0
        )
        self_suffciency_other_fuels_in_percent = 0
        total_self_sufficient_energy_consumption_in_kwh = (
            self_sufficency_rate_for_electricity_in_percent * total_electricity_consumption_in_kwh
            + self_sufficiency_gas_in_percent * total_gas_consumption_in_kwh
            + self_suffciency_other_fuels_in_percent * other_fuel_consumption_in_kwh
        )
        if total_energy_consumption_in_kwh == 0:
            return None
        total_energy_self_sufficiency_in_percent = (
            total_self_sufficient_energy_consumption_in_kwh / total_energy_consumption_in_kwh
        )
        return round(total_energy_self_sufficiency_in_percent, 2)

    @staticmethod
    def _read_cost_table_value(
        cost_df: pd.DataFrame,
        column_name: str,
        preferred_row_name: str,
        fallback_row_name: str,
    ) -> float:
        """Read a cost table value, falling back to global totals if per-building totals are missing."""
        cost_series = cost_df[column_name]
        if preferred_row_name in cost_series.index:
            value = cost_series.loc[preferred_row_name]
        elif fallback_row_name in cost_series.index:
            log.warning(
                f"Cost table row '{preferred_row_name}' is missing. "
                f"Using fallback row '{fallback_row_name}' for column '{column_name}'."
            )
            value = cost_series.loc[fallback_row_name]
        else:
            log.warning(
                f"Cost table rows '{preferred_row_name}' and '{fallback_row_name}' are missing "
                f"for column '{column_name}'. Using 0."
            )
            return 0.0

        if isinstance(value, pd.Series):
            value = value.iloc[0]
        return float(value)

    def read_opex_and_capex_costs_from_results(self, building_object: str) -> None:
        """Get CAPEX and OPEX costs for simulated period.

        This function will read the opex and capex costs from the results.
        """
        # get costs and emissions from electricity meter and gas meter
        electricity_costs_in_euro: float = 0.0
        electricity_co2_in_kg: float = 0.0
        electricity_from_grid_in_kwh: float = 0.0
        gas_costs_in_euro: float = 0.0
        gas_co2_in_kg: float = 0.0
        gas_from_grid_in_kwh: float = 0.0
        total_gas_consumption_in_kwh: float = 0.0
        other_fuel_costs_in_euro: float = 0.0
        other_fuel_co2_in_kg: float = 0.0
        other_fuel_energy_consumption_kwh: float = 0.0

        # Matched on the entry's own "name", never on the collection key: every component KPI's
        # key is qualified with its source component (see keyed_component_entries), so a meter's
        # entries are found by what they are, not by a key that names which meter reported them.
        # Summed rather than assigned, because a building may hold several meters of one tag --
        # an oil and a pellet fuel meter, say -- and each of them now keeps its own entry under a
        # qualified key. Assigning let whichever meter came last stand for all of them, so the
        # building's heating fuel bill was the bill of one arbitrary meter.
        for kpi_entry in self.kpi_collection_dict_unsorted[building_object].values():
            kpi_name = kpi_entry["name"]
            if kpi_entry["tag"] == KpiTagEnumClass.ELECTRICITY_METER.value:
                if kpi_name == "Opex costs of electricity consumption from grid":
                    electricity_costs_in_euro += kpi_entry["value"]
                if kpi_name == "CO2 footprint of electricity consumption from grid":
                    electricity_co2_in_kg += kpi_entry["value"]
                if kpi_name == "Total energy from grid":
                    electricity_from_grid_in_kwh += kpi_entry["value"]

            elif kpi_entry["tag"] == KpiTagEnumClass.GAS_METER.value:
                if kpi_name == "Opex costs of gas consumption from grid":
                    gas_costs_in_euro += kpi_entry["value"]
                if kpi_name == "CO2 footprint of gas consumption from grid":
                    gas_co2_in_kg += kpi_entry["value"]
                if kpi_name == "Total gas demand from grid":
                    gas_from_grid_in_kwh += kpi_entry["value"]
                if kpi_name == "Total gas consumption":
                    total_gas_consumption_in_kwh += kpi_entry["value"]

            elif kpi_entry["tag"] == KpiTagEnumClass.FUEL_METER.value:
                if kpi_name == "OPEX - Energy costs":
                    other_fuel_costs_in_euro += kpi_entry["value"]
                if kpi_name == "OPEX - CO2 Footprint":
                    other_fuel_co2_in_kg += kpi_entry["value"]
                if kpi_name == "Total energy consumption":
                    other_fuel_energy_consumption_kwh += kpi_entry["value"]

        # calculate total energy self-suffciency for gas, heat and electricity
        total_energy_self_sufficiency_in_percent = self.get_total_energy_self_sufficiency(
            self_sufficency_rate_for_electricity_in_percent=self.kpi_collection_dict_unsorted[building_object][
                "Self-sufficiency rate according to solar htw berlin"
            ]["value"],
            total_electricity_consumption_in_kwh=self.kpi_collection_dict_unsorted[building_object][
                "Total electricity consumption"
            ]["value"],
            gas_demand_from_grid_in_kwh=gas_from_grid_in_kwh,
            total_gas_consumption_in_kwh=total_gas_consumption_in_kwh,
            other_fuel_consumption_in_kwh=other_fuel_energy_consumption_kwh,
        )
        # get CAPEX and OPEX costs for simulated period
        capex_results_path = os.path.join(
            self.simulation_parameters.result_directory, "investment_cost_co2_footprint.csv"
        )
        opex_results_path = os.path.join(
            self.simulation_parameters.result_directory, "operational_costs_co2_footprint.csv"
        )

        if Path(opex_results_path).exists():
            opex_df = pd.read_csv(opex_results_path, index_col=0, sep=";")
            log.debug("Opex df " + str(opex_df) + "\n")
            if self.simulation_parameters.multiple_buildings:
                total_maintenance_cost_per_simulated_period = self._read_cost_table_value(
                    cost_df=opex_df,
                    column_name="Maintenance costs for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total",
                    fallback_row_name="Total",
                )
                total_maintenance_cost_per_simulated_period_without_hp = self._read_cost_table_value(
                    cost_df=opex_df,
                    column_name="Maintenance costs for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total_without_heatpump",
                    fallback_row_name="Total_without_heatpump",
                )
                total_maintenance_cost_per_simulated_period_only_hp = self._read_cost_table_value(
                    cost_df=opex_df,
                    column_name="Maintenance costs for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total_only_heatpump",
                    fallback_row_name="Total_only_heatpump",
                )
            if not self.simulation_parameters.multiple_buildings:
                maintenance_column = opex_df["Maintenance costs for simulated period [EUR]"]
                total_maintenance_cost_per_simulated_period = maintenance_column.loc["Total"]
                total_maintenance_cost_per_simulated_period_without_hp = maintenance_column.loc[
                    "Total_without_heatpump"
                ]
                total_maintenance_cost_per_simulated_period_only_hp = maintenance_column.loc["Total_only_heatpump"]
        else:
            log.warning("OPEX-costs for components are not calculated yet. Set PostProcessingOptions.COMPUTE_OPEX")
            total_maintenance_cost_per_simulated_period = 0
            total_maintenance_cost_per_simulated_period_without_hp = 0
            total_maintenance_cost_per_simulated_period_only_hp = 0

        if Path(capex_results_path).exists():
            capex_df = pd.read_csv(capex_results_path, index_col=0, sep=";")
            log.debug("Capex df " + str(capex_df) + "\n")
            if self.simulation_parameters.multiple_buildings:
                total_investment_cost_per_simulated_period = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Investment for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total",
                    fallback_row_name="Total",
                )
                # investment minus subsidies
                total_rest_investment_cost_per_simulated_period = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Rest-Investment for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total",
                    fallback_row_name="Total",
                )
                total_rest_investment_cost_upfront = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Rest-Investment [EUR]",
                    preferred_row_name=building_object + "_Total",
                    fallback_row_name="Total",
                )
                total_device_co2_footprint_per_simulated_period = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Device CO2-footprint for simulated period [kg]",
                    preferred_row_name=building_object + "_Total",
                    fallback_row_name="Total",
                )
                total_investment_cost_per_simulated_period_without_hp = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Investment for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total_without_heatpump",
                    fallback_row_name="Total_without_heatpump",
                )
                total_rest_investment_cost_per_simulated_period_without_hp = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Rest-Investment for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total_without_heatpump",
                    fallback_row_name="Total_without_heatpump",
                )
                total_device_co2_footprint_per_simulated_period_without_hp = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Device CO2-footprint for simulated period [kg]",
                    preferred_row_name=building_object + "_Total_without_heatpump",
                    fallback_row_name="Total_without_heatpump",
                )
                total_investment_cost_per_simulated_period_only_hp = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Investment for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total_only_heatpump",
                    fallback_row_name="Total_only_heatpump",
                )
                total_rest_investment_cost_per_simulated_period_only_hp = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Rest-Investment for simulated period [EUR]",
                    preferred_row_name=building_object + "_Total_only_heatpump",
                    fallback_row_name="Total_only_heatpump",
                )
                total_device_co2_footprint_per_simulated_period_only_hp = self._read_cost_table_value(
                    cost_df=capex_df,
                    column_name="Device CO2-footprint for simulated period [kg]",
                    preferred_row_name=building_object + "_Total_only_heatpump",
                    fallback_row_name="Total_only_heatpump",
                )
            if not self.simulation_parameters.multiple_buildings:
                total_investment_cost_per_simulated_period = capex_df["Investment for simulated period [EUR]"].loc[
                    "Total"
                ]
                total_rest_investment_cost_per_simulated_period = capex_df[
                    "Rest-Investment for simulated period [EUR]"
                ].loc["Total"]
                total_rest_investment_cost_upfront = capex_df["Rest-Investment [EUR]"].loc["Total"]
                total_device_co2_footprint_per_simulated_period = capex_df[
                    "Device CO2-footprint for simulated period [kg]"
                ].loc["Total"]
                total_investment_cost_per_simulated_period_without_hp = capex_df[
                    "Investment for simulated period [EUR]"
                ].loc["Total_without_heatpump"]
                total_rest_investment_cost_per_simulated_period_without_hp = capex_df[
                    "Rest-Investment for simulated period [EUR]"
                ].loc["Total_without_heatpump"]
                total_device_co2_footprint_per_simulated_period_without_hp = capex_df[
                    "Device CO2-footprint for simulated period [kg]"
                ].loc["Total_without_heatpump"]
                total_investment_cost_per_simulated_period_only_hp = capex_df[
                    "Investment for simulated period [EUR]"
                ].loc["Total_only_heatpump"]
                total_rest_investment_cost_per_simulated_period_only_hp = capex_df[
                    "Rest-Investment for simulated period [EUR]"
                ].loc["Total_only_heatpump"]
                total_device_co2_footprint_per_simulated_period_only_hp = capex_df[
                    "Device CO2-footprint for simulated period [kg]"
                ].loc["Total_only_heatpump"]
        else:
            log.warning("CAPEX-costs for components are not calculated yet. Set PostProcessingOptions.COMPUTE_CAPEX")
            total_investment_cost_per_simulated_period = 0
            total_rest_investment_cost_per_simulated_period = 0
            total_rest_investment_cost_upfront = 0
            total_device_co2_footprint_per_simulated_period = 0
            total_investment_cost_per_simulated_period_without_hp = 0
            total_rest_investment_cost_per_simulated_period_without_hp = 0
            total_device_co2_footprint_per_simulated_period_without_hp = 0
            total_investment_cost_per_simulated_period_only_hp = 0
            total_rest_investment_cost_per_simulated_period_only_hp = 0
            total_device_co2_footprint_per_simulated_period_only_hp = 0

        # make kpi entry
        total_electricity_costs_entry = KpiEntry(
            name="Costs of grid electricity for simulated period",
            unit="EUR",
            value=electricity_costs_in_euro,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_electricity_co2_footprint_entry = KpiEntry(
            name="CO2 footprint of grid electricity for simulated period",
            unit="kg",
            value=electricity_co2_in_kg,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )
        total_gas_costs_entry = KpiEntry(
            name="Costs of grid gas for simulated period",
            unit="EUR",
            value=gas_costs_in_euro,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_gas_co2_emissions_entry = KpiEntry(
            name="CO2 footprint of grid gas for simulated period",
            unit="kg",
            value=gas_co2_in_kg,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )
        total_other_fuel_heat_costs_entry = KpiEntry(
            name="Costs of other heating fuels for simulated period",
            unit="EUR",
            value=other_fuel_costs_in_euro,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_heat_co2_emissions_entry = KpiEntry(
            name="CO2 footprint of other heating fuels for simulated period",
            unit="kg",
            value=other_fuel_co2_in_kg,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )
        total_energy_self_sufficiency_entry = KpiEntry(
            name="Total energy self-suffiency rate",
            unit="%",
            value=total_energy_self_sufficiency_in_percent,
            tag=(KpiTagEnumClass.GENERAL),
        )
        total_investment_cost_per_simulated_period_entry = KpiEntry(
            name="Investment costs for equipment per simulated period",
            unit="EUR",
            value=total_investment_cost_per_simulated_period,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_rest_investment_cost_per_simulated_period_entry = KpiEntry(
            name="Investment costs for equipment per simulated period minus subsidies",
            unit="EUR",
            value=total_rest_investment_cost_per_simulated_period,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_rest_investment_cost_upfront_entry = KpiEntry(
            name="Investment costs upfront for equipment period minus subsidies",
            unit="EUR",
            value=total_rest_investment_cost_upfront,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_device_co2_footprint_per_simulated_period_entry = KpiEntry(
            name="CO2 footprint for equipment per simulated period",
            unit="kg",
            value=total_device_co2_footprint_per_simulated_period,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )
        total_maintenance_cost_entry = KpiEntry(
            name="Maintenance costs for simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )

        total_energy_cost_entry = KpiEntry(
            name="Energy grid costs for simulated period",
            unit="EUR",
            value=gas_costs_in_euro + electricity_costs_in_euro + other_fuel_costs_in_euro,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_energy_consumption_entry = KpiEntry(
            name="Purchased energy consumption for simulated period",
            unit="kWh",
            value=gas_from_grid_in_kwh + electricity_from_grid_in_kwh + other_fuel_energy_consumption_kwh,
            tag=(KpiTagEnumClass.GENERAL),
        )

        total_cost_entry = KpiEntry(
            name="Total costs for simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period
            + total_rest_investment_cost_per_simulated_period
            + gas_costs_in_euro
            + electricity_costs_in_euro
            + other_fuel_costs_in_euro,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_emissions_entry = KpiEntry(
            name="Total CO2 emissions for simulated period",
            unit="kg",
            value=total_device_co2_footprint_per_simulated_period
            + gas_co2_in_kg
            + electricity_co2_in_kg
            + other_fuel_co2_in_kg,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )

        total_investment_cost_per_simulated_period_without_hp_entry = KpiEntry(
            name="Investment costs for equipment without heatpump per simulated period",
            unit="EUR",
            value=total_investment_cost_per_simulated_period_without_hp,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_rest_investment_cost_per_simulated_period_without_hp_entry = KpiEntry(
            name="Investment costs for equipment without heatpump per simulated period minus subsidies",
            unit="EUR",
            value=total_rest_investment_cost_per_simulated_period_without_hp,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_device_co2_footprint_per_simulated_period_without_hp_entry = KpiEntry(
            name="CO2 footprint for equipment without heatpump per simulated period",
            unit="kg",
            value=total_device_co2_footprint_per_simulated_period_without_hp,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )
        total_maintenance_cost_without_hp_entry = KpiEntry(
            name="Maintenance costs without heatpump for simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_without_hp,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_cost_without_hp_entry = KpiEntry(
            name="Total costs without heatpump for simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_without_hp
            + total_rest_investment_cost_per_simulated_period_without_hp
            + gas_costs_in_euro
            + electricity_costs_in_euro
            + other_fuel_costs_in_euro,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_emissions_without_hp_entry = KpiEntry(
            name="Total CO2 emissions without heatpump for simulated period",
            unit="kg",
            value=total_device_co2_footprint_per_simulated_period_without_hp
            + gas_co2_in_kg
            + electricity_co2_in_kg
            + other_fuel_co2_in_kg,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )

        total_investment_cost_per_simulated_period_only_hp_entry = KpiEntry(
            name="Investment costs for equipment only heatpump per simulated period",
            unit="EUR",
            value=total_investment_cost_per_simulated_period_only_hp,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_rest_investment_cost_per_simulated_period_only_hp_entry = KpiEntry(
            name="Investment costs for equipment only heatpump per simulated period minus subsidies",
            unit="EUR",
            value=total_rest_investment_cost_per_simulated_period_only_hp,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_device_co2_footprint_per_simulated_period_only_hp_entry = KpiEntry(
            name="CO2 footprint for equipment only heatpump per simulated period",
            unit="kg",
            value=total_device_co2_footprint_per_simulated_period_only_hp,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )
        total_maintenance_cost_only_hp_entry = KpiEntry(
            name="Maintenance costs only heatpump for simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_only_hp,
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_cost_only_hp_entry = KpiEntry(
            name="Total costs only heatpump for simulated period",
            unit="EUR",
            value=(
                total_maintenance_cost_per_simulated_period_only_hp
                + total_rest_investment_cost_per_simulated_period_only_hp
            ),
            tag=(
                KpiTagEnumClass.COSTS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.COSTS_DISTRICT_GRID
            ),
        )
        total_emissions_only_hp_entry = KpiEntry(
            name="Total CO2 emissions only heatpump for simulated period",
            unit="kg",
            value=total_device_co2_footprint_per_simulated_period_only_hp,
            tag=(
                KpiTagEnumClass.EMISSIONS
                if not DistrictNames.is_district(building_object)
                else KpiTagEnumClass.EMISSIONS_DISTRICT_GRID
            ),
        )

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[building_object].update(
            {
                total_electricity_costs_entry.name: total_electricity_costs_entry.to_dict(),
                total_electricity_co2_footprint_entry.name: total_electricity_co2_footprint_entry.to_dict(),
                total_gas_costs_entry.name: total_gas_costs_entry.to_dict(),
                total_gas_co2_emissions_entry.name: total_gas_co2_emissions_entry.to_dict(),
                total_other_fuel_heat_costs_entry.name: total_other_fuel_heat_costs_entry.to_dict(),
                total_heat_co2_emissions_entry.name: total_heat_co2_emissions_entry.to_dict(),
                total_investment_cost_per_simulated_period_entry.name: total_investment_cost_per_simulated_period_entry.to_dict(),
                total_rest_investment_cost_per_simulated_period_entry.name: total_rest_investment_cost_per_simulated_period_entry.to_dict(),
                total_rest_investment_cost_upfront_entry.name: total_rest_investment_cost_upfront_entry.to_dict(),
                total_device_co2_footprint_per_simulated_period_entry.name: total_device_co2_footprint_per_simulated_period_entry.to_dict(),
                total_energy_cost_entry.name: total_energy_cost_entry.to_dict(),
                total_energy_consumption_entry.name: total_energy_consumption_entry.to_dict(),
                total_energy_self_sufficiency_entry.name: total_energy_self_sufficiency_entry.to_dict(),
                total_maintenance_cost_entry.name: total_maintenance_cost_entry.to_dict(),
                total_cost_entry.name: total_cost_entry.to_dict(),
                total_emissions_entry.name: total_emissions_entry.to_dict(),
                total_investment_cost_per_simulated_period_without_hp_entry.name: total_investment_cost_per_simulated_period_without_hp_entry.to_dict(),
                total_rest_investment_cost_per_simulated_period_without_hp_entry.name: total_rest_investment_cost_per_simulated_period_without_hp_entry.to_dict(),
                total_device_co2_footprint_per_simulated_period_without_hp_entry.name: total_device_co2_footprint_per_simulated_period_without_hp_entry.to_dict(),
                total_maintenance_cost_without_hp_entry.name: total_maintenance_cost_without_hp_entry.to_dict(),
                total_cost_without_hp_entry.name: total_cost_without_hp_entry.to_dict(),
                total_emissions_without_hp_entry.name: total_emissions_without_hp_entry.to_dict(),
                total_investment_cost_per_simulated_period_only_hp_entry.name: total_investment_cost_per_simulated_period_only_hp_entry.to_dict(),
                total_rest_investment_cost_per_simulated_period_only_hp_entry.name: total_rest_investment_cost_per_simulated_period_only_hp_entry.to_dict(),
                total_device_co2_footprint_per_simulated_period_only_hp_entry.name: total_device_co2_footprint_per_simulated_period_only_hp_entry.to_dict(),
                total_maintenance_cost_only_hp_entry.name: total_maintenance_cost_only_hp_entry.to_dict(),
                total_cost_only_hp_entry.name: total_cost_only_hp_entry.to_dict(),
                total_emissions_only_hp_entry.name: total_emissions_only_hp_entry.to_dict(),
            }
        )

    def create_overall_district_kpi_collection(self, district_name: str) -> Tuple[
        float,
        float,
        float,
    ]:
        """Overall kpis for districts."""
        electricity_consumption_all_single_buildings_in_kilowatt_hour = 0.0
        electricity_produktion_all_single_buildings_in_kilowatt_hour = 0.0
        self_consumption_all_single_buildings_in_kilowatt_hour = 0.0
        electricity_production_district_in_kilowatt_hour = 0.0
        electricity_consumption_district_in_kilowatt_hour = 0.0
        self_consumption_district_in_kilowatt_hour = 0.0

        for building_objects_in_district in self.building_objects_in_district_list:
            if not DistrictNames.is_district(building_objects_in_district):
                electricity_consumption_all_single_buildings_in_kilowatt_hour += self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Total electricity consumption"]["value"]
                electricity_produktion_all_single_buildings_in_kilowatt_hour += self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Total electricity production"]["value"]
                self_consumption_all_single_buildings_in_kilowatt_hour += self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Self-consumption of electricity"]["value"]

            if DistrictNames.is_district(building_objects_in_district):
                electricity_production_district_in_kilowatt_hour += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district]["Total electricity production"][
                        "value"
                    ]
                    - self.kpi_collection_dict_unsorted[building_objects_in_district]["Building production"]["value"]
                )
                electricity_consumption_district_in_kilowatt_hour += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district]["Total electricity consumption"][
                        "value"
                    ]
                    - self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "Total building electricity consumption"
                    ]["value"]
                )
                self_consumption_district_in_kilowatt_hour += self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Self-consumption of electricity"]["value"]

        overall_production_district_in_kilowatt_hour = (
            electricity_produktion_all_single_buildings_in_kilowatt_hour
            + electricity_production_district_in_kilowatt_hour
        )

        overall_consumption_district_in_kilowatt_hour = (
            electricity_consumption_all_single_buildings_in_kilowatt_hour
            + electricity_consumption_district_in_kilowatt_hour
        )

        overall_self_consumption_district_in_kilowatt_hour = (
            self_consumption_all_single_buildings_in_kilowatt_hour + self_consumption_district_in_kilowatt_hour
        )

        electricity_consumption_all_single_buildings_entry = KpiEntry(
            name="Electricity consumption of all single buildings",
            unit="kWh",
            value=electricity_consumption_all_single_buildings_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        electricity_production_all_single_buildings_entry = KpiEntry(
            name="Electricity production of all single buildings",
            unit="kWh",
            value=electricity_produktion_all_single_buildings_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        self_consumption_all_single_buildings_entry = KpiEntry(
            name="Self-consumption of all single buildings",
            unit="kWh",
            value=self_consumption_all_single_buildings_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        electricity_production_district_entry = KpiEntry(
            name="Electricity production of district without buildings",
            unit="kWh",
            value=electricity_production_district_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        electricity_consumption_district_entry = KpiEntry(
            name="Electricity consumption of district without buildings",
            unit="kWh",
            value=electricity_consumption_district_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        self_consumption_district_entry = KpiEntry(
            name="Self-consumption of district without buildings",
            unit="kWh",
            value=self_consumption_district_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        overall_production_district_entry = KpiEntry(
            name="Overall electricity production in district",
            unit="kWh",
            value=overall_production_district_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        overall_consumption_district_entry = KpiEntry(
            name="Overall electricity consumption in district",
            unit="kWh",
            value=overall_consumption_district_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )
        overall_self_consumption_district_entry = KpiEntry(
            name="Overall self-consumption in district",
            unit="kWh",
            value=overall_self_consumption_district_in_kilowatt_hour,
            tag=KpiTagEnumClass.GENERAL,
        )

        # update kpi collection dict
        self.kpi_collection_dict_unsorted[district_name].update(
            {
                electricity_consumption_all_single_buildings_entry.name: electricity_consumption_all_single_buildings_entry.to_dict(),
                electricity_production_all_single_buildings_entry.name: electricity_production_all_single_buildings_entry.to_dict(),
                self_consumption_all_single_buildings_entry.name: self_consumption_all_single_buildings_entry.to_dict(),
                electricity_production_district_entry.name: electricity_production_district_entry.to_dict(),
                electricity_consumption_district_entry.name: electricity_consumption_district_entry.to_dict(),
                self_consumption_district_entry.name: self_consumption_district_entry.to_dict(),
                overall_production_district_entry.name: overall_production_district_entry.to_dict(),
                overall_consumption_district_entry.name: overall_consumption_district_entry.to_dict(),
                overall_self_consumption_district_entry.name: overall_self_consumption_district_entry.to_dict(),
            }
        )

        return (
            overall_production_district_in_kilowatt_hour,
            overall_consumption_district_in_kilowatt_hour,
            overall_self_consumption_district_in_kilowatt_hour,
        )

    def create_overall_district_costs_collection(self, district_name):
        """Overall kpis for districts."""

        total_investment_cost_for_equipment_per_simulated_period_all_single_buildings = 0.0
        total_investment_cost_per_simulated_period_without_hp_all_single_buildings = 0.0
        total_investment_cost_per_simulated_period_only_hp_all_single_buildings = 0.0
        total_maintenance_cost_per_simulated_period_all_single_buildings = 0.0
        total_maintenance_cost_per_simulated_period_without_hp_all_single_buildings = 0.0
        total_maintenance_cost_per_simulated_period_only_hp_all_single_buildings = 0.0

        total_investment_cost_for_equipment_per_simulated_period_district = 0.0
        total_investment_cost_per_simulated_period_without_hp_district = 0.0
        total_investment_cost_per_simulated_period_only_hp_district = 0.0
        total_maintenance_cost_per_simulated_period_district = 0.0
        total_maintenance_cost_per_simulated_period_without_hp_district = 0.0
        total_maintenance_cost_per_simulated_period_only_hp_district = 0.0

        for building_objects_in_district in self.building_objects_in_district_list:
            if not DistrictNames.is_district(building_objects_in_district):
                total_investment_cost_for_equipment_per_simulated_period_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "Investment costs for equipment per simulated period"
                    ]["value"]
                )

                total_investment_cost_per_simulated_period_without_hp_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "Investment costs for equipment without heatpump per simulated period"
                    ]["value"]
                )

                total_investment_cost_per_simulated_period_only_hp_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "Investment costs for equipment only heatpump per simulated period"
                    ]["value"]
                )

                total_maintenance_cost_per_simulated_period_all_single_buildings += self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Maintenance costs for simulated period"]["value"]

                total_maintenance_cost_per_simulated_period_without_hp_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "Maintenance costs without heatpump for simulated period"
                    ]["value"]
                )

                total_maintenance_cost_per_simulated_period_only_hp_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "Maintenance costs only heatpump for simulated period"
                    ]["value"]
                )

            if DistrictNames.is_district(building_objects_in_district):
                total_investment_cost_for_equipment_per_simulated_period_district = self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Investment costs for equipment per simulated period"]["value"]

                total_investment_cost_per_simulated_period_without_hp_district = self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Investment costs for equipment without heatpump per simulated period"]["value"]

                total_investment_cost_per_simulated_period_only_hp_district = self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Investment costs for equipment only heatpump per simulated period"]["value"]

                total_maintenance_cost_per_simulated_period_district = self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Maintenance costs for simulated period"]["value"]

                total_maintenance_cost_per_simulated_period_without_hp_district = self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Maintenance costs without heatpump for simulated period"]["value"]

                total_maintenance_cost_per_simulated_period_only_hp_district = self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["Maintenance costs only heatpump for simulated period"]["value"]

        overall_investment_cost_for_equipment_per_simulated_period_district = (
            total_investment_cost_for_equipment_per_simulated_period_all_single_buildings
            + total_investment_cost_for_equipment_per_simulated_period_district
        )

        overall_investment_cost_per_simulated_period_without_hp_district = (
            total_investment_cost_per_simulated_period_without_hp_all_single_buildings
            + total_investment_cost_per_simulated_period_without_hp_district
        )

        overall_investment_cost_per_simulated_period_only_hp_district = (
            total_investment_cost_per_simulated_period_only_hp_all_single_buildings
            + total_investment_cost_per_simulated_period_only_hp_district
        )

        overall_maintenance_cost_per_simulated_period_district = (
            total_maintenance_cost_per_simulated_period_all_single_buildings
            + total_maintenance_cost_per_simulated_period_district
        )

        overall_maintenance_cost_per_simulated_period_without_hp_district = (
            total_maintenance_cost_per_simulated_period_without_hp_all_single_buildings
            + total_maintenance_cost_per_simulated_period_without_hp_district
        )

        overall_maintenance_cost_per_simulated_period_only_hp_district = (
            total_maintenance_cost_per_simulated_period_only_hp_all_single_buildings
            + total_maintenance_cost_per_simulated_period_only_hp_district
        )

        total_investment_cost_for_equipment_per_simulated_period_all_single_buildings_entry = KpiEntry(
            name="Total investment costs for equipment for all single buildings per simulated period",
            unit="EUR",
            value=total_investment_cost_for_equipment_per_simulated_period_all_single_buildings,
            tag=KpiTagEnumClass.COSTS,
        )
        total_investment_cost_per_simulated_period_without_hp_all_single_buildings_entry = KpiEntry(
            name="Total investment costs without heatpump for all single buildings per simulated period",
            unit="EUR",
            value=total_investment_cost_per_simulated_period_without_hp_all_single_buildings,
            tag=KpiTagEnumClass.COSTS,
        )
        total_investment_cost_per_simulated_period_only_hp_all_single_buildings_entry = KpiEntry(
            name="Total investment costs only heatpump for all single buildings per simulated period",
            unit="EUR",
            value=total_investment_cost_per_simulated_period_only_hp_all_single_buildings,
            tag=KpiTagEnumClass.COSTS,
        )
        total_maintenance_cost_per_simulated_period_all_single_buildings_entry = KpiEntry(
            name="Total maintenance costs for all single buildings per simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_all_single_buildings,
            tag=KpiTagEnumClass.COSTS,
        )
        total_maintenance_cost_per_simulated_period_without_hp_all_single_buildings_entry = KpiEntry(
            name="Total maintenance costs without heatpump for all single buildings per simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_without_hp_all_single_buildings,
            tag=KpiTagEnumClass.COSTS,
        )
        total_maintenance_cost_per_simulated_period_only_hp_all_single_buildings_entry = KpiEntry(
            name="Total maintenance costs only heatpump for all single buildings per simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_only_hp_all_single_buildings,
            tag=KpiTagEnumClass.COSTS,
        )
        total_investment_cost_for_equipment_per_simulated_period_district_entry = KpiEntry(
            name="Total investment costs for equipment for district without buildings per simulated period",
            unit="EUR",
            value=total_investment_cost_for_equipment_per_simulated_period_district,
            tag=KpiTagEnumClass.COSTS,
        )
        total_investment_cost_per_simulated_period_without_hp_district_entry = KpiEntry(
            name="Total investment costs without heatpump for district per simulated period",
            unit="EUR",
            value=total_investment_cost_per_simulated_period_without_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        total_investment_cost_per_simulated_period_only_hp_district_entry = KpiEntry(
            name="Total investment costs only heatpump for district per simulated period",
            unit="EUR",
            value=total_investment_cost_per_simulated_period_only_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        total_maintenance_cost_per_simulated_period_district_entry = KpiEntry(
            name="Total maintenance costs for district without buildings per simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_district,
            tag=KpiTagEnumClass.COSTS,
        )
        total_maintenance_cost_per_simulated_period_without_hp_district_entry = KpiEntry(
            name="Total maintenance costs without heatpump for district per simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_without_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        total_maintenance_cost_per_simulated_period_only_hp_district_entry = KpiEntry(
            name="Total maintenance costs only heatpump for district per simulated period",
            unit="EUR",
            value=total_maintenance_cost_per_simulated_period_only_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        overall_investment_cost_for_equipment_per_simulated_period_district_entry = KpiEntry(
            name="Overall investment for equipment costs in district per simulated period",
            unit="EUR",
            value=overall_investment_cost_for_equipment_per_simulated_period_district,
            tag=KpiTagEnumClass.COSTS,
        )
        overall_investment_cost_per_simulated_period_without_hp_district_entry = KpiEntry(
            name="Overall investment costs without heatpump in district per simulated period",
            unit="EUR",
            value=overall_investment_cost_per_simulated_period_without_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        overall_investment_cost_per_simulated_period_only_hp_district_entry = KpiEntry(
            name="Overall investment costs only heatpump in district per simulated period",
            unit="EUR",
            value=overall_investment_cost_per_simulated_period_only_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        overall_maintenance_cost_per_simulated_period_district_entry = KpiEntry(
            name="Overall maintenance costs in district per simulated period",
            unit="EUR",
            value=overall_maintenance_cost_per_simulated_period_district,
            tag=KpiTagEnumClass.COSTS,
        )
        overall_maintenance_cost_per_simulated_period_without_hp_district_entry = KpiEntry(
            name="Overall maintenance costs without heatpump in district per simulated period",
            unit="EUR",
            value=overall_maintenance_cost_per_simulated_period_without_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        overall_maintenance_cost_per_simulated_period_only_hp_district_entry = KpiEntry(
            name="Overall maintenance costs only heatpump in district per simulated period",
            unit="EUR",
            value=overall_maintenance_cost_per_simulated_period_only_hp_district,
            tag=KpiTagEnumClass.COSTS,
        )
        entries = [
            total_investment_cost_for_equipment_per_simulated_period_all_single_buildings_entry,
            total_investment_cost_per_simulated_period_without_hp_all_single_buildings_entry,
            total_investment_cost_per_simulated_period_only_hp_all_single_buildings_entry,
            total_maintenance_cost_per_simulated_period_all_single_buildings_entry,
            total_maintenance_cost_per_simulated_period_without_hp_all_single_buildings_entry,
            total_maintenance_cost_per_simulated_period_only_hp_all_single_buildings_entry,
            total_investment_cost_for_equipment_per_simulated_period_district_entry,
            total_investment_cost_per_simulated_period_without_hp_district_entry,
            total_investment_cost_per_simulated_period_only_hp_district_entry,
            total_maintenance_cost_per_simulated_period_district_entry,
            total_maintenance_cost_per_simulated_period_without_hp_district_entry,
            total_maintenance_cost_per_simulated_period_only_hp_district_entry,
            overall_investment_cost_for_equipment_per_simulated_period_district_entry,
            overall_investment_cost_per_simulated_period_without_hp_district_entry,
            overall_investment_cost_per_simulated_period_only_hp_district_entry,
            overall_maintenance_cost_per_simulated_period_district_entry,
            overall_maintenance_cost_per_simulated_period_without_hp_district_entry,
            overall_maintenance_cost_per_simulated_period_only_hp_district_entry,
        ]

        result_dict = {e.name: e.to_dict() for e in entries}
        self.kpi_collection_dict_unsorted[district_name].update(result_dict)

    def create_overall_district_emissions_collection(self, district_name):
        """Overall kpis for districts."""

        total_co2_emissions_for_equipment_per_simulated_period_all_single_buildings = 0.0
        total_co2_emissions_for_equipment_per_simulated_period_without_hp_all_single_buildings = 0.0
        total_co2_emissions_for_equipment_per_simulated_period_only_hp_all_single_buildings = 0.0

        total_co2_emissions_for_equipment_per_simulated_period_district = 0.0
        total_co2_emissions_for_equipment_per_simulated_period_without_hp_district = 0.0
        total_co2_emissions_for_equipment_per_simulated_period_only_hp_district = 0.0

        for building_objects_in_district in self.building_objects_in_district_list:
            if not DistrictNames.is_district(building_objects_in_district):
                total_co2_emissions_for_equipment_per_simulated_period_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "CO2 footprint for equipment per simulated period"
                    ]["value"]
                )

                total_co2_emissions_for_equipment_per_simulated_period_without_hp_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "CO2 footprint for equipment without heatpump per simulated period"
                    ]["value"]
                )

                total_co2_emissions_for_equipment_per_simulated_period_only_hp_all_single_buildings += (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "CO2 footprint for equipment only heatpump per simulated period"
                    ]["value"]
                )

            if DistrictNames.is_district(building_objects_in_district):
                total_co2_emissions_for_equipment_per_simulated_period_district = self.kpi_collection_dict_unsorted[
                    building_objects_in_district
                ]["CO2 footprint for equipment per simulated period"]["value"]

                total_co2_emissions_for_equipment_per_simulated_period_without_hp_district = (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "CO2 footprint for equipment without heatpump per simulated period"
                    ]["value"]
                )

                total_co2_emissions_for_equipment_per_simulated_period_only_hp_district = (
                    self.kpi_collection_dict_unsorted[building_objects_in_district][
                        "CO2 footprint for equipment only heatpump per simulated period"
                    ]["value"]
                )

        overall_co2_emission_for_equipment_per_simulated_period_district = (
            total_co2_emissions_for_equipment_per_simulated_period_all_single_buildings
            + total_co2_emissions_for_equipment_per_simulated_period_district
        )

        overall_co2_emission_per_simulated_period_without_hp_district = (
            total_co2_emissions_for_equipment_per_simulated_period_without_hp_all_single_buildings
            + total_co2_emissions_for_equipment_per_simulated_period_without_hp_district
        )

        overall_co2_emission_per_simulated_period_only_hp_district = (
            total_co2_emissions_for_equipment_per_simulated_period_only_hp_all_single_buildings
            + total_co2_emissions_for_equipment_per_simulated_period_only_hp_district
        )

        total_co2_emissions_per_simulated_period_all_single_buildings_entry = KpiEntry(
            name="CO2 footprint for equipment for all single buildings per simulated period",
            unit="kg",
            value=total_co2_emissions_for_equipment_per_simulated_period_all_single_buildings,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        total_co2_emissions_per_simulated_period_without_hp_all_single_buildings_entry = KpiEntry(
            name="CO2 footprint for equipment without heatpump for all single buildings per simulated period",
            unit="kg",
            value=total_co2_emissions_for_equipment_per_simulated_period_without_hp_all_single_buildings,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        total_co2_emissions_per_simulated_period_only_hp_all_single_buildings_entry = KpiEntry(
            name="CO2 footprint for equipment only heatpump for all single buildings per simulated period",
            unit="kg",
            value=total_co2_emissions_for_equipment_per_simulated_period_only_hp_all_single_buildings,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        total_co2_emissions_for_equipment_per_simulated_period_district_entry = KpiEntry(
            name="CO2 footprint for equipment for district without buildings per simulated period",
            unit="kg",
            value=total_co2_emissions_for_equipment_per_simulated_period_district,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        total_co2_emissions_per_simulated_period_without_hp_district_entry = KpiEntry(
            name="CO2 footprint for equipment without heatpump for district per simulated period",
            unit="kg",
            value=total_co2_emissions_for_equipment_per_simulated_period_without_hp_district,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        total_co2_emissions_per_simulated_period_only_hp_district_entry = KpiEntry(
            name="CO2 footprint for equipment only heatpump for district per simulated period",
            unit="kg",
            value=total_co2_emissions_for_equipment_per_simulated_period_only_hp_district,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        overall_co2_emissions_for_equipment_per_simulated_period_district_entry = KpiEntry(
            name="Overall CO2 footprint for equipment in district per simulated period",
            unit="kg",
            value=overall_co2_emission_for_equipment_per_simulated_period_district,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        overall_co2_emissions_per_simulated_period_without_hp_district_entry = KpiEntry(
            name="Overall CO2 footprint for equipment without heatpump in district per simulated period",
            unit="kg",
            value=overall_co2_emission_per_simulated_period_without_hp_district,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        overall_co2_emissions_per_simulated_period_only_hp_district_entry = KpiEntry(
            name="Overall CO2 footprint for equipment only heatpump in district per simulated period",
            unit="kg",
            value=overall_co2_emission_per_simulated_period_only_hp_district,
            tag=KpiTagEnumClass.EMISSIONS,
        )
        entries = [
            total_co2_emissions_per_simulated_period_all_single_buildings_entry,
            total_co2_emissions_per_simulated_period_without_hp_all_single_buildings_entry,
            total_co2_emissions_per_simulated_period_only_hp_all_single_buildings_entry,
            total_co2_emissions_for_equipment_per_simulated_period_district_entry,
            total_co2_emissions_per_simulated_period_without_hp_district_entry,
            total_co2_emissions_per_simulated_period_only_hp_district_entry,
            overall_co2_emissions_for_equipment_per_simulated_period_district_entry,
            overall_co2_emissions_per_simulated_period_without_hp_district_entry,
            overall_co2_emissions_per_simulated_period_only_hp_district_entry
        ]
        result_dict = {e.name: e.to_dict() for e in entries}
        self.kpi_collection_dict_unsorted[district_name].update(result_dict)

    def create_overall_district_contracting_collection(self, district_name, all_outputs):
        """If buildings are in contracting with district, heatpump costs and emissions are on district side."""

        set_of_buildings_in_contracting = set()
        for building_objekt in self.building_objects_in_district_list:
            for output in all_outputs:
                # The building comes from the output's structured identity; the district token is
                # still looked for inside the component's own name, because a contracted device is
                # marked as such by the name its configuration was given.
                if building_objekt == output.building_label and district_name in (
                    output.component_id.name if output.component_id is not None else output.component_name
                ):
                    set_of_buildings_in_contracting.add(building_objekt)

        if district_name in set_of_buildings_in_contracting:
            set_of_buildings_in_contracting.remove(district_name)
        list_of_buildings_in_contracting = list(set_of_buildings_in_contracting)

        if len(list_of_buildings_in_contracting) == 0:
            pass
        else:
            number_of_building_in_contracting = len(list_of_buildings_in_contracting)

            total_co2_emissions_for_hp_of_building_per_simulated_period_contracting = 0.0
            total_investment_cost_for_hp_of_building_per_simulated_period_contracting = 0.0
            total_maintenance_cost_for_hp_of_building_per_simulated_period_contracting = 0.0

            for building in list_of_buildings_in_contracting:
                total_co2_emissions_for_hp_of_building_per_simulated_period_contracting += (
                    self.kpi_collection_dict_unsorted[building][
                        "CO2 footprint for equipment only heatpump per simulated period"
                    ]["value"]
                )
                total_investment_cost_for_hp_of_building_per_simulated_period_contracting += (
                    self.kpi_collection_dict_unsorted[building][
                        "Investment costs for equipment only heatpump per simulated period"
                    ]["value"]
                )
                total_maintenance_cost_for_hp_of_building_per_simulated_period_contracting += (
                    self.kpi_collection_dict_unsorted[building]["Maintenance costs only heatpump for simulated period"][
                        "value"
                    ]
                )

            total_co2_emissions_of_district_grid_per_simulated_period_contracting = self.kpi_collection_dict_unsorted[
                district_name
            ]["Total CO2 emissions for simulated period"]["value"]

            total_costs_of_district_grid_per_simulated_period_contracting = self.kpi_collection_dict_unsorted[
                district_name
            ]["Total costs for simulated period"]["value"]

            overall_district_cost_contracting = (
                total_costs_of_district_grid_per_simulated_period_contracting
                + total_investment_cost_for_hp_of_building_per_simulated_period_contracting
                + total_maintenance_cost_for_hp_of_building_per_simulated_period_contracting
            )

            overall_district_co2_emissions_contracting = (
                total_co2_emissions_of_district_grid_per_simulated_period_contracting
                + total_co2_emissions_for_hp_of_building_per_simulated_period_contracting
            )

            number_of_building_in_contracting_entry = KpiEntry(
                name="Number of buildings in district contracting",
                unit="-",
                value=number_of_building_in_contracting,
                tag=KpiTagEnumClass.CONTRACTING,
            )

            total_co2_emissions_for_hp_of_building_in_contracting_entry = KpiEntry(
                name="CO2 footprint of hp only of buildings in contracting",
                unit="kg",
                value=total_co2_emissions_for_hp_of_building_per_simulated_period_contracting,
                tag=KpiTagEnumClass.CONTRACTING,
            )

            total_investment_cost_for_hp_of_building_in_contracting_entry = KpiEntry(
                name="Investment cost of hp only of buildings in contracting",
                unit="EUR",
                value=total_investment_cost_for_hp_of_building_per_simulated_period_contracting,
                tag=KpiTagEnumClass.CONTRACTING,
            )

            total_maintenance_cost_for_hp_of_building_contracting_entry = KpiEntry(
                name="Maintenance cost of hp only of buildings in contracting",
                unit="EUR",
                value=total_maintenance_cost_for_hp_of_building_per_simulated_period_contracting,
                tag=KpiTagEnumClass.CONTRACTING,
            )
            overall_district_cost_contracting_entry = KpiEntry(
                name="Overall costs for grid and hp in contracting per simulated period",
                unit="EUR",
                value=overall_district_cost_contracting,
                tag=KpiTagEnumClass.CONTRACTING,
            )
            overall_district_co2_emissions_contracting_entry = KpiEntry(
                name="Overall CO2 footprint for grid and hp in contracting per simulated period",
                unit="kg",
                value=overall_district_co2_emissions_contracting,
                tag=KpiTagEnumClass.CONTRACTING,
            )

            self.kpi_collection_dict_unsorted[district_name].update(
                {
                    number_of_building_in_contracting_entry.name: number_of_building_in_contracting_entry.to_dict(),
                    total_co2_emissions_for_hp_of_building_in_contracting_entry.name: total_co2_emissions_for_hp_of_building_in_contracting_entry.to_dict(),
                    total_investment_cost_for_hp_of_building_in_contracting_entry.name: total_investment_cost_for_hp_of_building_in_contracting_entry.to_dict(),
                    total_maintenance_cost_for_hp_of_building_contracting_entry.name: total_maintenance_cost_for_hp_of_building_contracting_entry.to_dict(),
                    overall_district_cost_contracting_entry.name: overall_district_cost_contracting_entry.to_dict(),
                    overall_district_co2_emissions_contracting_entry.name: overall_district_co2_emissions_contracting_entry.to_dict(),
                }
            )

    def get_all_component_kpis(self, wrapped_components: List[ComponentWrapper]) -> None:
        """Go through all components and get their KPIs if implemented.

        One building's entries are collected first and keyed together at the end, rather than
        inserted one by one, because the key is what tells two components of one class apart:
        keying incrementally by bare name is exactly what made a second same-class instance
        silently overwrite the first (see :meth:`keyed_component_entries`).
        """
        my_component_kpi_entry_list: List[KpiEntry]

        entries_per_building: Dict[str, List[KpiEntry]] = {
            building_objects: [] for building_objects in self.building_objects_in_district_list
        }

        for wrapped_component in wrapped_components:
            my_component = wrapped_component.my_component
            # get KPIs of respective component; the base-class method is the one that fills in
            # each entry's source component, which is what the keying tells instances apart by.
            my_component_kpi_entry_list = my_component.component_kpi_entries(
                all_outputs=self.all_outputs, postprocessing_results=self.results
            )

            if my_component_kpi_entry_list != []:
                # The component's building comes from its structured identity rather than
                # from taking its runtime name apart.
                building_label = my_component.component_id.building_label
                if building_label in entries_per_building:
                    entries_per_building[building_label].extend(my_component_kpi_entry_list)
            else:
                log.debug(
                    "KPI generation for "
                    + my_component.component_name
                    + " was not successful. KPI method is maybe not implemented yet."
                )

        self.kpi_collection_dict_unsorted = {
            building_objects: self.keyed_component_entries(entries)
            for building_objects, entries in entries_per_building.items()
        }

    @staticmethod
    def keyed_component_entries(kpi_entries: List[KpiEntry]) -> Dict[str, Dict]:
        """Keys one building's component KPI entries by name and source (``kpi_address_spec.md``).

        The key is what the report table, the webtool JSON and the flattened golden comparison
        address a KPI by. Every component entry is keyed ``"<name> (<source.name>)"``
        (:meth:`KpiAddress.key_for`), whether or not another component of the building reports the
        same name, so a key is a property of the KPI and never changes when a neighbour is added.
        Two components of one class emit the same entry names -- the two CHPs of the
        ``dynamic_components`` setup both report "Electrical energy produced" -- and the source
        keeps both visible.

        Args:
            kpi_entries: Every component KPI entry of one building object.

        Returns:
            The entries as the collection stores them, ``{key: entry.to_dict()}``.

        Raises:
            ValueError: If an entry carries no source (entries collected through
                :meth:`hisim.component.Component.component_kpi_entries` always do, so that is a
                caller keying entries it built itself), if it carries no tag, if its deprecated
                ``name_of_source_component`` is set and differs from ``source.name`` (an unset one
                is filled from ``source.name``), if two entries name one
                source name with different sources, or if two entries produce one key, which
                means one component emitted the same KPI name twice and no consumer could have
                read both of them.
        """
        sources_by_name: Dict[str, KpiSource] = {}
        keyed: Dict[str, Dict] = {}
        for entry in kpi_entries:
            source = entry.source
            if source is None:
                raise ValueError(
                    f"The component KPI entry '{entry.name}' carries no source. Every component KPI "
                    "entry has to name the component it is reported for; collect entries through "
                    "Component.component_kpi_entries, which stamps it."
                )
            if entry.tag is None:
                raise ValueError(
                    f"The component KPI entry '{entry.name}' of the component '{source.name}' carries no tag. "
                    "Every KPI entry is filed under a KpiTagEnumClass tag; an untagged one would be filed "
                    "under the tag 'None'."
                )
            entry.require_consistent_source(where="Keying a building's component KPIs")
            known = sources_by_name.setdefault(source.name, source)
            if known != source:
                raise ValueError(
                    f"Two KPI entries of one building name the source '{source.name}' with different "
                    f"addresses: {known} and {source}. A component has exactly one source."
                )
            key = KpiAddress.key_for(entry.name, source)
            if key in keyed:
                raise ValueError(
                    f"Two KPI entries of one building key as '{key}'. A component must not emit "
                    "the same KPI name twice, or every consumer would silently read only the "
                    "last one."
                )
            keyed[key] = entry.to_dict()
        return keyed
