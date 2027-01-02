"""Generic electrolyzer and h2 storage module."""

from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Dict, List

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import loadtypes as lt, log
from hisim.component import ComponentInput, ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.energy_ratio import EnergyRatio, EnergyRatioName
from hisim.physics_constants import PhysicsConfig
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class ElectrolyzerWithStorageConfig(ConfigBase):
    """Power band and hydrogen output of the electrolyzer that feeds a hydrogen storage.

    The machine runs between ``min_power`` and ``max_power``, produces between the two
    hydrogen rates in proportion to where in that band it sits, and loses ``waste_energy`` as
    heat nothing in the household uses. The one machine this library states is
    :meth:`preset_standard`::

        ElectrolyzerWithStorageConfig.preset_standard("ElectrolyzerWithStorage")
    """

    MAIN_CLASS = "hisim.components.generic_electrolyzer_and_h2_storage.AdvancedElectrolyzer"

    component_id: ComponentID
    #: Electrical power lost as heat while the machine runs, in W.
    waste_energy: float = 400  # [W]
    #: Lowest electrical power the machine may be run at, in W.
    min_power: float = 1_200  # [W]
    #: Highest electrical power the machine accepts, in W.
    max_power: float = 2_400  # [W]
    #: Part load ``min_power`` corresponds to, in percent of the machine's rating.
    min_power_percent: float = 60  # [%]
    #: Part load ``max_power`` corresponds to, in percent of the machine's rating.
    max_power_percent: float = 100  # [%]
    #: Hydrogen produced at ``min_power``, in normal litres per hour.
    min_hydrogen_production_rate_hour: float = 300  # [Nl/h]
    #: Hydrogen produced at ``max_power``, in normal litres per hour.
    max_hydrogen_production_rate_hour: float = 5000  # [Nl/h]
    #: Pressure the hydrogen leaves at, in bar. Recorded, not simulated.
    pressure_hydrogen_output: float = 30  # [bar]

    @preset(note="the 2.4 kW household machine")
    @classmethod
    def preset_standard(cls, name: str) -> "ElectrolyzerWithStorageConfig":
        """The 2.4 kW household electrolyzer, the only one this module has ever built.

        The field defaults are that machine: 1.2 to 2.4 kW, which is 60 to 100 % of its
        rating, 300 to 5000 normal litres of hydrogen an hour, 400 W of waste heat and 30 bar
        at the outlet. ``standard`` is the name -- the machine names no manufacturer, no
        technology and no catalogue row, and nothing here is derived from the scenario.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            ElectrolyzerWithStorageConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass_json
@dataclass
class ElectrolyzerWithHydrogenStorageConfig(ConfigBase):
    """Capacity, fill and charging rates of the hydrogen tank behind the electrolyzer.

    The tank holds between ``min_capacity`` and ``max_capacity`` kilograms of hydrogen and
    accepts and releases at most the two rates per hour. It starts a simulation half full, the
    component's :attr:`HydrogenStorage.INITIAL_FILL_FRACTION`, which is not a configuration field.
    The one tank this library states is :meth:`preset_standard`::

        ElectrolyzerWithHydrogenStorageConfig.preset_standard("HydrogenStorage")
    """

    MAIN_CLASS = "hisim.components.generic_electrolyzer_and_h2_storage.HydrogenStorage"

    component_id: ComponentID
    #: Hydrogen that always stays in the tank, in kg; withdrawal and losses stop here.
    min_capacity: float = 0  # [kg_H2]
    #: Hydrogen the tank holds when it is full, in kg.
    max_capacity: float = 500  # [kg_H2]
    #: Most hydrogen the tank takes in an hour, in kg/h.
    max_charging_rate_hour: float = 2  # [kg/h]
    #: Most hydrogen the tank gives out in an hour, in kg/h.
    max_discharging_rate_hour: float = 2  # [kg/h]
    #: Electricity spent compressing a kilogram into the tank, in kWh/kg.
    energy_for_charge: float = 0  # [kWh/kg]
    #: Electricity spent releasing a kilogram from the tank, in kWh/kg.
    energy_for_discharge: float = 0  # [kWh/kg]
    #: Share of the stored hydrogen lost per day, in percent.
    loss_factor_per_day: float = 0  # [lost_%/day]

    @preset(note="the 500 kg tank")
    @classmethod
    def preset_standard(cls, name: str) -> "ElectrolyzerWithHydrogenStorageConfig":
        """The 500 kg hydrogen tank, the only one this module has ever built.

        The field defaults are that tank: 500 kg of capacity down to an empty floor, 2 kg an
        hour in and out, and neither compression work nor a daily loss. It starts a simulation
        holding 250 kg, half its capacity (:attr:`HydrogenStorage.INITIAL_FILL_FRACTION`).
        ``standard`` is the name -- a tank of this size names no manufacturer and nothing here is
        derived from the scenario.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            ElectrolyzerWithHydrogenStorageConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class ElectrolyzerSimulation:
    """Electrolyzer simulation class."""

    def __init__(
        self,
        waste_energy: float,
        min_power: float,
        max_power: float,
        min_power_percent: float,
        max_power_percent: float,
        min_hydrogen_production_rate: float,
        max_hydrogen_production_rate: float,
        pressure_hydrogen_output: float,
    ):
        """Initialze the class.

        The electrolyzer converts electrical energy [kWh] into hydrogen [kg]
        It can work in a certain range from x to 100% or be switched off = 0%
        The conversion rate is given by the supplier and is directly used
            maybe a change to efficiency can be made but its just making things more complex with no benefit
        Between the given values, the values are calculated by an interpolation.
            --> If the load curve is linear a fixed factor could be calculated.

        Therefore it has an operational state
        All the min values and  all the max values are connected and the electrolyzer can operate between them.

        The waste energy in electolyzers is not used to provide heat for the households demand
        Output pressure may be used in the future for the
        """
        self.state = 0
        self.min_power = min_power
        self.max_power = max_power
        self.min_power_percent = min_power_percent
        self.max_power_percent = max_power_percent

        self.min_hydrogen_production_rate = min_hydrogen_production_rate
        self.max_hydrogen_production_rate = max_hydrogen_production_rate
        self.min_hydrogen_production_rate_hour = min_hydrogen_production_rate
        self.max_hydrogen_production_rate_hour = max_hydrogen_production_rate
        self.waste_energy = waste_energy
        self.pressure_hydrogen_output = pressure_hydrogen_output  # not used so far
        # Density of green hydrogen is a physical constant (standard conditions);
        # cache it once instead of calling get_properties_for_energy_carrier on every timestep.
        self.hydrogen_density = PhysicsConfig.get_properties_for_energy_carrier(
            energy_carrier=lt.LoadTypes.GREEN_HYDROGEN
        ).density_in_kg_per_m3

    def convert_electricity(self, electricity_input, hydrogen_not_stored):
        """Convert electricity.

        Electricity from electricity distributor (combination of PV, Grid, CHP and demand) will be converted to hydrogen

        Check if electricity input is inside the power range of electrolyzer and eventually subtract the unusable power.
        Calculate the current power level of the electrolyzer in this timestep
        Calculate the current hydrogen output in liter
        Conversion to kg_H2
        calculate the Oxygen output by mass fraction in the water molecule

        :param      electricity_input:      Electricity from electricity distributor [W]
        :return:    hydrogen_output [kg]    Amount of produced hydrogen
                    oxygen_output [kg]      Amount of produced oxygen
                    unused_power [W]        Unused power if electricity_input is outside the operation range
        """

        # interpolation between two points. Future: add input data with higher resolution.. but not provided
        # interpolation for current power level & hydrogen output
        power_level = self.min_power_percent + (100 - self.min_power_percent) * (electricity_input - self.min_power) / (
            self.max_power - self.min_power
        )
        assert self.min_power_percent <= power_level <= self.max_power_percent
        # Nl / s
        hydrogen_output_liter = self.min_hydrogen_production_rate + (
            (self.max_hydrogen_production_rate - self.min_hydrogen_production_rate)
            * (power_level - self.min_power_percent)
            / (self.max_power_percent - self.min_power_percent)
        )
        assert self.min_hydrogen_production_rate <= hydrogen_output_liter <= self.max_hydrogen_production_rate
        # kg/s = l/s / 1000 * kg/m³
        hydrogen_output = (hydrogen_output_liter / 1000) * self.hydrogen_density
        oxygen_output = hydrogen_output * (88.8 / 11.2)

        if hydrogen_not_stored > 0:
            hydrogen_real = hydrogen_output - hydrogen_not_stored
            if hydrogen_real == 0:
                return hydrogen_output, 0, 0, 0
            hydrogen_output_liter_real = hydrogen_real * 1000 / self.hydrogen_density
            power_level_real = self.min_power_percent + (
                hydrogen_output_liter_real - self.min_hydrogen_production_rate
            ) * (self.max_power_percent - self.min_power_percent) / (
                self.max_hydrogen_production_rate - self.min_hydrogen_production_rate
            )
            electricity_input_real = self.min_power + (self.max_power - self.min_power) * (
                power_level_real - self.min_power_percent
            ) / (100 - self.min_power_percent)
            oxygen_output = hydrogen_real * (88.8 / 11.2)

            return (
                hydrogen_output,
                oxygen_output,
                power_level_real,
                electricity_input_real,
            )
        if hydrogen_not_stored < 0:
            log.error("Error")
            raise ValueError("hydrogen was leftover")
        if hydrogen_not_stored == 0:
            electricity_input_real = electricity_input
            return hydrogen_output, oxygen_output, power_level, electricity_input_real

        """
        # if there are more datapoints given
        # power_datapoints [60%, 70%,...,100]
        # output_datapoints [300Nl/h, 350Nl/h, 500Nl/h]

        if power_level in power_datapoints:
            for i in power_datapoints:
                if power_level == power_datapoints[i]:
                    hydrogen_output = output_datapiont[i]
        else:
            # get closest values
            for i in power_datapoints:
                if power_level > power_datapoints[i]:
                    lower_datapoint = i
                if power_level < power_datapoints[i]:
                    upper_datapoint = i
                    break
            # interpolation
            hydrogen_output = output_datapoints[lower_datapoint] + (
                    output_datapoints[upper_datapoint] - output_datapoints[lower_datapoint]) * (
                                      power_datapoints[upper_datapoint] - power_level) / (
                                      power_datapoints[upper_datapoint] - (power_datapoints[lower_datapoint])
        """

        # Water consists out of H2O. The molecular weight is 11.2% Hydrogen and 88.8% Oxygen.
        # This means: From the calculated hydrogen mass, the oxygen mass can be inferred
        # this is just a fun fact and is not needed for simulation
        oxygen_output = hydrogen_output * (88.8 / 11.2)

        return hydrogen_output, oxygen_output, power_level


