"""A car with a constant consumption per kilometre, electric or diesel, and its configuration.

The car reads how far it drives from a :class:`hisim.components.car_driving.CarDriving`; where it is, which the charge
controller needs, the controller reads from there too.
"""

from dataclasses import dataclass, field

# -*- coding: utf-8 -*-
from typing import ClassVar, List, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import component as cp, loadtypes as lt
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.physics_constants import PhysicsConfig
from hisim.simulationparameters import SimulationParameters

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
    """What a car is: its fuel and its consumption per kilometre.

    Which car of which household drives it is not part of it: that is the configuration of the
    :class:`hisim.components.car_driving.CarDriving` the car reads its distance from.
    """

    MAIN_CLASS = "hisim.components.generic_car.Car"

    #: Consumption per kilometre in kWh/km of the electric vehicle :meth:`preset_electric` configures.
    ELECTRIC_VEHICLE_CONSUMPTION_PER_KM: ClassVar[float] = 0.15

    #: Consumption per kilometre in l/km of the diesel car :meth:`preset_diesel` configures.
    DIESEL_VEHICLE_CONSUMPTION_PER_KM: ClassVar[float] = 0.06

    #: What a car can run on.
    FUELS: ClassVar[Tuple[lt.LoadTypes, ...]] = (lt.LoadTypes.ELECTRICITY, lt.LoadTypes.DIESEL)

    component_id: ComponentID
    #: priority of the component in hierachy: the higher the number the lower the priority
    source_weight: int
    #: type of fuel, one of :attr:`FUELS`
    fuel: lt.LoadTypes = field(metadata={"enum": [fuel.name for fuel in FUELS]})
    #: consumption per kilometer driven, above 0, in the unit of the fuel: kWh/km for electricity, l/km for diesel
    consumption_per_km: float = field(metadata={"exclusiveMinimum": 0.0})

    def __post_init__(self) -> None:
        """Refuse a fuel no car runs on and a consumption that is not above 0.

        A car of another fuel would have no output and no energy port; one without a positive consumption would publish
        no or negative energy, and its balance would still close.

        Raises:
            ValueError: For a fuel that is not in :attr:`FUELS`, or a consumption per kilometre that is not above 0 or
                not finite (NaN included).
        """
        self.fuel = lt.LoadTypes(self.fuel)
        if self.fuel not in self.FUELS:
            raise ValueError(f"A car runs on {' or '.join(fuel.name for fuel in self.FUELS)}, not on {self.fuel}.")
        if not 0.0 < self.consumption_per_km < float("inf"):
            raise ValueError(f"The consumption per kilometre of a car must be above 0 and finite, not {self.consumption_per_km}.")

    @preset(note="an electric car: 0.15 kWh/km")
    @classmethod
    def preset_electric(cls, name: str) -> "CarConfig":
        """The default electric vehicle configuration.

        Args:
            name: Instance name of the car.

        Returns:
            The configuration.
        """
        return cls.of_vehicle(name, lt.LoadTypes.ELECTRICITY, cls.ELECTRIC_VEHICLE_CONSUMPTION_PER_KM)

    @preset(note="a diesel car: 0.06 l/km")
    @classmethod
    def preset_diesel(cls, name: str) -> "CarConfig":
        """The default diesel car configuration.

        Args:
            name: Instance name of the car.

        Returns:
            The configuration.
        """
        return cls.of_vehicle(name, lt.LoadTypes.DIESEL, cls.DIESEL_VEHICLE_CONSUMPTION_PER_KM)

    @classmethod
    def of_vehicle(cls, name: str, fuel: lt.LoadTypes, consumption_per_km: float) -> "CarConfig":
        """Return the configuration of a vehicle for the given fuel and consumption per km.

        Args:
            name: Instance name of the car.
            fuel: What the car runs on.
            consumption_per_km: Consumption per km (kWh/km for electricity, l/km for diesel).

        Returns:
            The configuration, with the source weight 1.
        """
        return cls(
            component_id=ComponentID(name=name),
            source_weight=1,
            fuel=fuel,
            consumption_per_km=consumption_per_km,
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
    energy balance then checks in every step that the battery gave the car what it used.

    A diesel car buys its fuel at a filling station, past every meter of the house: its output ``DieselPowerInWatt``
    is ``FuelConsumption`` (in litres) times the lower heating value of diesel
    (:attr:`~hisim.physics_constants.PhysicsConfig.DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER`) and carries the
    car's unmetered ``CONSUMPTION`` port of vehicle diesel (``EnergyBalanceCarrier.VEHICLE_DIESEL``) from the
    ``diesel supply`` boundary node. Its ``DrivingPowerInWatt`` is its ``PRODUCTION`` port of driving energy, leaving
    the system at the ``driving`` node.

    Driving energy is what the drive takes, not what arrives at the wheels: the losses of the electric motor and the
    heat of the diesel engine are part of it, because the car knows only its consumption per kilometre. So the diesel
    car of :meth:`CarConfig.preset_diesel` (0.06 l/km, 0.588 kWh/km) shows about four times the driving energy of the
    electric one of :meth:`CarConfig.preset_electric` (0.15 kWh/km) over the same distance.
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
    #: The diesel power the car consumes while driving, in W (diesel car only).
    DieselPowerInWatt = "DieselPowerInWatt"
    #: The power the diesel car's drive takes, in W (diesel car only). Its load type is the fuel's, as that of the
    #: electric car's ``ElectricityOutput`` is electricity; that it is driving energy says its port.
    DrivingPowerInWatt = "DrivingPowerInWatt"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: CarConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initializes Car.

        Args:
            my_simulation_parameters: Parameters of the run.
            config: The car's configuration.
            my_display_config: the name under which the results show this component.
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
                postprocessing_flag=[lt.ComponentType.CAR],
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
                ],
                output_description="Diesel Consumption of the car while driving [l].",
            )
            #: The diesel power, in W, of one litre burnt within one step.
            self.diesel_power_in_watt_per_liter_in_a_step: float = (
                PhysicsConfig.DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER * 3.6e6 / my_simulation_parameters.seconds_per_timestep
            )
            self.diesel_power_channel: cp.ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.DieselPowerInWatt,
                load_type=lt.LoadTypes.DIESEL,
                unit=lt.Units.WATT,
                postprocessing_flag=[lt.ComponentType.CAR],
                output_description=(
                    "The diesel power the car consumes while driving, in W: FuelConsumption in litres times "
                    "the lower heating value of diesel in kWh/l, converted from kWh per step to W."
                ),
                # bought at a filling station past every meter of the house, from 'diesel supply'
                energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.VEHICLE_DIESEL),
            )
            self.driving_power_channel: cp.ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.DrivingPowerInWatt,
                load_type=lt.LoadTypes.DIESEL,
                unit=lt.Units.WATT,
                postprocessing_flag=[lt.ComponentType.CAR],
                output_description=(
                    "The power the diesel car's drive takes while driving, in W: equal to DieselPowerInWatt, "
                    "because the heat of the engine is part of it."
                ),
                energy_port=EnergyPort(
                    lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.DRIVING, environment=lt.EnvironmentNode.DRIVING
                ),
            )
        self.add_default_connections(self.get_default_connections_from_car_driving())
        if self.config.fuel == lt.LoadTypes.ELECTRICITY:
            self.add_default_connections(self.get_default_connections_from_car_battery())

    @staticmethod
    def get_default_connections_from_car_driving() -> List[cp.ComponentConnection]:
        """The car's connection from its driving: the distance it drives in the step.

        Returns:
            One connection, from the output ``DrivenDistanceInMeter`` of ``CarDriving`` to :attr:`DrivenDistanceInMeter`.
        """
        return [cp.ComponentConnection(Car.DrivenDistanceInMeter, "CarDriving", "DrivenDistanceInMeter")]

    def get_default_connections_from_car_battery(self) -> List[cp.ComponentConnection]:
        """The electric car's connection from its battery: the battery's discharging power is the car's electricity.

        Returns:
            One connection, from :attr:`CarBattery.AcBatteryDischargingPower` to
            :attr:`ElectricityFromCarBatteryInWatt`.
        """
        return [
            cp.ComponentConnection(
                self.ElectricityFromCarBatteryInWatt, "CarBattery", "AcBatteryDischargingPower"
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

        elif self.config.fuel == lt.LoadTypes.DIESEL:
            liters_used = (
                driven_distance_in_meter * self.config.consumption_per_km * 1e-3
            )  # conversion meter to kilometer
            diesel_power_in_watt = liters_used * self.diesel_power_in_watt_per_liter_in_a_step
            stsv.set_output_value(self.fuel_consumption, liters_used)
            stsv.set_output_value(self.diesel_power_channel, diesel_power_in_watt)
            stsv.set_output_value(self.driving_power_channel, diesel_power_in_watt)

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
                consumption_in_kwh = round(PhysicsConfig.DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER * consumption_in_liter, 1)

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

    def write_to_report(self) -> List[str]:
        """Writes Car values to report."""
        return self.config.get_string_dict()
