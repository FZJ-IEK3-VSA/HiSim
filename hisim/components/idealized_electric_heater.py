"""The idealized electric heater: an L1 controller that asks for the building's demand, and a heater that delivers it.

The pair holds a building's indoor temperature at its set points so that the building's own heating demand can be
measured. The controller decides how much heat the heater delivers -- exactly the building's theoretical demand --
and the heater, a device without limits or losses, delivers what it is told.
"""
from __future__ import annotations

# Owned
from typing import ClassVar, List, Tuple
from dataclasses import dataclass
from dataclasses_json import dataclass_json
import pandas as pd
import hisim.component as cp
from hisim.component import StatelessComponent
from hisim.component import OpexCostDataClass, CapexCostDataClass
from hisim.config import ConfigBase, ComponentID, DisplayConfig, FactContribution, SizingContext, preset
from hisim.simulationparameters import SimulationParameters
from hisim import loadtypes as lt
from hisim.components.room_set_points import RoomSetPointOutputs, RoomSetPointSignals
from hisim.energy_port import EnergyPort
from hisim import utils
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry
from hisim.economics.facts import CostRelevance


@dataclass_json
@dataclass
class IdealizedHeaterConfig(ConfigBase):
    """Configuration of the Idealized Heater class.

    A heater with no machine behind it: it delivers exactly the thermal power the building
    asks for, every timestep, with no capacity limit and no losses. It exists to hold a
    building's indoor temperature at a setpoint so that the building's own heating demand can
    be measured, which is why it has no size, no efficiency and no cost.

    The named default is :meth:`preset_standard`::

        IdealizedHeaterConfig.preset_standard("IdealizedHeater")

    The appliance has no configuration beyond its identity: its L1 controller owns the room band.
    """

    MAIN_CLASS = "hisim.components.idealized_electric_heater.IdealizedElectricHeater"

    component_id: ComponentID

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "IdealizedHeaterConfig":
        """The heater the building tests hold their indoor temperature with.

        Nothing beyond the identity describes it, since an idealized heater has neither a size nor a fuel.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            IdealizedHeaterConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass_json
@dataclass
class IdealizedHeaterControllerConfig(ConfigBase):
    """Configuration of the idealized heater's controller: the room band it owns.

    The controller asks the heater for exactly the building's theoretical demand and owns a narrower room band than
    the reference house's, so making it follow the building's default band would change every building test::

        IdealizedHeaterControllerConfig.preset_standard("IdealizedHeaterController")
    """

    MAIN_CLASS = "hisim.components.idealized_electric_heater.IdealizedElectricHeaterController"

    component_id: ComponentID
    #: Indoor temperature below which the heater's controller asks for heat, in °C.
    set_heating_temperature_in_celsius: float = 19.5
    #: Indoor temperature above which the heater's controller asks for cooling, in °C.
    set_cooling_temperature_in_celsius: float = 23.5

    @staticmethod
    def sizing_facts(config: "IdealizedHeaterControllerConfig", ctx: SizingContext) -> dict:
        """Return the heating set point this thermostat contributes to the house, in °C.

        Args:
            config: This controller's configuration.
            ctx: The sizing context; unused, the configuration owns both values.

        Returns:
            The fact named in :attr:`SIZING_CONTRIBUTIONS`.
        """
        del ctx
        return {
            "set_heating_temperature_in_celsius": config.set_heating_temperature_in_celsius,
        }

    #: Sizing fact this config contributes: the heating set point belongs to this L1 controller.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(
            facts=("set_heating_temperature_in_celsius",),
            compute=sizing_facts,
        ),
    )

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "IdealizedHeaterControllerConfig":
        """The controller the building tests hold their indoor temperature with: 19.5 °C heating and 23.5 °C cooling.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            IdealizedHeaterControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class IdealizedElectricHeaterController(StatelessComponent, cp.L1ControllerComponent):
    """L1 controller of the idealized electric heater: it asks the heater for exactly the building's theoretical demand.

    The building publishes the heat it needs to stay within its set temperatures (positive for heating, negative for
    cooling); the controller passes it on as the heater's thermal power set point, ``ThermalPowerSetInWatt``.
    """

    cost_relevance = CostRelevance.FREE_OF_COST
    MODELS_NO_DEVICE: ClassVar[bool] = True

    # Inputs
    TheoreticalThermalBuildingDemand: str = "TheoreticalThermalBuildingDemand"

    # Outputs
    ThermalPowerSetInWatt: str = "ThermalPowerSetInWatt"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: IdealizedHeaterControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Build the controller and declare its ports.

        Args:
            my_simulation_parameters: The simulation parameters.
            config: The controller's configuration.
            my_display_config: How the component appears in reports.
        """
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config or DisplayConfig(),
        )
        self.theoretical_thermal_building_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.TheoreticalThermalBuildingDemand, lt.LoadTypes.HEATING, lt.Units.WATT, True
        )
        self.thermal_power_set_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerSetInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The thermal power the heater is to deliver, in W; negative for cooling.",
        )
        #: The configured and effective room band this thermostat owns and publishes every pass.
        self.room_set_point_outputs = RoomSetPointOutputs(self)
        #: The energy manager's raise and the night setback, read by this thermostat alone.
        self.room_set_point_signals = RoomSetPointSignals(self)

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Publish the room band and ask the heater for the building's theoretical demand."""
        self.room_set_point_outputs.publish(
            stsv,
            self.room_set_point_signals.effective_values(
                stsv,
                set_heating_temperature_in_celsius=self.config.set_heating_temperature_in_celsius,
                set_cooling_temperature_in_celsius=self.config.set_cooling_temperature_in_celsius,
            ),
        )
        stsv.set_output_value(
            self.thermal_power_set_channel, stsv.get_input_value(self.theoretical_thermal_building_channel)
        )

    def write_to_report(self) -> List[str]:
        """Return the report lines of the controller.

        Returns:
            Its report title.
        """
        return ["Idealized Electric Heater Controller"]

    @staticmethod
    def get_cost_capex(
        config: IdealizedHeaterControllerConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Return no investment: the controller is control logic, not a device.

        Returns:
            The zero investment.
        """
        return CapexCostDataClass.get_default_capex_cost_data_class()


class IdealizedElectricHeater(cp.PhysicsComponent):
    """The idealized electric heater: a device without limits or losses that delivers the thermal power it is told.

    Its controller (:class:`IdealizedElectricHeaterController`) sets the power. The heater publishes the power it
    delivers, ``ThermalPowerDelivered`` (negative for cooling), the heating part of it, ``HeatingPowerDelivered``, and
    the cooling part, ``HeatDrawnForCoolingInWatt`` (>= 0).

    Its energy ports (complete Sankey spec, PR 5a): while it heats, it turns electricity
    (``ElectricityConsumptionInWatt``) into the same amount of space heating (``HeatingPowerDelivered``), as an
    electric resistance heater does. While it cools, it draws heat from the building (``HeatDrawnForCoolingInWatt``,
    carrier ``COOLING``) and rejects it to the outside air (``HeatToAmbientInWatt``) without electricity: an idealized
    cooler of unlimited efficiency, since it exists to measure the building's demand, not a device's consumption.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    ThermalPowerSetInWatt: str = "ThermalPowerSetInWatt"

    # Outputs
    ThermalPowerDelivered: str = "ThermalPowerDelivered"
    HeatingPowerDelivered: str = "HeatingPowerDelivered"
    #: Minus the negative part of ThermalPowerDelivered, the heat taken from the building while cooling, in W.
    HeatDrawnForCoolingInWatt: str = "HeatDrawnForCoolingInWatt"
    #: The electricity it turns into heat while heating, in W, >= 0: equal to HeatingPowerDelivered.
    ElectricityConsumptionInWatt: str = "ElectricityConsumptionInWatt"
    #: The heat rejected to the outside air while cooling, in W, >= 0: equal to HeatDrawnForCoolingInWatt.
    HeatToAmbientInWatt: str = "HeatToAmbientInWatt"

    # Similar components to connect to:
    # 1. Building
    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: IdealizedHeaterConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Construct all the necessary attributes."""
        self.my_simulation_parameters = my_simulation_parameters
        my_display_config = my_display_config or DisplayConfig()
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        # Inputs

        self.thermal_power_set_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.ThermalPowerSetInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            True,
        )
        # Outputs

        self.thermal_power_delivered_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerDelivered,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=f"here a description for {self.ThermalPowerDelivered} will follow.",
        )

        self.heating_power_delivered_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatingPowerDelivered,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"Heat the heater delivers to the building while it heats, in W, >= 0: {self.ThermalPowerDelivered} in a "
                "step in which it is not negative, else 0."
            ),
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )
        # The cooling direction of the signed heat, >= 0, which the building reads through its input port beside the
        # heating direction, HeatingPowerDelivered: a port books one direction only.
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
        self.electricity_consumption_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ElectricityConsumptionInWatt,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description=(
                f"Electricity the heater turns into heat, in W, >= 0: equal to {self.HeatingPowerDelivered}, an electric "
                "resistance heater without losses."
            ),
            # Every electricity port passes a meter (owner decision Q-J), so the meter bills this electricity, and the
            # KPIs count it as consumption like every other consumer the meter reads.
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )
        self.heat_to_ambient_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatToAmbientInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"Heat the heater rejects to the outside air while it cools, in W, >= 0: equal to "
                f"{self.HeatDrawnForCoolingInWatt}, since its cooling takes no electricity."
            ),
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
        )

    def build(
        self,
    ) -> None:
        """Build function.

        The function sets important constants and parameters for the calculations.
        """
        pass

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_save_state(self) -> None:
        """Save the current state."""
        pass

    def i_restore_state(self) -> None:
        """Restore the previous state."""
        pass

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def write_to_report(self) -> List[str]:
        """Write important variables to report."""
        lines = []
        lines.append("Idealized Electric Heater")
        return lines

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Deliver the thermal power the controller sets, and publish it and its heating part."""

        # Get inputs ------------------------------------------------------------------------------------------------------------
        thermal_power_delivered_in_watt = stsv.get_input_value(self.thermal_power_set_channel)

        # Calculations ----------------------------------------------------------------------------------------------------------

        if thermal_power_delivered_in_watt >= 0:
            heating_in_watt = thermal_power_delivered_in_watt
        else:
            heating_in_watt = 0

        # Set outputs -----------------------------------------------------------------------------------------------------------

        stsv.set_output_value(
            self.thermal_power_delivered_channel,
            thermal_power_delivered_in_watt,
        )

        stsv.set_output_value(self.heating_power_delivered_channel, heating_in_watt)
        stsv.set_output_value(self.heat_drawn_for_cooling_channel, max(0.0, -thermal_power_delivered_in_watt))
        stsv.set_output_value(self.electricity_consumption_channel, heating_in_watt)
        stsv.set_output_value(self.heat_to_ambient_channel, max(0.0, -thermal_power_delivered_in_watt))

    def get_cost_opex(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, consisting of electricity costs and revenues."""
        opex_cost_data_class = OpexCostDataClass.get_default_opex_cost_data_class()
        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(config: IdealizedHeaterConfig, simulation_parameters: SimulationParameters) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Returns investment cost, CO2 emissions and lifetime."""
        capex_cost_data_class = CapexCostDataClass.get_default_capex_cost_data_class()
        return capex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        return []