class AdvancedElectrolyzer(PhysicsComponent):
    """An electrolyzer that turns the electricity it is offered within its power band into hydrogen for a storage.

    Its energy ports: the electricity it uses, ``ElectricityRealNeeded`` (``CONSUMPTION``), the hydrogen it produces,
    ``HydrogenOutput`` in kg/s (``PRODUCTION``, counted by hydrogen's lower heating value: a port on a mass-flow
    channel, :mod:`hisim.contracts.energy_ports`), and the waste heat it states, ``EnergyLosses`` (``LOSS`` of electricity). A
    hydrogen tank that reads ``HydrogenOutput`` through its input ``ChargingHydrogenAmount`` books the same hydrogen
    as received, so the transfer is linked through that wire. The three do not close: the hydrogen rates of the
    configuration are a supplier's two figures, interpolated without regard to the electricity, so a run that uses this
    component fails its energy balance (bead hisim-advanced-electrolyzer-energy-ws1d).
    """

    cost_relevance = CostRelevance.PRICED

    # input
    ElectricityInput = "ElectricityInput"  # W
    HydrogenNotStored = "HydrogenNotStored"  # kg/s
    # output
    WaterDemand = "WaterDemand"  # kg/s
    HydrogenOutput = "HydrogenOutput"  # kg/s
    OxygenOutput = "OxygenOutput"  # kg/s
    EnergyLosses = "EnergyLosses"  # W
    UnusedPower = "UnusedPower"  # W
    ElectrolyzerEfficiency = "ElectrolyzerEfficiency"  # -
    PowerLevel = "PowerLevel"  # %
    ElectricityRealNeeded = "ElectricityRealNeeded"

    #: Hydrogen's lower heating value, in J/kg: the energy of the hydrogen it produces.
    HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = PhysicsConfig.get_properties_for_energy_carrier(
        lt.LoadTypes.GREEN_HYDROGEN
    ).lower_heating_value_in_joule_per_kg

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: ElectrolyzerWithStorageConfig,
        my_display_config: DisplayConfig | None = None,
    ):
        """Initialize the class."""
        if my_display_config is None:
            my_display_config = DisplayConfig()

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        # input
        self.hydrogen_not_stored_channel: ComponentInput = self.add_input(
            self.component_name,
            AdvancedElectrolyzer.HydrogenNotStored,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            True,
        )

        self.electricity_input_channel: ComponentInput = self.add_input(
            self.component_name,
            AdvancedElectrolyzer.ElectricityInput,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            True,
        )
        # output
        self.water_demand_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.WaterDemand,
            lt.LoadTypes.WATER,
            lt.Units.KG_PER_SEC,
            output_description="Water Demand",
        )
        self.hydrogen_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.HydrogenOutput,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            output_description="The hydrogen the electrolyzer produces in the step, in kg/s, >= 0.",
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.HYDROGEN),
        )
        self.oxygen_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.OxygenOutput,
            lt.LoadTypes.OXYGEN,
            lt.Units.KG_PER_SEC,
            output_description="Oxygen Output",
        )
        self.energy_losses_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.EnergyLosses,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description=(
                "The electricity the electrolyzer loses as waste heat in the step, in W, >= 0: its configured waste "
                "power while it runs, else 0."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
        )
        self.unused_power_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.UnusedPower,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description="Unused Power",
        )
        self.electricity_real_needed_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.ElectricityRealNeeded,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            output_description=(
                "The electricity the electrolyzer uses in the step, in W, >= 0: what it is offered minus the power "
                "outside its band or beyond what the storage takes."
            ),
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )

        self.electrolyzer_efficiency_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.ElectrolyzerEfficiency,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Electrolyzer Efficiency",
            aggregation=lt.OutputAggregation.RATIO,
        )
        self.power_level_channel: ComponentOutput = self.add_output(
            self.component_name,
            AdvancedElectrolyzer.PowerLevel,
            lt.LoadTypes.ANY,
            lt.Units.PERCENT,
            output_description="Power Level",
        )

        self.max_power: float = config.max_power
        self.min_power = config.min_power
        self.waste_energy = config.waste_energy
        min_hydrogen_production_rate = config.min_hydrogen_production_rate_hour / 3600  # [Nl/s]
        max_hydrogen_production_rate = config.max_hydrogen_production_rate_hour / 3600  # [Nl/s]

        self.electrolyzer = ElectrolyzerSimulation(
            waste_energy=config.waste_energy,
            min_power=config.min_power,
            max_power=config.max_power,
            min_power_percent=config.min_power_percent,
            max_power_percent=config.max_power_percent,
            min_hydrogen_production_rate=min_hydrogen_production_rate,
            max_hydrogen_production_rate=max_hydrogen_production_rate,
            pressure_hydrogen_output=config.pressure_hydrogen_output,
        )
        self.seconds_per_timestep = my_simulation_parameters.seconds_per_timestep
        self.previous_state = 0

    def write_to_report(self):
        """Write to report."""
        lines = []
        lines.append("CHP operation with constant electical and thermal power: " + self.component_name)
        return lines

    def i_prepare_simulation(self) -> None:
        """Prepares the simulation."""
        pass

    def i_save_state(self):
        """Saves the state."""
        self.previous_state = self.electrolyzer.state

    def i_restore_state(self):
        """Restores the state."""
        self.electrolyzer.state = self.previous_state

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulates the component."""
        electricity_input: float = stsv.get_input_value(self.electricity_input_channel)
        hydrogen_input = stsv.get_input_value(self.hydrogen_not_stored_channel)

        if electricity_input < 0:
            raise Exception("trying to run electrolyzer with negative amount" + str(electricity_input))

        # operations can be skipped if there is no action (electricity_input == 0) in this timestep
        # maybe advance this to electricity_input >= ElectrolyzerConfig.min_power
        hydrogen_output = 0
        oxygen_output = 0
        waste_energy_output: float = 0
        unused_power: float = 0
        power_level = 0
        # the following is already regulated in the electricity distributor

        if electricity_input > self.max_power:
            unused_power = electricity_input - self.max_power
            electricity_input = self.max_power
        elif 0 <= electricity_input < self.min_power:
            unused_power = electricity_input
            electricity_input = 0
        if electricity_input >= self.min_power:
            (
                hydrogen_output,
                oxygen_output,
                power_level,
                electricity_needed,
            ) = self.electrolyzer.convert_electricity(electricity_input, hydrogen_input / self.seconds_per_timestep)
            # the losses ae included in the efficiency providedd by supplyer and are not calculated separately
            waste_energy_output = self.waste_energy
            # unused_hydrogen = charging_amount - hydrogen_input  # add if needed?
            unused_power = unused_power + (electricity_input - electricity_needed)
        electricity_real_needed = stsv.get_input_value(self.electricity_input_channel) - unused_power
        # water is split into these products
        if oxygen_output == 0:
            water_consumption = 0
        else:
            water_consumption = hydrogen_output + oxygen_output
        try:
            # -/- = kg/s * J/kg / W
            electrolyzer_efficiency = hydrogen_output * self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG / electricity_input
            assert self.min_power <= electricity_input <= self.max_power
        except ZeroDivisionError:
            electrolyzer_efficiency = 0
            assert electricity_input < self.min_power

        stsv.set_output_value(self.water_demand_channel, water_consumption)
        stsv.set_output_value(self.hydrogen_output_channel, hydrogen_output)
        stsv.set_output_value(self.oxygen_output_channel, oxygen_output)
        stsv.set_output_value(self.energy_losses_channel, waste_energy_output)

        stsv.set_output_value(self.electricity_real_needed_channel, electricity_real_needed)
        stsv.set_output_value(self.unused_power_channel, unused_power)
        stsv.set_output_value(self.electrolyzer_efficiency_channel, electrolyzer_efficiency)
        stsv.set_output_value(self.power_level_channel, power_level)

    def energy_ratios(self, column: Callable[[str], pd.Series]) -> Dict[EnergyRatioName, EnergyRatio]:
        """Return the hydrogen produced, by its lower heating value, and the electricity used for it."""
        hydrogen_in_watt = column(self.HydrogenOutput) * self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG
        return {EnergyRatioName.CONVERSION: EnergyRatio(hydrogen_in_watt, column(self.ElectricityRealNeeded))}

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublechecks."""
        # alle ausgabewerte die zu überprüfen sind können hiermit fehlerausgabeüberprüft werden
        pass


