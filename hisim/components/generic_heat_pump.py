"""Generic Heat Pump module.

This module contains the following classes:
    1. GenericHeatPumpState
    2. GenericHeatPump
    3. GenericHeatPumpController

"""

# Generic/Built-in
import copy
from dataclasses import dataclass, replace
from enum import Enum
from typing import List, Any, Optional
import numpy as np
from dataclasses_json import dataclass_json
import pandas as pd

from hisim import component as cp
from hisim import log

# Owned
from hisim import utils
from hisim.component import OpexCostDataClass, CapexCostDataClass
from hisim.config import ConfigBase, ComponentID, DisplayConfig, constructor, preset
import hisim.loadtypes as lt
from hisim.energy_port import EnergyPort
from hisim.simulationparameters import SimulationParameters
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.economics.facts import ComponentCostFacts, CostRelevance


def _validated_heat_pump_control_mode(mode: Any) -> int:
    """Return ``mode`` after refusing anything but 1 (heating only) or 2 (heating and cooling)."""
    if isinstance(mode, bool) or mode not in (1, 2):
        raise ValueError(
            "GenericHeatPumpController mode must be 1 (heating only) or 2 (heating and cooling), "
            f"got {mode!r}."
        )
    return int(mode)


@dataclass_json
@dataclass
class GenericHeatPumpConfig(ConfigBase):
    """Configuration of the Generic Heat Pump class.

    A heat pump picked out of the bundled device catalogue by manufacturer and model name.
    The component does not model the machine: it reads the catalogue row at construction
    time, fits a line through the row's COP points and takes the row's A2/35 rating as the
    machine's heating power. The configuration therefore says which row to read and how
    long the machine has to stay on and off once it has switched; nothing about its size.

    The named default is :meth:`preset_vitocal_300_a`, the one device the fleet uses. Any of
    the catalogue's other rows is reached through :meth:`for_device`::

        GenericHeatPumpConfig.for_device(
            "HeatPump",
            manufacturer="NIBE Systemtechnick GmbH",
            heat_pump_name="F1155-6",
        )
    """

    MAIN_CLASS = "hisim.components.generic_heat_pump.GenericHeatPump"

    component_id: ComponentID
    #: Manufacturer as the bundled heat-pump catalogue spells it, the first half of the key
    #: the component looks the device up by.
    manufacturer: str = "Viessmann Werke GmbH & Co KG"
    #: Model name as the catalogue spells it, the second half of that key.
    heat_pump_name: str = "Vitocal 300-A AWO-AC 301.B07"
    #: Shortest time the machine stays on once it has started, in seconds.
    min_operation_time_in_seconds: float = 3600.0
    #: Shortest time the machine stays off once it has stopped, in seconds.
    min_idle_time_in_seconds: float = 900.0

    @preset(note="nominal catalogue device")
    @classmethod
    def preset_vitocal_300_a(cls, name: str) -> "GenericHeatPumpConfig":
        """The fleet's air/water heat pump, Viessmann's Vitocal 300-A AWO-AC 301.B07.

        The field defaults are that machine: the catalogue row it is looked up by, an hour of
        minimum running time and a quarter of an hour of minimum idle time. Its heating power
        is not a field at all -- the component reads it off the catalogue row -- so there is
        nothing for the preset to size.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            GenericHeatPumpConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))

    @constructor
    @classmethod
    def for_device(
        cls,
        name: str,
        manufacturer: str,
        heat_pump_name: str,
    ) -> "GenericHeatPumpConfig":
        """Builds a heat pump from any other row of the bundled device catalogue.

        The catalogue has more rows than the one the preset pins, and a preset name is wire
        format forever, so the other devices are reached by naming them rather than by minting
        a preset each. The two timing fields keep the preset's values: they describe how the
        machine is operated, not which machine it is.

        The pair is *not* checked here. The catalogue is read by the component, in ``build()``,
        and a pair that matches no row raises ``ValueError("Heat pump '<manufacturer>' /
        '<name>' not registered in the database")`` there -- when the component is constructed,
        not when this configuration is. A misspelling therefore survives serialization and
        fails at the start of the simulation.

        Args:
            name: Instance name of the heat pump component; its ``ComponentID`` is built
                from it.
            manufacturer: Manufacturer as the catalogue spells it, e.g.
                ``"NIBE Systemtechnick GmbH"``.
            heat_pump_name: Model name as the catalogue spells it, e.g. ``"F1155-6"``.

        Returns:
            A fresh configuration naming that device; nothing about it is shared with any
            other instance.
        """
        return cls(
            component_id=ComponentID(name=name),
            manufacturer=manufacturer,
            heat_pump_name=heat_pump_name,
        )


@dataclass_json
@dataclass
class GenericHeatPumpControllerConfig(ConfigBase):
    """Configuration of the generic heat pump's controller.

    The thermostat in front of the machine: it watches the building's indoor air
    temperature and switches the heat pump to heating below
    :attr:`temperature_air_heating_in_celsius`, to cooling above
    :attr:`temperature_air_cooling_in_celsius`, and off inside the band between them. The
    named default is :meth:`preset_standard`::

        GenericHeatPumpControllerConfig.preset_standard("GenericHeatPumpController")

    Nothing here is derived from the building it heats -- these are the temperatures the
    residents ask for -- so no field is sizable and the preset takes nothing but the
    instance name.
    """

    MAIN_CLASS = "hisim.components.generic_heat_pump.GenericHeatPumpController"

    component_id: ComponentID
    #: Indoor air temperature below which the machine heats, in °C.
    temperature_air_heating_in_celsius: float = 19.0
    #: Indoor air temperature above which the machine cools, in °C. Only read in ``mode`` 2.
    temperature_air_cooling_in_celsius: float = 24.0
    #: Half-width of the hysteresis band around either setpoint, in kelvin: the machine
    #: keeps running until the air is this far past the temperature that started it.
    offset_in_celsius: float = 0.5
    #: Which control law runs: 1 heats only, 2 heats and cools.
    mode: int = 2

    def __post_init__(self) -> None:
        """Refuse a control law other than 1 (heating only) or 2 (heating and cooling)."""
        self.mode = _validated_heat_pump_control_mode(self.mode)

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "GenericHeatPumpControllerConfig":
        """The one thermostat the fleet runs: heating below 19 °C, cooling above 24 °C.

        The field defaults are that thermostat, with half a kelvin of hysteresis either
        side of the setpoint that started the machine, and both the heating and the cooling
        law enabled.

        Args:
            name: Instance name of the controller in the simulation.

        Returns:
            The configuration, fully concrete -- the class has no sizable field.
        """
        return cls(component_id=ComponentID(name=name))


class GenericHeatPumpState:
    """Heat Pump State class.

    It determines the state of the heat pump.

    """

    def __init__(
        self,
        start_timestep: int = 0,
        thermal_power_delivered_in_watt: float = 0.0,
        cop: float = 1.0,
        cycle_number: Optional[int] = None,
    ) -> None:
        """Contruct all the necessary attributes."""
        self.start_timestep = start_timestep
        self.thermal_power_delivered_in_watt = thermal_power_delivered_in_watt
        self.cycle_number = cycle_number
        if thermal_power_delivered_in_watt == 0.0:
            self.activation = 0
            self.heating_power_in_watt = 0.0
            self.cooling_power_in_watt = 0.0
            self.cop = 1.0
            self.electricity_input_in_watt = abs(self.thermal_power_delivered_in_watt / self.cop)
        elif self.thermal_power_delivered_in_watt > 0.0:
            self.activation = -1
            self.heating_power_in_watt = self.thermal_power_delivered_in_watt
            self.cooling_power_in_watt = 0.0
            self.cop = cop
            self.electricity_input_in_watt = abs(self.thermal_power_delivered_in_watt / self.cop)
        elif self.thermal_power_delivered_in_watt < 0.0:
            self.activation = 1
            self.heating_power_in_watt = 0
            self.cooling_power_in_watt = self.thermal_power_delivered_in_watt
            self.cop = cop
            self.electricity_input_in_watt = abs(self.thermal_power_delivered_in_watt / self.cop)
        else:
            raise ValueError(
                f"Impossible Heat Pump State: thermal_power_delivered_in_watt={thermal_power_delivered_in_watt!r} "
                f"is not zero, positive, or negative (possible NaN)."
            )

    @property
    def heat_from_ambient_in_watt(self) -> float:
        """The heat the machine takes from the outside air while it heats, in W: its heating minus its electricity.

        For example, 8,000 W of heating at a COP of 4 take 2,000 W of electricity and 6,000 W from the air. Zero while
        it cools or is off. The value is negative only at a COP below 1, which the catalogue fit gives at no
        temperature of the recorded weather.
        """
        if self.heating_power_in_watt > 0.0:
            return self.heating_power_in_watt - self.electricity_input_in_watt
        return 0.0

    @property
    def heat_to_ambient_in_watt(self) -> float:
        """The heat the machine rejects to the outside air while it cools, in W: the heat it draws plus its electricity.

        For example, drawing 8,000 W from the building at a COP of 4 takes 2,000 W of electricity and rejects
        10,000 W to the air. Zero while it heats or is off.
        """
        if self.cooling_power_in_watt < 0.0:
            return -self.cooling_power_in_watt + self.electricity_input_in_watt
        return 0.0

    @property
    def electricity_for_cooling_in_watt(self) -> float:
        """The electricity the machine draws while it cools, in W, >= 0: its cooling part, else 0.

        The machine runs either heating or cooling in a step, so this is ElectricityOutput in a cooling step and zero
        while it heats or is off. For example, cooling 8,000 W at a COP of 4 takes 2,000 W.
        """
        return self.electricity_input_in_watt if self.cooling_power_in_watt < 0.0 else 0.0

    def clone(self) -> Any:
        """Clone heat pump state."""
        return GenericHeatPumpState(
            self.start_timestep,
            self.thermal_power_delivered_in_watt,
            self.cop,
            self.cycle_number,
        )


class GenericHeatPump(cp.PhysicsComponent):
    """Heat pump class.

    It does support a refrigeration cycle.
    Thermal output is delivered straight to
    the component object.

    Its energy ports (complete Sankey spec, PR 5a): it consumes electricity (``ElectricityOutput``). While it heats it
    takes heat from the outside air (``HeatFromAmbientInWatt``) and delivers the sum as space heating (``Heating``);
    while it cools it draws heat from the building (``HeatDrawnForCoolingInWatt``, carrier ``COOLING``) and rejects
    that heat plus its electricity to the outside air (``HeatToAmbientInWatt``). Both directions of the building heat
    are non-negative outputs, which the receiver reads with an input each (decision D20 of
    ``roadmap/fluid_loops_spec.md``); the signed ``ThermalPowerDelivered`` carries no port.

    Parameters
    ----------
    manufacturer : str
        Heat pump manufacturer
    name : str
        Heat pump model
    min_operation_time_in_seconds : int, optional
        Minimum time duration that the heat pump operates under one cycle, in seconds. The default is 3600.
    min_idle_time_in_seconds : int, optional
        Minimum time duration that the heat pump has to stay idle, in seconds. The default is 900.

    """

    cost_relevance = CostRelevance.PRICED

    # Inputs
    State = "State"
    TemperatureOutside = "TemperatureOutside"
    WaterConsumption = "WaterConsumption"
    WaterInput_mass = "WaterInput_mass"  # kg/s
    WaterInput_temperature = "WaterInput_temperature"  # °C

    # Outputs
    ThermalPowerDelivered = "ThermalPowerDelivered"
    Heating = "Heating"
    Cooling = "Cooling"
    #: Minus the negative part of ThermalPowerDelivered, the heat taken from the building while cooling, in W.
    HeatDrawnForCoolingInWatt = "HeatDrawnForCoolingInWatt"
    #: The heat taken from the outside air while heating, in W, >= 0.
    HeatFromAmbientInWatt = "HeatFromAmbientInWatt"
    #: The heat rejected to the outside air while cooling, in W, >= 0.
    HeatToAmbientInWatt = "HeatToAmbientInWatt"
    ElectricityOutput = "ElectricityOutput"
    #: The cooling part of ElectricityOutput, in W, >= 0; unported, it marks the cooling share for the Sankey.
    ElectricityOutputForCoolingInWatt = "ElectricityOutputForCoolingInWatt"
    NumberOfCycles = "NumberOfCycles"

    # Similar components to connect to:
    # 1. Weather
    # 2. HeatPumpController
    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: GenericHeatPumpConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct all the necessary attributes."""
        self.heatpump_config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.manufacturer = self.heatpump_config.manufacturer
        self.heatpump_name = self.heatpump_config.heat_pump_name
        self.min_operation_time_in_seconds = self.heatpump_config.min_operation_time_in_seconds
        self.min_idle_time_in_seconds = self.heatpump_config.min_idle_time_in_seconds
        self.build(
            self.manufacturer,
            self.heatpump_name,
            self.min_operation_time_in_seconds,
            self.min_idle_time_in_seconds,
        )

        self.number_of_cycles = 0
        self.number_of_cycles_previous = copy.deepcopy(self.number_of_cycles)
        self.state = GenericHeatPumpState(start_timestep=int(0), cycle_number=0)
        self.previous_state = self.state.clone()
        self.has_been_converted: Any
        # Inputs - Mandatories
        self.state_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.State, lt.LoadTypes.ANY, lt.Units.ANY, True
        )
        self.temperature_outside_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureOutside,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )
        # Inputs - Not Mandatories
        self.water_load_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WaterConsumption,
            lt.LoadTypes.WARM_WATER,
            lt.Units.LITER,
            False,
        )
        self.water_input_mass_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WaterInput_mass,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            False,
        )
        self.water_input_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WaterInput_temperature,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )

        # Outputs
        self.thermal_power_delivered_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerDelivered,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.ThermalPowerDelivered} will follow.",
        )

        self.heating_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.Heating,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"The heat the machine delivers to the building while it heats, in W, >= 0: {self.ThermalPowerDelivered} "
                "in a step in which it is positive, else 0."
            ),
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )

        self.cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.Cooling,
            lt.LoadTypes.COOLING,
            lt.Units.WATT,
            output_description=f"here a description for {self.Cooling} will follow.",
        )
        # The cooling direction of the signed heat, >= 0, which the building reads through its input port beside the
        # heating direction, Heating: a port books one direction only.
        self.heat_drawn_for_cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatDrawnForCoolingInWatt,
            lt.LoadTypes.COOLING,
            lt.Units.WATT,
            output_description=(
                f"Heat the device takes out of the building while it cools, in W, >= 0: minus {self.ThermalPowerDelivered} "
                "in a step in which that is negative, else 0. The building books it as the cooling it gives the device."
            ),
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.COOLING),
        )
        # The outside air is the machine's source while it heats and its sink while it cools; the energy balance links
        # the one to the "ambient heat source" boundary node and the other to "ambient heat sink" (owner decision Q-M).
        self.heat_from_ambient_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatFromAmbientInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"Heat the machine takes from the outside air while it heats, in W: {self.Heating} minus "
                f"{self.ElectricityOutput} in a step in which it heats, else 0."
            ),
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        self.heat_to_ambient_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatToAmbientInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"Heat the machine rejects to the outside air while it cools, in W, >= 0: {self.HeatDrawnForCoolingInWatt} "
                f"plus {self.ElectricityOutput} in a step in which it cools, else 0."
            ),
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
        )

        self.electricity_output_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ElectricityOutput,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description="The electricity the machine draws, in W, >= 0: its heating or cooling power over its COP.",
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            energy_port=EnergyPort(
                lt.EnergyRole.CONSUMPTION,
                lt.EnergyBalanceCarrier.ELECTRICITY,
                cooling_share_output=self.ElectricityOutputForCoolingInWatt,
            ),
        )
        self.electricity_output_for_cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ElectricityOutputForCoolingInWatt,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description=(
                f"The cooling part of {self.ElectricityOutput}, in W, >= 0: the electricity the machine draws while "
                "it cools, else 0. Unported: the shared electricity port already books it in the balance and the meter, "
                "and this output only gives the cooling-subsystem Sankey its cooling electricity."
            ),
        )

        self.number_of_cycles_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.NumberOfCycles,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description=f"here a description for {self.NumberOfCycles} will follow.",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_heatpump_controller())

    def get_default_connections_from_weather(self) -> List[cp.ComponentConnection]:
        """Get weather default connections."""

        weather_classname = "Weather"
        return [
            cp.ComponentConnection(
                GenericHeatPump.TemperatureOutside,
                weather_classname,
                "TemperatureOutside",
            )
        ]

    def get_default_connections_heatpump_controller(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get heat pump controller default connections."""

        controller_classname = "GenericHeatPumpController"
        return [
            cp.ComponentConnection(
                GenericHeatPump.State,
                controller_classname,
                "State",
            )
        ]

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def build(
        self,
        manufacturer: str,
        name: str,
        min_operation_time_in_seconds: float,
        min_idle_time_in_seconds: float,
    ) -> None:
        """Build function.

        The function sets important constants and parameters for the calculations.
        """
        # Simulation parameters

        # Retrieves heat pump from database - BEGIN
        heat_pumps_database = utils.load_smart_appliance("Heat Pump")

        heat_pump = next(
            (hp for hp in heat_pumps_database if hp["Manufacturer"] == manufacturer and hp["Name"] == name),
            None,
        )
        if heat_pump is None:
            raise ValueError(f"Heat pump '{manufacturer}' / '{name}' not registered in the database")

        # Interpolates COP data from the database
        self.cop_ref = []
        self.temperature_outside_ref_in_celsius = []
        for heat_pump_cops in heat_pump["COP"]:
            self.temperature_outside_ref_in_celsius.append(float([*heat_pump_cops][0][1:].split("/")[0]))
            self.cop_ref.append(float([*heat_pump_cops.values()][0]))
        self.cop_coef = np.polyfit(self.temperature_outside_ref_in_celsius, self.cop_ref, 1)

        self.max_heating_power_in_watt = heat_pump["Nominal Heating Power A2/35"] * 1e3
        # self.max_heating_power = 11 * 1E3
        self.max_cooling_power_in_watt = -self.max_heating_power_in_watt
        # Retrieves heat pump from database - END

        # Sets the power variation restrictions
        # Default values: 15 minutes to full power
        # Used only for non-clocked heat pump
        self.max_heating_power_variation_restriction_in_watt = (
            self.max_heating_power_in_watt * self.my_simulation_parameters.seconds_per_timestep / 900
        )
        self.max_cooling_power_variation_restriction_in_watt = (
            -self.max_heating_power_in_watt * self.my_simulation_parameters.seconds_per_timestep / 900
        )

        # Sets the time operation restricitions
        self.min_operation_time_in_timesteps = min_operation_time_in_seconds / self.my_simulation_parameters.seconds_per_timestep
        self.min_idle_time_in_timesteps = min_idle_time_in_seconds / self.my_simulation_parameters.seconds_per_timestep

        # Writes info to report
        self.write_to_report()

        # Initialise the one-shot scaling guard; the powers stay in W.
        self.scale_power_values()

    def scale_power_values(self, power_scale_factor: float = 1) -> None:
        """Scale the stored power values, in W, by a dimensionless multiplier.

        Multiplies the maximum heating power, maximum cooling power, and their
        power-variation restrictions, all in W, by ``power_scale_factor``. When the
        factor is 1 (the default) the component is marked as not-yet-scaled and no
        scaling occurs.

        Args:
            power_scale_factor: Dimensionless multiplier applied to all power values.

        Raises:
            RuntimeError: If called a second time after a non-unit factor has
                already been applied (power values would be double-scaled).
        """
        if power_scale_factor == 1:
            self.has_been_converted = False
        if self.has_been_converted:
            raise RuntimeError(
                "Heat pump power values have already been converted; "
                "scale_power_values cannot be called twice."
            )
        self.max_heating_power_in_watt *= power_scale_factor
        self.max_cooling_power_in_watt *= power_scale_factor
        self.max_heating_power_variation_restriction_in_watt *= power_scale_factor
        self.max_cooling_power_variation_restriction_in_watt *= power_scale_factor
        if power_scale_factor != 1:
            self.has_been_converted = True

    def calc_cop(self, t_out_in_celsius: float) -> float:
        """Compute the coefficient of performance at a given outside temperature.

        Uses the linear COP model fitted in :meth:`build` from the heat-pump
        database entries.

        Args:
            t_out_in_celsius: Outside air temperature in degrees Celsius.

        Returns:
            The coefficient of performance (dimensionless).
        """
        val: float = self.cop_coef[0] * t_out_in_celsius + self.cop_coef[1]
        return val

    def i_save_state(self) -> None:
        """Save the current state."""
        self.previous_state = self.state.clone()
        self.number_of_cycles_previous = self.number_of_cycles

    def i_restore_state(self) -> None:
        """Restore the previous state."""
        self.state = self.previous_state.clone()  # copy.deepcopy(self.previous_state)
        self.number_of_cycles = self.number_of_cycles_previous

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def write_to_report(self) -> List[str]:
        """Write important variables to report."""
        return self.heatpump_config.get_string_dict() + [
            f"Max Heating Power [kW]: {self.max_heating_power_in_watt * 1e-3:4.3f}",
            f"Max Heating Power Variation Restriction [W]: {self.max_heating_power_variation_restriction_in_watt:4.3f}",
        ]

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate heat pump."""
        # Inputs
        state_c = stsv.get_input_value(self.state_channel)
        temperature_outside_in_celsius = stsv.get_input_value(self.temperature_outside_channel)
        # log.information("State: {}, Temperature: {}".format(stateC, t_out))
        # log.information("State of Activation: {}".format(self.state.activation))
        # log.information("Timestep special: {}".format(self.state.start_timestep + self.min_idle_time_in_timesteps))
        # Calculation

        # Calculation.ThermalEnergyStorage
        # ToDo: Implementation with Thermal Energy Storage - BEGIN
        # if self.water_loadC.SourceOutput is not None:
        #    if stsv.get_input_value(self.water_loadC) != 0:
        #        control_signal = 1
        #    else:
        #        control_signal = 0
        #    # Inputs
        #    water_input_mass_sec = stsv.get_input_value(self.water_input_mass)
        #    water_input_mass = water_input_mass_sec
        #    water_input_temperature = stsv.get_input_value(self.water_input_temperature)

        #    mass_flow_max = self.max_heating_power / (4180 * 25)  # kg/s ## -> ~0.07

        #    if control_signal == 1 and (water_input_mass == 0 and water_input_temperature == 0):
        #        """first iteration"""
        #        water_input_temperature = 40
        #        water_input_mass = mass_flow_max

        #    if control_signal == 1:
        #        volume_flow_gasheater = water_input_mass / PhysicsConfig.water_density
        #        ws = WaterSlice(WarmWaterStorageConfig.tank_diameter,
        #                       (4 * volume_flow_gasheater) / (pi * WarmWaterStorageConfig.tank_diameter ** 2),
        #                        water_input_temperature
        #                       )
        #        ws_output, wasted_energy_max_temperature, thermal_output = self.process_thermal(ws)
        #    else:
        #        height_flow_gasheater = 0
        #        water_input_temperature = 0
        #        ws = WaterSlice(WarmWaterStorageConfig.tank_diameter, height_flow_gasheater, water_input_temperature)
        #        ws_output = ws
        #        wasted_energy_max_temperature = 0

        #    ws_output_mass = ws_output.mass
        #    ws_output_temperature = ws_output.temperature

        #    # Mass is consistent
        #    stsv.set_output_value(self.water_output_mass, ws_output_mass)
        #    stsv.set_output_value(self.water_output_temperature, ws_output_temperature)
        #    stsv.set_output_value(self.wasted_energy_max_temperature, wasted_energy_max_temperature)
        # ToDo: Implementation with Thermal Energy Storage - END

        # Calculation.ThermalEnergyDelivery
        # Heat Pump is on
        if self.state.activation != 0:
            number_of_cycles = self.state.cycle_number
            # Checks if the minimum running time has been reached
            if timestep >= self.state.start_timestep + self.min_operation_time_in_timesteps and state_c == 0:
                self.state = GenericHeatPumpState(start_timestep=timestep, cycle_number=number_of_cycles)
            stsv.set_output_value(
                self.thermal_power_delivered_channel,
                self.state.thermal_power_delivered_in_watt,
            )
            stsv.set_output_value(self.heating_channel, self.state.heating_power_in_watt)
            stsv.set_output_value(self.cooling_channel, self.state.cooling_power_in_watt)
            stsv.set_output_value(self.heat_drawn_for_cooling_channel, max(0.0, -self.state.cooling_power_in_watt))
            stsv.set_output_value(self.heat_from_ambient_channel, self.state.heat_from_ambient_in_watt)
            stsv.set_output_value(self.heat_to_ambient_channel, self.state.heat_to_ambient_in_watt)
            stsv.set_output_value(self.electricity_output_channel, self.state.electricity_input_in_watt)
            stsv.set_output_value(
                self.electricity_output_for_cooling_channel, self.state.electricity_for_cooling_in_watt
            )
            stsv.set_output_value(self.number_of_cycles_channel, self.number_of_cycles)
            return

        # Heat Pump is Off
        if state_c != 0 and (timestep >= self.state.start_timestep + self.min_idle_time_in_timesteps):
            self.number_of_cycles = self.number_of_cycles + 1
            number_of_cycles = self.number_of_cycles
            if state_c == 1:
                # if stsv.get_input_value(self.stateC) > 0:
                self.state = GenericHeatPumpState(
                    start_timestep=timestep,
                    thermal_power_delivered_in_watt=self.max_heating_power_in_watt,
                    cop=self.calc_cop(temperature_outside_in_celsius),
                    cycle_number=number_of_cycles,
                )

            else:
                self.state = GenericHeatPumpState(
                    start_timestep=timestep,
                    thermal_power_delivered_in_watt=self.max_cooling_power_in_watt,
                    cop=self.calc_cop(temperature_outside_in_celsius),
                    cycle_number=number_of_cycles,
                )

        # Outputs
        stsv.set_output_value(
            self.thermal_power_delivered_channel,
            self.state.thermal_power_delivered_in_watt,
        )
        stsv.set_output_value(self.heating_channel, self.state.heating_power_in_watt)
        stsv.set_output_value(self.cooling_channel, self.state.cooling_power_in_watt)
        stsv.set_output_value(self.heat_drawn_for_cooling_channel, max(0.0, -self.state.cooling_power_in_watt))
        stsv.set_output_value(self.heat_from_ambient_channel, self.state.heat_from_ambient_in_watt)
        stsv.set_output_value(self.heat_to_ambient_channel, self.state.heat_to_ambient_in_watt)
        stsv.set_output_value(self.electricity_output_channel, self.state.electricity_input_in_watt)
        stsv.set_output_value(
            self.electricity_output_for_cooling_channel, self.state.electricity_for_cooling_in_watt
        )
        stsv.set_output_value(self.number_of_cycles_channel, self.number_of_cycles)

    def process_thermal(self, ws_in: float) -> None:
        """Process thermal."""
        pass
        # temperature_max = 55
        # heat_capacity = PhysicsConfig.water_specific_heat_capacity
        # thermal_energy_to_add = self.max_heating_power
        # ws_out_mass = ws_in.mass
        # try:
        # ws_out_temperature = ws_in.temperature + thermal_energy_to_add / (heat_capacity * ws_out_mass)
        # except ZeroDivisionError:
        # log.information(heat_capacity)
        # log.information(ws_out_mass)
        # log.information(ws_in.mass)
        # raise ValueError
        # wasted_energy = 0
        # if ws_out_temperature > temperature_max:
        # delta_T = ws_out_temperature - temperature_max
        # wasted_energy = (delta_T * ws_out_mass * PhysicsConfig.water_specific_heat_capacity)
        #  ws_out_temperature = temperature_max
        # ws_out_enthalpy = ws_in.enthalpy + thermal_energy_to_add
        # ws_in.change_slice_parameters(new_temperature=ws_out_temperature, new_enthalpy=ws_out_enthalpy, new_mass=ws_out_mass)
        # return ws_in, wasted_energy, thermal_energy_to_add

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, consisting of electricity costs and revenues."""
        opex_cost_data_class = OpexCostDataClass.get_default_opex_cost_data_class()
        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(config: GenericHeatPumpConfig, simulation_parameters: SimulationParameters) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Returns investment cost, CO2 emissions and lifetime."""
        capex_cost_data_class = CapexCostDataClass.get_default_capex_cost_data_class()
        return capex_cost_data_class

    def get_cost_facts(self) -> ComponentCostFacts:
        """Cost facts for the lifecycle cost engine (roadmap/cost_spec.md §3.3, §9.1).

        Declares the heat pump as one priced subject of the database's `HEAT_PUMP` class, sized by
        its nominal heating power in kW.

        It is the hook rather than an entry in `adapter.FactsExtractors.BY_CLASS_NAME`, because an
        adapter extractor is handed the *config* alone and this config carries no size at all: it
        names a manufacturer and a model, and the rating is looked up out of the heat-pump database
        in `build()` into `max_heating_power_in_watt`. Only the component knows how big it is, so
        only the component can say. The `1e-3` converts the watts held there into the kilowatts the
        cost database prices in; without it a 10 kW machine would be costed as 10 MW.

        Returns:
            The facts for this heat pump; never None, since the class declares `PRICED`.
        """
        return ComponentCostFacts(
            asset_class=lt.ComponentType.HEAT_PUMP,
            size=self.max_heating_power_in_watt * 1e-3,
            size_unit=lt.Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
        )

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        return []


class GenericHeatPumpControllerMode(str, Enum):
    """The mode of the generic heat pump: off, heating or cooling."""

    OFF = "off"
    HEATING = "heating"
    COOLING = "cooling"


@dataclass
class GenericHeatPumpControllerState:
    """The controller's mode and the inputs it sampled at the end of the previous step.

    The controller decides each step on the temperature and electricity balance committed at the
    end of the previous step, and samples this step's values for the next decision. Keeping both
    in one state means ``i_save_state`` commits the whole memory and ``i_restore_state`` resets
    every pass of a step to the same starting point.
    """

    #: Whether the heat pump is off, heating or cooling.
    mode: GenericHeatPumpControllerMode = GenericHeatPumpControllerMode.OFF
    #: The building thermal-mass temperature sampled in the last pass, in °C; None before the first sample.
    temperature_mean_in_celsius: Optional[float] = None
    #: The electricity balance (production minus consumption) sampled in the last pass, in W: positive is
    #: surplus and negative is grid import; None before the first sample.
    electricity_input_in_watt: Optional[float] = None


class GenericHeatPumpController(cp.L1ControllerComponent):
    """Heat Pump Controller.

    It takes data from other
    components and sends signal to the heat pump for
    activation or deactivation.

    Like :class:`hisim.components.air_conditioner.AirConditionerController`, it samples the
    building's thermal-mass temperature and the electricity balance once per step and decides
    the next step on the sample committed at the end of the previous step. Every pass of a step
    therefore sends the same signal, and the result does not depend on how the step's iteration
    starts.

    Parameters
    ----------
    t_air_heating: float
        Minimum comfortable temperature for residents
    t_air_cooling: float
        Maximum comfortable temperature for residents
    offset_in_celsius: float
        Temperature offset to compensate the hysteresis
        correction for the building temperature change
    mode : int
        Mode index for operation type for this heat pump

    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    TemperatureMean = "ResidenceTemperature"
    ElectricityInput = "ElectricityInput"

    # Outputs
    State = "State"

    # Similar components to connect to:
    # 1. Building
    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: GenericHeatPumpControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct all the neccessary attributes."""
        self.heatpump_controller_config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.build(
            temperature_air_cooling_in_celsius=self.heatpump_controller_config.temperature_air_cooling_in_celsius,
            temperature_air_heating_in_celsius=self.heatpump_controller_config.temperature_air_heating_in_celsius,
            offset_in_celsius=self.heatpump_controller_config.offset_in_celsius,
            mode=self.heatpump_controller_config.mode,
        )

        self.temperature_mean_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureMean,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )
        self.electricity_input_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.ElectricityInput,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            False,
        )
        self.state_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.State,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description=f"here a description for {self.State} will follow.",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_electricity_meter())

    def get_default_connections_from_building(self) -> List[cp.ComponentConnection]:
        """Get building default connections."""

        connections = []
        building_classname = "Building"
        connections.append(
            cp.ComponentConnection(
                GenericHeatPumpController.TemperatureMean,
                building_classname,
                "TemperatureMeanThermalMass",
            )
        )
        return connections

    def get_default_connections_from_electricity_meter(self) -> List[cp.ComponentConnection]:
        """Get electricity meter default connections."""

        em_classname = "ElectricityMeter"
        return [
            cp.ComponentConnection(
                GenericHeatPumpController.ElectricityInput,
                em_classname,
                "ElectricityAvailable",
            )
        ]

    def build(
        self,
        temperature_air_heating_in_celsius: float,
        temperature_air_cooling_in_celsius: float,
        offset_in_celsius: float,
        mode: int,
    ) -> None:
        """Build function.

        The function sets important constants and parameters for the calculations and refuses a
        control-law mode other than 1 or 2.
        """
        self.state = GenericHeatPumpControllerState()
        self.previous_state = replace(self.state)

        # Configuration
        self.temperature_set_heating_in_celsius = temperature_air_heating_in_celsius
        self.temperature_set_cooling_in_celsius = temperature_air_cooling_in_celsius
        self.offset_in_celsius = offset_in_celsius

        self.mode = _validated_heat_pump_control_mode(mode)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_save_state(self) -> None:
        """Commit the state the last pass of the previous step left, for every pass of this step."""
        self.previous_state = replace(self.state)

    def i_restore_state(self) -> None:
        """Start the pass from the committed state, discarding what an earlier pass of this step wrote."""
        self.state = replace(self.previous_state)

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def write_to_report(self) -> List[str]:
        """Write important variables to report."""
        return self.heatpump_controller_config.get_string_dict()

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Send this step's signal, decided on the committed state, and sample the inputs for the next step.

        The decision reads only :attr:`previous_state`, so every pass of a step sends the same
        signal and forced convergence changes nothing. The temperature and electricity balance
        this pass reads are stored in the working state, and the last pass's values are what the
        next step decides on.
        """
        decided_state = self.decide(self.previous_state)
        self.state = replace(
            decided_state,
            temperature_mean_in_celsius=stsv.get_input_value(self.temperature_mean_channel),
            electricity_input_in_watt=stsv.get_input_value(self.electricity_input_channel),
        )
        if decided_state.mode == GenericHeatPumpControllerMode.HEATING:
            state = 1
        elif decided_state.mode == GenericHeatPumpControllerMode.COOLING:
            state = -1
        elif decided_state.mode == GenericHeatPumpControllerMode.OFF:
            state = 0
        else:
            raise ValueError(
                f"{self.component_name}: unknown heat pump controller mode {decided_state.mode!r}."
            )
        stsv.set_output_value(self.state_channel, state)

    def decide(self, committed_state: GenericHeatPumpControllerState) -> GenericHeatPumpControllerState:
        """Return this step's mode decided from the state committed at the end of the previous step.

        Before the first sample the controller stays as it is. The returned state keeps the
        committed samples; :meth:`i_simulate` replaces them with the values of the current pass.

        Raises:
            ValueError: If the configured control mode is neither 1 nor 2.
        """
        _validated_heat_pump_control_mode(self.mode)
        if (
            committed_state.temperature_mean_in_celsius is None
            or committed_state.electricity_input_in_watt is None
        ):
            return replace(committed_state)

        decided_mode = committed_state.mode
        if self.mode == 1:
            decided_mode = self.conditions(
                committed_state.mode, committed_state.temperature_mean_in_celsius
            )
        elif self.mode == 2:
            decided_mode = self.smart_conditions(
                committed_state.mode,
                committed_state.temperature_mean_in_celsius,
                committed_state.electricity_input_in_watt,
            )
        else:
            raise ValueError(
                f"{self.component_name}: unknown heat pump controller mode {self.mode!r}."
            )
        return replace(committed_state, mode=decided_mode)

    def conditions(
        self,
        current_mode: GenericHeatPumpControllerMode,
        temperature_mean_in_celsius: float,
    ) -> GenericHeatPumpControllerMode:
        """Return the heat-only mode after comparing the sampled temperature with the heating set point.

        Mode 1 never cools: the cooling set point is not read, and a committed cooling mode is
        cleared so the heating-only law cannot command cooling on any input.
        """
        maximum_heating_set_temperature_in_celsius = self.temperature_set_heating_in_celsius + self.offset_in_celsius
        minimum_heating_set_temperature_in_celsius = self.temperature_set_heating_in_celsius
        if current_mode == GenericHeatPumpControllerMode.COOLING:
            current_mode = GenericHeatPumpControllerMode.OFF

        if current_mode == GenericHeatPumpControllerMode.HEATING:
            if temperature_mean_in_celsius > maximum_heating_set_temperature_in_celsius:
                return GenericHeatPumpControllerMode.OFF
        if current_mode == GenericHeatPumpControllerMode.OFF:
            if temperature_mean_in_celsius < minimum_heating_set_temperature_in_celsius:
                return GenericHeatPumpControllerMode.HEATING
        return current_mode

    def smart_conditions(
        self,
        current_mode: GenericHeatPumpControllerMode,
        temperature_mean_in_celsius: float,
        electricity_input_in_watt: float,
    ) -> GenericHeatPumpControllerMode:
        """Return the heat-or-cool mode, widening the heating band on a negative electricity balance.

        ``electricity_input_in_watt`` is the meter's balance, production minus consumption.
        The widening currently triggers on a negative (grid import) balance; the sign
        convention is tracked separately.
        """
        smart_offset_upper_in_celsius = 3
        smart_offset_lower_in_celsius = 0.5
        maximum_heating_set_temperature_in_celsius = self.temperature_set_heating_in_celsius + self.offset_in_celsius
        if electricity_input_in_watt < 0:
            maximum_heating_set_temperature_in_celsius += smart_offset_upper_in_celsius
        minimum_heating_set_temperature_in_celsius = self.temperature_set_heating_in_celsius
        if electricity_input_in_watt < 0:
            minimum_heating_set_temperature_in_celsius += smart_offset_lower_in_celsius
        minimum_cooling_set_temperature_in_celsius = self.temperature_set_cooling_in_celsius - self.offset_in_celsius
        maximum_cooling_set_temperature_in_celsius = self.temperature_set_cooling_in_celsius

        if current_mode == GenericHeatPumpControllerMode.HEATING:
            if temperature_mean_in_celsius > maximum_heating_set_temperature_in_celsius:
                return GenericHeatPumpControllerMode.OFF
        if current_mode == GenericHeatPumpControllerMode.COOLING:
            if temperature_mean_in_celsius < minimum_cooling_set_temperature_in_celsius:
                return GenericHeatPumpControllerMode.OFF
        if current_mode == GenericHeatPumpControllerMode.OFF:
            if temperature_mean_in_celsius < minimum_heating_set_temperature_in_celsius:
                return GenericHeatPumpControllerMode.HEATING
            if temperature_mean_in_celsius > maximum_cooling_set_temperature_in_celsius:
                return GenericHeatPumpControllerMode.COOLING
        return current_mode

    def prin1t_outpu1t(self, t_m_in_celsius: float, state: Any) -> None:
        """Print output of heat pump controller."""
        log.information("==========================================")
        log.information(f"T m: {t_m_in_celsius}")
        log.information(f"State: {state}")

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, consisting of electricity costs and revenues."""
        opex_cost_data_class = OpexCostDataClass.get_default_opex_cost_data_class()
        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(config: GenericHeatPumpControllerConfig, simulation_parameters: SimulationParameters) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Returns investment cost, CO2 emissions and lifetime."""
        capex_cost_data_class = CapexCostDataClass.get_default_capex_cost_data_class()
        return capex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        return []
