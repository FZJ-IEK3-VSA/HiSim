"""A car with a constant consumption per kilometre, electric or diesel, and its configuration.

The car reads how far it drives from a :class:`hisim.components.car_driving.CarDriving`; where it is, which the charge
controller needs, the controller reads from there too.
"""

from dataclasses import dataclass

# -*- coding: utf-8 -*-
from typing import ClassVar, List, Tuple
import pandas as pd
from dataclasses_json import dataclass_json

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.advanced_ev_battery_bslib import CarBattery
from hisim.components.car_driving import CarDriving
from hisim.component import OpexCostDataClass, CapexCostDataClass
from hisim.config import ConfigBase, ComponentID, DisplayConfig, preset
from hisim.energy_port import EnergyPort
from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig
from hisim.loadtypes import Units, ComponentType

from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions
from hisim.simulationparameters import SimulationParameters
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.economics.facts import CostRelevance

__authors__ = "Johanna Ganglbauer"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt"]
__license__ = ""
__version__ = ""
__maintainer__ = "Johanna Ganglbauer"
__email__ = "johanna.ganglbauer@4wardenergy.at"
__status__ = "development"


@dataclass_json
@dataclass
class CarConfig(ConfigBase):
    """What a car is: its fuel, its consumption per kilometre and its costs.

    Which car of which household drives it is not part of it: that is the configuration of the
    :class:`hisim.components.car_driving.CarDriving` the car reads its distance from.
    """

    MAIN_CLASS = "hisim.components.generic_car.Car"

    #: Consumption per kilometre in kWh/km, CO2 footprint of manufacture in kg and investment cost
    #: in Euro of the electric vehicle :meth:`preset_electric` configures.
    ELECTRIC_VEHICLE: ClassVar[Tuple[float, float, float]] = (0.15, 8899.4, 44498.0)

    #: The same three numbers for a diesel car, where the consumption is litres per kilometre.
    DIESEL_VEHICLE: ClassVar[Tuple[float, float, float]] = (0.06, 9139.3, 32035.0)

    #: Share of the investment cost assumed to be spent on maintenance every year.
    MAINTENANCE_SHARE_OF_INVESTMENT: ClassVar[float] = 0.02

    #: Assumed service life of a car in years, the same for both fuels.
    SERVICE_LIFE_IN_YEARS: ClassVar[float] = 18.0

    component_id: ComponentID
    #: priority of the component in hierachy: the higher the number the lower the priority
    source_weight: int
    #: type of fuel, either Electricity or Diesel
    fuel: lt.LoadTypes
    #: consumption per kilometer driven, either in kWh/km or l/km
    consumption_per_km: float
    #: CO2 footprint of investment in kg
    device_co2_footprint_in_kg: float
    #: cost for investment in Euro
    investment_costs_in_euro: float
    #: lifetime of car in years
    lifetime_in_years: float
    # maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: float
    # subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: float

    @preset(note="an electric car: 0.15 kWh/km, 44,498 EUR")
    @classmethod
    def preset_electric(cls, name: str) -> "CarConfig":
        """The electric vehicle of the HiSim cost database.

        Args:
            name: Instance name of the car.

        Returns:
            The configuration.
        """
        return cls.of_vehicle(name, lt.LoadTypes.ELECTRICITY, cls.ELECTRIC_VEHICLE)

    @preset(note="a diesel car: 0.06 l/km, 32,035 EUR")
    @classmethod
    def preset_diesel(cls, name: str) -> "CarConfig":
        """The diesel car of the HiSim cost database.

        Args:
            name: Instance name of the car.

        Returns:
            The configuration.
        """
        return cls.of_vehicle(name, lt.LoadTypes.DIESEL, cls.DIESEL_VEHICLE)

    @classmethod
    def of_vehicle(cls, name: str, fuel: lt.LoadTypes, vehicle: Tuple[float, float, float]) -> "CarConfig":
        """Return the configuration of one of the two vehicles, its maintenance derived from the investment cost.

        Example: the electric vehicle at 44,498 EUR costs 889.96 EUR a year to maintain.

        Args:
            name: Instance name of the car.
            fuel: What the car runs on.
            vehicle: Its consumption per km, CO2 footprint in kg and investment cost in Euro.

        Returns:
            The configuration, with the source weight 1.
        """
        consumption_per_km, device_co2_footprint_in_kg, investment_costs_in_euro = vehicle
        return cls(
            component_id=ComponentID(name=name),
            source_weight=1,
            fuel=fuel,
            consumption_per_km=consumption_per_km,
            device_co2_footprint_in_kg=device_co2_footprint_in_kg,
            investment_costs_in_euro=investment_costs_in_euro,
            lifetime_in_years=cls.SERVICE_LIFE_IN_YEARS,
            maintenance_costs_in_euro_per_year=cls.MAINTENANCE_SHARE_OF_INVESTMENT * investment_costs_in_euro,
            subsidy_as_percentage_of_investment_costs=0,
        )