class HydrogenStorageSimulation:
    """Hydrogen storage simulation class.

    Hydrogen storage to store hydrogen which is produced by the electrolyzer.
    The charging and sometimes discharging of the tank is connected with an electricity (energy) consumption.
    (Compressor, cooling,...). This energy is given by a fixed value which is not related to the actual fill level.
    Losses are related to the fill level and are given in lost%/24h.
    """

    #: Largest withdrawal shortfall treated as floating-point residue rather than a refused request, in kg.
    WITHDRAWAL_TOLERANCE_IN_KG: ClassVar[float] = 1e-9

    def __init__(
        self,
        fill: float,
        max_capacity: float,
        min_capacity: float,
        max_charging_rate: float,
        max_discharging_rate: float,
        energy_to_charge: float,
        energy_to_discharge: float,
        loss_factor: float,
    ):
        """Hold the tank's fill between its floor and its capacity, with its charge and discharge limits.

        The tank has a floor (``min_capacity``), a capacity (``max_capacity``) and a current fill, and a maximum
        charging and discharging rate restrict how fast the fill changes. For example, the 500 kg preset tank with an
        empty floor starts with a fill of 250 kg. The start fill must lie between the floor and the capacity: a tank
        that started outside its own range would report a fill it was never built to hold.

        Args:
            fill: The hydrogen in the tank before the first step, in kg.
            max_capacity: The hydrogen the tank holds when it is full, in kg.
            min_capacity: The hydrogen that always stays in the tank, in kg.
            max_charging_rate: The most hydrogen the tank takes in per second, in kg/s.
            max_discharging_rate: The most hydrogen the tank releases per second, in kg/s.
            energy_to_charge: The electricity spent compressing a kilogram into the tank, in kWh/kg.
            energy_to_discharge: The electricity spent releasing a kilogram from the tank, in kWh/kg.
            loss_factor: The share of the stored hydrogen lost per day, in percent.

        Raises:
            ValueError: If the start fill lies outside the floor and the capacity.
        """
        if not min_capacity <= fill <= max_capacity:
            raise ValueError(
                f"The hydrogen tank's start fill, {fill} kg, lies outside its floor, min_capacity = {min_capacity} kg, "
                f"and its capacity, max_capacity = {max_capacity} kg."
            )
        self.fill = fill
        self.max_capacity = max_capacity
        self.min_capacity = min_capacity
        self.max_charging_rate = max_charging_rate
        self.max_discharging_rate = max_discharging_rate
        self.energy_to_charge = energy_to_charge
        self.energy_to_discharge = energy_to_discharge
        self.loss_factor = loss_factor

        # assert self.max_charging_rate > (ElectrolyzerConfig.max_hydrogen_production_rate / 1000 * PhysicsConfig.hydrogen_density)
        # assert self.max_discharging_rate > chp.CHPConfig.P_total_max / PhysicsConfig.hydrogen_specific_fuel_value_per_kg

    def store(self, hydrogen_input: float, seconds_per_timestep: int) -> Any:
        """Store.

        Notice: Write return statement and the function goes back to to the caller method immediately
        Storage function:
        The maximum possible charging amount is calculated.
        The hydrogen inflow is restricted by this. If its too high the delta cant be stored.

        Calculate the new fill level.
        Possible restrictions due to a full tank:

            Nothing can be loaded.
            Parts of the hydrogen inflow can be loaded.

        Calculate the energy consumption which is needed for the process.

        :param      hydrogen_input:         Hydrogen to the tank [kg_H2]
        :param      seconds_per_timestep:   Seconds in this timestep [s]
        :return:    hydrogen_input [kg]     Amount of hydrogen which was stored in this timestep
                    energy_demand [W]       Consumed Energy for storing
                    delta_not_stored [kg]   Amount of hydrogen which was not stored in this timestep

        """
        max_charging = self.max_charging_rate * seconds_per_timestep

        delta_not_stored: float = 0
        if hydrogen_input > max_charging:
            delta_not_stored = hydrogen_input - max_charging
            hydrogen_input = max_charging

        if self.fill + hydrogen_input < self.max_capacity:
            # fits completely
            self.fill += hydrogen_input
            # W = kg * kWh/kg * 3600_s/h * 1000_1/k / s
            energy_demand = hydrogen_input * self.energy_to_charge * 3600 * 1000 / seconds_per_timestep
            return hydrogen_input, energy_demand, delta_not_stored
        if self.fill >= self.max_capacity:
            # tank is already full
            hydrogen_input = 0
            energy_demand = 0
            # limitation by tanksize and charging rate
            delta_not_stored += hydrogen_input
            return hydrogen_input, energy_demand, delta_not_stored
        if self.fill < self.max_capacity:
            # fits partially
            # returns amount which an be put in
            amount_stored = self.max_capacity - self.fill
            self.fill += amount_stored
            delta_not_stored = hydrogen_input - amount_stored
            energy_demand = amount_stored * self.energy_to_charge * 3600 * 1000 / seconds_per_timestep  # w
            return amount_stored, energy_demand, delta_not_stored
        raise Exception("forgotten case")

    def withdraw(self, hydrogen_output: float, seconds_per_timestep: int) -> Any:
        """Withdraw, releasing at most the hydrogen above the tank's floor.

        Discharging function. Functionality its the reverse of the store function. A request is limited by the
        discharging rate and by the hydrogen held above min_capacity; only the amount actually released leaves the
        fill, and the rest is reported as not released. A shortfall no larger than the floating-point tolerance is
        treated as zero.

        :param      hydrogen_output:        Demand on hydrogen [kg_H2]
        :param      seconds_per_timestep:   Seconds in this timestep [s]
        :return:    amount_released [kg]    Amount of hydrogen which was released in this timestep
                    energy_demand [W]       Consumed Energy for release
                    delta_not_released [kg] Amount of hydrogen which couldn't be released in this timestep
        :raises:    ValueError if the demand is negative. NaN and infinity are caught by the check after the run.
        """
        if hydrogen_output < 0:
            raise ValueError(
                f"Hydrogen withdrawal must be a non-negative amount in kg, not {hydrogen_output}."
            )
        max_discharging = self.max_discharging_rate * seconds_per_timestep
        delta_not_released: float = 0
        if hydrogen_output > max_discharging:
            delta_not_released = hydrogen_output - max_discharging
            hydrogen_output = max_discharging

        available_in_kg = max(0.0, self.fill - self.min_capacity)
        amount_released_in_kg = min(hydrogen_output, available_in_kg)
        self.fill -= amount_released_in_kg
        delta_not_released += hydrogen_output - amount_released_in_kg
        if delta_not_released <= self.WITHDRAWAL_TOLERANCE_IN_KG:
            delta_not_released = 0.0
        energy_demand = amount_released_in_kg * self.energy_to_discharge * 3600 * 1000 / seconds_per_timestep  # W
        return amount_released_in_kg, energy_demand, delta_not_released

    def storage_losses(self, seconds_per_timestep):
        """Storage losses.

        How much hydrogen is lost in the time period:
        Liquid tanks:  evaporation
        Pressure tanks: leakages
        metalhydride:   suppliers say there are no losses (??)

        The losses per day are given in %. This means a full tank has more losses compared to a half full tank.
        First, the given loss factor is converted into the losses in the timestep.
        Losses this timestep are calculated and subtracted from the hydrogen above min_capacity; the floor always
        stays in the tank, so a loss that would reach below it is capped there and only the removed loss is returned.
        :param      seconds_per_timestep:   Seconds in this timestep [s]
        :return:    losses in this timestep in kg
        """
        # conversion from lost_%/24h to lost_%/timestep

        hydrogen_losses_this_timestep = self.loss_factor / 24 * (seconds_per_timestep / 3600)
        # % have to be divided by 100
        losses_without_floor_in_kg = self.fill * (hydrogen_losses_this_timestep / 100)
        available_in_kg = max(0.0, self.fill - self.min_capacity)
        losses_this_timestep = min(losses_without_floor_in_kg, available_in_kg)
        self.fill -= losses_this_timestep
        return losses_this_timestep


class HydrogenStorage(PhysicsComponent):
    """A hydrogen tank: it stores the hydrogen it is offered and releases what is asked of it, within its rates.

    Its energy ports, the hydrogen counted by its lower heating value: the hydrogen it is offered, its input
    ``ChargingHydrogenAmount`` in kg/s (``CONSUMPTION``: a port on a mass-flow channel, :mod:`hisim.contracts.energy_ports`,
    whose peer is the component that hands the hydrogen over, so an electrolyzer's ``HydrogenOutput`` read here is a
    transfer checked through that wire), the hydrogen it hands its consumer, ``HydrogenReleasedInWatt``
    (``PRODUCTION``), the hydrogen it loses, ``HydrogenLossInWatt`` (``LOSS``), and the change of the hydrogen it
    holds from the start to the end of the step, ``StoredEnergyIncreaseInWattHour`` (``STORED_CHANGE``); and the
    electricity it spends compressing and releasing hydrogen, ``HydrogenStorageEnergyDemand`` (``CONSUMPTION``),
    which leaves as heat, ``CompressionLossInWatt`` (``LOSS`` of electricity). Hydrogen offered and asked for in the
    same step passes straight through: the tank stores or releases only the difference, and books what passes through
    as received and as handed on. The release is a new output in W, because the consumer's wire to the tank,
    ``DischargingHydrogenAmountTarget``, carries what the consumer asks for, not what the tank gives it (bead
    hisim-hydrogen-transfer-links-m4tx). A withdrawal above the discharging rate or above the hydrogen held above the
    floor is refused as a whole: the fill stays, nothing is released, no electricity is drawn for it, and
    ``HydrogenNotReleased`` reports the whole request, so the step's hydrogen ports close. Hydrogen offered above the
    charging rate or beyond the capacity is received and not stored, so that step does not close.
    """

    cost_relevance = CostRelevance.PRICED

    #: The lower heating value of hydrogen, in J/kg: the energy the hydrogen ports count per kilogram.
    HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = PhysicsConfig.get_properties_for_energy_carrier(
        lt.LoadTypes.GREEN_HYDROGEN
    ).lower_heating_value_in_joule_per_kg
    #: Seconds per hour, to turn the hydrogen the tank holds, in J, into Wh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    # input
    ChargingHydrogenAmount = "ChargingHydrogenAmount"  # kg/s
    DischargingHydrogenAmountTarget = "DischargingHydrogenAmountTarget"  # kg/s
    # output
    CurrentHydrogenFillLevel = "CurrentHydrogenFillLevelAbsolute"  # kg
    CurrentHydrogenFillLevelPercent = "CurrentHydrogenFillLevelPercent"  # %
    StorageDelta = "StorageDelta"  # kg
    HydrogenNotStored = "HydrogenNotStored"  # kg
    HydrogenNotReleased = "HydrogenNotReleased"  # kg

    HydrogenStorageEnergyDemand = "HydrogenStorageEnergyDemand"  # W
    HydrogenLosses = "HydrogenLosses"  # kg
    DischargingHydrogenAmountReal = "DischargingHydrogenAmountReal"  # kg/s
    #: The hydrogen handed to the consumer in the step by its lower heating value, in W.
    HydrogenReleasedInWatt = "HydrogenReleasedInWatt"
    #: The hydrogen lost from the tank in the step by its lower heating value, in W.
    HydrogenLossInWatt = "HydrogenLossInWatt"
    #: The increase of the hydrogen the tank holds over the step by its lower heating value, in Wh.
    StoredEnergyIncreaseInWattHour = "StoredEnergyIncreaseInWattHour"
    #: The electricity spent compressing and releasing hydrogen, which leaves as heat, in W.
    CompressionLossInWatt = "CompressionLossInWatt"

    #: The share of the usable range, from ``min_capacity`` to ``max_capacity``, that the tank holds before the first
    #: step, dimensionless between 0 and 1: a half-full tank. A run that starts on an empty tank cannot supply its
    #: first hours and one that starts full cannot store its first production; half full, the tank can do either.
    #: For example, the 500 kg preset tank with an empty floor starts with 250 kg.
    INITIAL_FILL_FRACTION: ClassVar[float] = 0.5

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: ElectrolyzerWithHydrogenStorageConfig,
        my_display_config: DisplayConfig | None = None,
    ):
        """Initialize the class."""
        if my_display_config is None:
            my_display_config = DisplayConfig()

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.charging_hydrogen: ComponentInput = self.add_input(
            self.component_name,
            HydrogenStorage.ChargingHydrogenAmount,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            True,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.HYDROGEN),
        )
        self.discharging_hydrogen: ComponentInput = self.add_input(
            self.component_name,
            HydrogenStorage.DischargingHydrogenAmountTarget,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            False,
        )

        self.current_fill: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.CurrentHydrogenFillLevel,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            output_description="Current Hydrogen Fill Level",
            aggregation=lt.OutputAggregation.MEAN,
        )
        self.current_fill_percent: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.CurrentHydrogenFillLevelPercent,
            lt.LoadTypes.ANY,
            lt.Units.PERCENT,
            output_description=(
                "The hydrogen in the tank as a percentage of its capacity, 100 when full. What always stays in the tank counts too, "
                "so only a tank without such a floor goes down to 0."
            ),
        )
        self.storage_delta: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.StorageDelta,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            output_description="Storage Delta",
        )
        self.hydrogen_not_stored: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.HydrogenNotStored,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            output_description="Hydrogen not Stored",
        )
        self.hydrogen_not_released: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.HydrogenNotReleased,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            output_description="Hydrogen not Released",
        )
        self.hydrogen_storage_energy_demand: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.HydrogenStorageEnergyDemand,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            output_description=(
                "The electricity the tank spends compressing and releasing hydrogen in the step, in W, >= 0."
            ),
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )
        self.compression_loss_channel: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.CompressionLossInWatt,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description=(
                "The electricity the tank spends compressing and releasing hydrogen in the step, in W, >= 0, which "
                "leaves as heat: equal to HydrogenStorageEnergyDemand."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
        )
        self.hydrogen_losses: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.HydrogenLosses,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            output_description="Hydrogen Losses",
        )
        self.discharging_hydrogen_real: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=HydrogenStorage.DischargingHydrogenAmountReal,
            load_type=lt.LoadTypes.GREEN_HYDROGEN,
            unit=lt.Units.KG_PER_SEC,
            output_description="Discharging Hydrogen Amount Real",
        )
        self.hydrogen_released_channel: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.HydrogenReleasedInWatt,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.WATT,
            output_description=(
                "The hydrogen the tank hands its consumer in the step, in W, >= 0, by its lower heating value: what it "
                "releases from its fill plus what is offered and asked for in the same step and passes straight through."
            ),
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.HYDROGEN),
        )
        self.hydrogen_loss_channel: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.HydrogenLossInWatt,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.WATT,
            output_description=(
                "The hydrogen lost from the tank in the step, in W, >= 0, by its lower heating value: the daily loss "
                "share of the hydrogen it holds."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.HYDROGEN),
        )
        self.stored_energy_increase_channel: ComponentOutput = self.add_output(
            self.component_name,
            HydrogenStorage.StoredEnergyIncreaseInWattHour,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.WATT_HOUR,
            output_description=(
                "The increase of the hydrogen the tank holds from the start to the end of the step, in Wh, by its "
                "lower heating value; negative while the tank empties."
            ),
            energy_port=EnergyPort(lt.EnergyRole.STORED_CHANGE, lt.EnergyBalanceCarrier.HYDROGEN),
        )

        self.max_capacity = config.max_capacity
        self.seconds_per_timestep = my_simulation_parameters.seconds_per_timestep
        self.previous_state: float = 0
        self.max_charging_rate = config.max_charging_rate_hour / 3600
        self.max_discharging_rate = config.max_discharging_rate_hour / 3600

        self.hydrogenstorage = HydrogenStorageSimulation(
            fill=self.initial_fill_in_kg(
                min_capacity_in_kg=config.min_capacity, max_capacity_in_kg=config.max_capacity
            ),
            max_capacity=config.max_capacity,
            min_capacity=config.min_capacity,
            max_charging_rate=self.max_charging_rate,
            max_discharging_rate=self.max_discharging_rate,
            energy_to_charge=config.energy_for_charge,
            energy_to_discharge=config.energy_for_discharge,
            loss_factor=config.loss_factor_per_day,
        )

    @classmethod
    def initial_fill_in_kg(cls, *, min_capacity_in_kg: float, max_capacity_in_kg: float) -> float:
        """Return the hydrogen the tank holds before the first step, in kg.

        The tank starts :attr:`INITIAL_FILL_FRACTION` of the way from its floor to its capacity. For example, a tank
        of 500 kg with an empty floor starts with 250 kg, and one with a 100 kg floor starts with 300 kg.

        Args:
            min_capacity_in_kg: The hydrogen that always stays in the tank, in kg.
            max_capacity_in_kg: The hydrogen the tank holds when it is full, in kg.

        Returns:
            The start fill, in kg.

        Raises:
            ValueError: If the floor lies above the capacity, which would start the tank outside its own range.
        """
        if min_capacity_in_kg > max_capacity_in_kg:
            raise ValueError(
                f"The hydrogen tank's floor, min_capacity = {min_capacity_in_kg} kg, lies above its capacity, "
                f"max_capacity = {max_capacity_in_kg} kg."
            )
        return min_capacity_in_kg + cls.INITIAL_FILL_FRACTION * (max_capacity_in_kg - min_capacity_in_kg)

    def i_save_state(self):
        """Saves the state."""
        self.previous_state = self.hydrogenstorage.fill

    def i_prepare_simulation(self) -> None:
        """Prepares the simulation."""
        pass

    def i_restore_state(self):
        """Restores the state."""
        self.hydrogenstorage.fill = self.previous_state

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulates the component."""
        # Setting up the internal values
        fill_at_start_of_step_in_kg = self.hydrogenstorage.fill
        charging_amount_sec = stsv.get_input_value(self.charging_hydrogen)
        charging_amount = charging_amount_sec * self.seconds_per_timestep
        # takes positive value for the discharge
        discharging_amount_sec = stsv.get_input_value(self.discharging_hydrogen)
        discharging_amount = discharging_amount_sec * self.seconds_per_timestep

        if charging_amount < 0:
            raise Exception("trying to charge with negative amount" + str(charging_amount))
        if discharging_amount < 0:
            raise Exception("trying to discharge with negative amount: " + str(discharging_amount))
        # operations can be skipped if there is no action in this timestep
        hydrogen_input = 0
        hydrogen_output = 0
        charging_energy_demand = 0
        discharging_energy_demand = 0
        hydrogen_not_stored: float = 0
        hydrogen_not_released = 0

        # hydrogen offered and asked for in the same step passes straight through, the tank sees only the difference
        passed_through_in_kg = min(charging_amount, discharging_amount)
        if charging_amount > 0 and discharging_amount > 0:
            # simultaneous charging and discharging has to be prevented
            # hydrogen can be used directly
            delta = charging_amount - discharging_amount
            if delta >= 0:
                charging_amount = delta
                discharging_amount = 0
            else:
                charging_amount = 0
                discharging_amount = -delta
        if charging_amount > 0 and discharging_amount > 0:
            # to check previous if command
            # a heat stick in the storage tank would be better --> direct use of el.Energy
            raise Exception(
                "Tank cant be charged and discharged in the same timestep. Use existing Hydrogen! Delta:" + str(delta)
            )

        if charging_amount > 0:
            (
                hydrogen_input,
                charging_energy_demand,
                hydrogen_not_stored,
            ) = self.hydrogenstorage.store(charging_amount, self.seconds_per_timestep)
            # unused_hydrogen = charging_amount - hydrogen_input  # add if needed?
        if discharging_amount > 0:
            (
                hydrogen_output,
                discharging_energy_demand,
                hydrogen_not_released,
            ) = self.hydrogenstorage.withdraw(discharging_amount, self.seconds_per_timestep)
            if hydrogen_not_released > HydrogenStorageSimulation.WITHDRAWAL_TOLERANCE_IN_KG:
                # Refuse atomically: hydrogen that cannot be published stays in the tank.
                self.hydrogenstorage.fill += hydrogen_output
                hydrogen_not_released += hydrogen_output
                hydrogen_output = 0
                discharging_energy_demand = 0
            elif hydrogen_not_released > 0:
                hydrogen_not_released = 0
        losses_this_timestep = self.hydrogenstorage.storage_losses(self.seconds_per_timestep)
        # discharging amount target
        energy_demand = charging_energy_demand + discharging_energy_demand  # W
        actual_delta = (hydrogen_input - hydrogen_output - losses_this_timestep) / self.seconds_per_timestep  # kg/s
        fill_level_in_percent = 100.0 * self.hydrogenstorage.fill / self.max_capacity

        hydrogen_not_stored = stsv.get_input_value(self.charging_hydrogen) * self.seconds_per_timestep - hydrogen_input

        stsv.set_output_value(self.hydrogen_storage_energy_demand, energy_demand)
        stsv.set_output_value(self.hydrogen_losses, losses_this_timestep)
        stsv.set_output_value(self.storage_delta, actual_delta)
        stsv.set_output_value(self.hydrogen_not_stored, hydrogen_not_stored)
        stsv.set_output_value(self.hydrogen_not_released, hydrogen_not_released)
        stsv.set_output_value(self.current_fill, self.hydrogenstorage.fill)
        stsv.set_output_value(self.current_fill_percent, fill_level_in_percent)
        stsv.set_output_value(self.compression_loss_channel, energy_demand)
        # a kilogram moved over the step, as a mean power
        power_per_kilogram_in_watt_per_kg = self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG / self.seconds_per_timestep
        stsv.set_output_value(
            self.hydrogen_released_channel, (hydrogen_output + passed_through_in_kg) * power_per_kilogram_in_watt_per_kg
        )
        stsv.set_output_value(self.hydrogen_loss_channel, losses_this_timestep * power_per_kilogram_in_watt_per_kg)
        stsv.set_output_value(
            self.stored_energy_increase_channel,
            (self.hydrogenstorage.fill - fill_at_start_of_step_in_kg)
            * self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG
            / self.SECONDS_PER_HOUR,
        )

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublechecks."""
        # alle ausgabewerte die zu überprüfen sind können hiermit fehlerausgabeüberprüft werden
        pass

    def write_to_report(self) -> List[str]:
        """Write to report."""
        lines = []
        lines.append("Hydrogen Storage: " + self.component_name)
        return lines