class Car(cp.PhysicsComponent):
    """A car with a constant consumption per kilometre.

    It reads the distance it drives in each step from a :class:`hisim.components.car_driving.CarDriving`, on the input
    ``DrivenDistanceInMeter``. Example: 1500 m in a step of 900 s at 0.15 kWh/km are 900 W.

    An electric car takes its electricity from its battery: its input ``ElectricityFromCarBatteryInWatt`` reads the
    battery's discharging power and carries the car's ``CONSUMPTION`` port of vehicle electricity
    (``EnergyBalanceCarrier.VEHICLE_ELECTRICITY``), the electricity that flows from the car battery into the car's
    drive past every meter, so that no electricity meter reads it. Its ``ElectricityOutput``, the electricity it uses
    to drive, is its ``PRODUCTION`` port of driving energy, which leaves the system at the ``driving`` node. The
    energy balance then checks in every step that the battery gave the car what it used. A diesel car declares no
    energy port yet.
    """

    cost_relevance = CostRelevance.PRICED

    # Inputs
    #: The distance the car drives in the step, in m.
    DrivenDistanceInMeter = "DrivenDistanceInMeter"
    #: The power the car's battery discharges into the car, in W (electric car only).
    ElectricityFromCarBatteryInWatt = "ElectricityFromCarBatteryInWatt"

    # Outputs
    FuelConsumption = "FuelConsumption"
    ElectricityOutput = "ElectricityOutput"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: CarConfig,
        my_display_config: DisplayConfig = DisplayConfig(display_in_webtool=True),
    ) -> None:
        """Initializes Car.

        Args:
            my_simulation_parameters: Parameters of the run.
            config: The car's configuration.
            my_display_config: What the webtool and the report show of this component.
        """
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.driven_distance_channel: cp.ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.DrivenDistanceInMeter,
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.METER,
            mandatory=True,
        )

        if self.config.fuel == lt.LoadTypes.ELECTRICITY:
            self.electricity_from_car_battery_channel: cp.ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.ElectricityFromCarBatteryInWatt,
                load_type=lt.LoadTypes.ELECTRICITY,
                unit=lt.Units.WATT,
                mandatory=True,
                # the battery discharges straight into the car's drive, past every meter
                energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY),
            )
            self.electricity_output: cp.ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.ElectricityOutput,
                load_type=lt.LoadTypes.ELECTRICITY,
                unit=lt.Units.WATT,
                postprocessing_flag=[lt.ComponentType.CAR, lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL],
                output_description=(
                    "The electricity the car uses while driving, in W: the metres driven in the step times the "
                    "consumption per kilometre. It is the driving energy the car delivers."
                ),
                energy_port=EnergyPort(
                    lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.DRIVING, environment=lt.EnvironmentNode.DRIVING
                ),
            )
        elif self.config.fuel == lt.LoadTypes.DIESEL:
            self.fuel_consumption: cp.ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.FuelConsumption,
                load_type=lt.LoadTypes.DIESEL,
                unit=lt.Units.LITER,
                postprocessing_flag=[
                    lt.InandOutputType.FUEL_CONSUMPTION,
                    lt.LoadTypes.DIESEL,
                    lt.ComponentType.CAR,
                    lt.OutputPostprocessingRules.DISPLAY_IN_WEBTOOL,
                ],
                output_description="Diesel Consumption of the car while driving [l].",
            )
        self.add_default_connections(self.get_default_connections_from_car_driving())
        if self.config.fuel == lt.LoadTypes.ELECTRICITY:
            self.add_default_connections(self.get_default_connections_from_car_battery())

    @staticmethod
    def get_default_connections_from_car_driving() -> List[cp.ComponentConnection]:
        """The car's connection from its driving: the distance it drives in the step.

        Returns:
            One connection, from :attr:`CarDriving.DrivenDistanceInMeter` to :attr:`DrivenDistanceInMeter`.
        """
        return [cp.ComponentConnection(Car.DrivenDistanceInMeter, CarDriving.get_classname(), CarDriving.DrivenDistanceInMeter)]

    def get_default_connections_from_car_battery(self) -> List[cp.ComponentConnection]:
        """The electric car's connection from its battery: the battery's discharging power is the car's electricity.

        Returns:
            One connection, from :attr:`CarBattery.AcBatteryDischargingPower` to
            :attr:`ElectricityFromCarBatteryInWatt`.
        """
        return [
            cp.ComponentConnection(
                self.ElectricityFromCarBatteryInWatt, CarBattery.get_classname(), CarBattery.AcBatteryDischargingPower
            )
        ]

    def i_save_state(self) -> None:
        """Saves actual state."""
        pass

    def i_restore_state(self) -> None:
        """Restores previous state."""
        pass

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Checks statements."""
        pass

    def i_prepare_simulation(self) -> None:
        """Does nothing: the car has no series of its own."""

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Publishes what the car uses for the distance it drives in the step."""
        driven_distance_in_meter = stsv.get_input_value(self.driven_distance_channel)

        if self.config.fuel == lt.LoadTypes.ELECTRICITY:
            watt_used = (
                driven_distance_in_meter
                * self.config.consumption_per_km
                * (3600 / self.my_simulation_parameters.seconds_per_timestep)
            )  # conversion Wh to W
            stsv.set_output_value(self.electricity_output, watt_used)

        # if not already running: check if activation makes sense
        elif self.config.fuel == lt.LoadTypes.DIESEL:
            liters_used = (
                driven_distance_in_meter * self.config.consumption_per_km * 1e-3
            )  # conversion meter to kilometer
            stsv.set_output_value(self.fuel_consumption, liters_used)

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, consisting of energy and maintenance costs."""
        co2_per_simulated_period_in_kg = None
        consumption_in_kwh: float
        consumption_in_liter: float
        energy_costs_in_euro = 0.0
        for index, output in enumerate(all_outputs):
            if output.component_name == self.component_name:
                if (
                    output.field_name == self.FuelConsumption
                    and output.unit == lt.Units.LITER
                    and output.load_type == lt.LoadTypes.DIESEL
                ):
                    consumption_in_liter = round(sum(postprocessing_results.iloc[:, index]), 1)
                    # heating value: https://nachhaltigmobil.schule/leistung-energie-verbrauch/#:~:text=Benzin%20hat%20einen%20Heizwert%20von,9%2C8%20kWh%20pro%20Liter.
                    heating_value_of_diesel_in_kwh_per_liter = 9.8
                    consumption_in_kwh = heating_value_of_diesel_in_kwh_per_liter * consumption_in_liter

                    emissions_and_cost_factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(
                        self.my_simulation_parameters.year, self.my_simulation_parameters.country
                    )
                    co2_per_unit = emissions_and_cost_factors.diesel_footprint_in_kg_per_l
                    euro_per_unit = emissions_and_cost_factors.diesel_costs_in_euro_per_l

                    energy_costs_in_euro = consumption_in_liter * euro_per_unit
                    co2_per_simulated_period_in_kg = consumption_in_liter * co2_per_unit

                elif (
                    output.field_name == self.ElectricityOutput
                    and output.unit == lt.Units.WATT
                    and output.load_type == lt.LoadTypes.ELECTRICITY
                ):
                    consumption_in_kwh = round(
                        KpiHelperClass.compute_total_energy_from_power_timeseries(
                            power_timeseries_in_watt=postprocessing_results.iloc[:, index],
                            time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                        ),
                        1,
                    )
                    consumption_in_liter = 0
                    # No electricity costs for components except for Electricity Meter, because part of electricity consumption is feed by PV
                    energy_costs_in_euro = 0
                    co2_per_simulated_period_in_kg = 0.0

        if co2_per_simulated_period_in_kg is None:
            raise ValueError("Could not calculate OPEX for Car component.")

        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=energy_costs_in_euro,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=co2_per_simulated_period_in_kg,
            total_consumption_in_kwh=consumption_in_kwh,
            loadtype=self.config.fuel,
            kpi_tag=KpiTagEnumClass.CAR,
        )

        return opex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""

        list_of_kpi_entries: List[KpiEntry] = []
        for index, output in enumerate(all_outputs):
            if (
                output.component_name == self.component_name
                and output.field_name == self.ElectricityOutput
                and output.load_type == lt.LoadTypes.ELECTRICITY
            ):
                total_electricity_demand_in_kilowatt_hour = round(
                    KpiHelperClass.compute_total_energy_from_power_timeseries(
                        power_timeseries_in_watt=postprocessing_results.iloc[:, index],
                        time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                    ),
                    1,
                )
                my_kpi_entry = KpiEntry(
                    name="Electricity demand for driving",
                    unit="kWh",
                    value=total_electricity_demand_in_kilowatt_hour,
                    tag=KpiTagEnumClass.CAR,
                    description=self.component_name,
                )
                list_of_kpi_entries.append(my_kpi_entry)
                break
            if (
                output.component_name == self.component_name
                and output.field_name == self.FuelConsumption
                and output.load_type == lt.LoadTypes.DIESEL
                and output.unit == lt.Units.LITER
            ):
                consumption_in_liter = round(sum(postprocessing_results.iloc[:, index]), 1)
                # heating value: https://nachhaltigmobil.schule/leistung-energie-verbrauch/#:~:text=Benzin%20hat%20einen%20Heizwert%20von,9%2C8%20kWh%20pro%20Liter.
                heating_value_of_diesel_in_kwh_per_liter = 9.8
                consumption_in_kwh = round((heating_value_of_diesel_in_kwh_per_liter * consumption_in_liter), 1)

                diesel_demand_in_liter_kpi_entry = KpiEntry(
                    name="Diesel demand for driving",
                    unit="liter",
                    value=consumption_in_liter,
                    tag=KpiTagEnumClass.CAR,
                    description=self.component_name,
                )
                list_of_kpi_entries.append(diesel_demand_in_liter_kpi_entry)
                diesel_demand_in_kwh_kpi_entry = KpiEntry(
                    # Distinct from the liter entry above: one component may not emit one KPI
                    # name twice, or every consumer reads only whichever of the two came last.
                    name="Diesel energy demand for driving",
                    unit="kWh",
                    value=consumption_in_kwh,
                    tag=KpiTagEnumClass.CAR,
                    description=self.component_name,
                )
                list_of_kpi_entries.append(diesel_demand_in_kwh_kpi_entry)
                break

        return list_of_kpi_entries

    @staticmethod
    def get_cost_capex(config: CarConfig, simulation_parameters: SimulationParameters) -> CapexCostDataClass:
        """Returns investment cost, CO2 emissions and lifetime."""
        # set variables
        component_type = ComponentType.CAR
        kpi_tag = KpiTagEnumClass.CAR
        unit = Units.ANY
        size_of_energy_system = 1

        capex_cost_data_class = CapexComputationHelperFunctions.compute_capex_costs_and_emissions(
            simulation_parameters=simulation_parameters,
            component_type=component_type,
            unit=unit,
            size_of_energy_system=size_of_energy_system,
            config=config,
            kpi_tag=kpi_tag,
        )
        config = CapexComputationHelperFunctions.overwrite_config_values_with_new_capex_values(
            config=config, capex_cost_data_class=capex_cost_data_class
        )
        return capex_cost_data_class

    def write_to_report(self) -> List[str]:
        """Writes Car values to report."""
        return self.config.get_string_dict()
