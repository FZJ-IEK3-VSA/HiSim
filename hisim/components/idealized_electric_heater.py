"""The idealized electric heater: an L1 PI room-thermostat controller, and a lossless heater that delivers its command.

The pair holds a building's indoor temperature at the room thermostat's effective set points so that the building's
heating and cooling demand can be measured without relying on ``Building.TheoreticalThermalBuildingDemand``. The
controller runs :class:`~hisim.subcomponents.pi_thermostat.PiThermostatValve` against the room air temperature and the
room thermostat's effective band, and commands ``ThermalPowerSetInWatt``; the heater delivers that power without losses.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar, List, NamedTuple

import pandas as pd
from dataclasses_json import dataclass_json

import hisim.component as cp
from hisim import loadtypes as lt, utils
from hisim.config import ComponentID, ConfigBase, DisplayConfig, Sizable, Size, SizingLaw, concrete, is_auto, preset, sized_field
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.kpi_structure import KpiEntry
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pi_thermostat import PiThermostatValve, PiValveSecantMemory


@dataclass_json
@dataclass
class IdealizedHeaterConfig(ConfigBase):
    """Configuration of the Idealized Heater class.

    A heater with no machine behind it: it delivers exactly the thermal power its controller
    asks for, every timestep, with no capacity limit and no losses. It exists to hold a
    building's indoor temperature at a setpoint so that the building's own heating demand can
    be measured, which is why it has no size, no efficiency and no cost.

    The named default is :meth:`preset_standard`::

        IdealizedHeaterConfig.preset_standard("IdealizedHeater")

    The appliance has no configuration beyond its identity: the room band belongs to the house's room thermostat
    (:class:`hisim.components.room_thermostat.RoomThermostat`).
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
    """Configuration of the idealized heater's L1 PI room-thermostat controller.

    The named default is :meth:`preset_standard`::

        IdealizedHeaterControllerConfig.preset_standard("IdealizedHeaterController").resolve(
            SizingContext(heating_load_in_watt=7727.0)
        )

    gives a controller that commands up to 46.4 kW. The room band belongs to the house's room thermostat (:class:`hisim.components.room_thermostat.RoomThermostat`).
    """

    MAIN_CLASS = "hisim.components.idealized_electric_heater.IdealizedElectricHeaterController"

    component_id: ComponentID
    #: The maximum thermal power per watt of the building's heating load. The pair measures a building's demand, so its power
    #: must not bind, in heating or in cooling; the larger it is, the less the room leaves its set point.
    MAXIMUM_POWER_PER_HEATING_LOAD: ClassVar[float] = 6.0
    #: The thermal power the controller commands at full opening, for heating or cooling, in W. Sizable: left ``AUTO`` it is
    #: six times the building's heating load, so a large building is not held below its set point by a fixed number.
    maximum_thermal_power_in_watt: Sizable[float] = sized_field(
        rule=Size.HEATING_LOAD_IN_WATT * MAXIMUM_POWER_PER_HEATING_LOAD, unit=lt.Units.WATT
    )
    #: Whether the controller also cools outside the heating season against the cooling set point.
    cooling_enabled: bool = True

    def __post_init__(self) -> None:
        """Refuse a concrete maximum thermal power that is not finite or not above 0 W."""
        if is_auto(self.maximum_thermal_power_in_watt) or isinstance(self.maximum_thermal_power_in_watt, SizingLaw):
            return
        power_in_watt = concrete(self.maximum_thermal_power_in_watt)
        if not math.isfinite(power_in_watt) or power_in_watt <= 0.0:
            raise ValueError(
                "IdealizedHeaterControllerConfig.maximum_thermal_power_in_watt must be finite and above 0 W, "
                f"got {power_in_watt!r} W."
            )

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "IdealizedHeaterControllerConfig":
        """The controller the building tests hold their indoor temperature with.

        Its maximum thermal power stays ``AUTO``: it comes from the building's heating load.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            IdealizedHeaterControllerConfig: The preset configuration, power unsized.
        """
        return cls(component_id=ComponentID(name=name))


class IdealizedHeaterControllerState(NamedTuple):
    """The whole memory of the idealized electric heater's controller."""

    #: Published direction: 1 heating, -1 cooling, 0 off.
    state: int
    #: Continuous opening in ``[0, 1]``.
    opening: float = 0.0
    #: Dimensionless heating integral bias committed for the next step.
    integral_heating: float = 0.0
    #: Dimensionless cooling integral bias committed for the next step.
    integral_cooling: float = 0.0
    #: Within-step bracketed secant solver memory.
    secant: PiValveSecantMemory = PiValveSecantMemory()


class IdealizedElectricHeaterController(
    ExplicitStateController[IdealizedHeaterControllerState], cp.L1ControllerComponent
):
    """L1 PI room-thermostat controller of the idealized electric heater.

    Reads the building's indoor air temperature, the room thermostat's effective heating and cooling set points and
    the heating curve's season, runs :class:`hisim.subcomponents.pi_thermostat.PiThermostatValve`, and commands the
    heater's signed thermal power set point ``ThermalPowerSetInWatt`` (positive for heating, negative for cooling).
    """

    cost_relevance = CostRelevance.FREE_OF_COST
    MODELS_NO_DEVICE: ClassVar[bool] = True

    # Inputs
    TemperatureIndoorAir: ClassVar[str] = "TemperatureIndoorAir"
    EffectiveSetHeatingTemperatureInCelsius: ClassVar[str] = "EffectiveSetHeatingTemperatureInCelsius"
    EffectiveSetCoolingTemperatureInCelsius: ClassVar[str] = "EffectiveSetCoolingTemperatureInCelsius"
    HeatingSeason: ClassVar[str] = "HeatingSeason"

    # Outputs
    ThermalPowerSetInWatt: ClassVar[str] = "ThermalPowerSetInWatt"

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
        self.pi_valve = PiThermostatValve()
        #: The thermal power at full opening, in W: the configuration's, which has to be sized by now.
        self.maximum_thermal_power_in_watt: float = concrete(config.maximum_thermal_power_in_watt)
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config or DisplayConfig(),
        )
        self.room_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.TemperatureIndoorAir, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True
        )
        self.effective_set_heating_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.EffectiveSetHeatingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )
        self.effective_set_cooling_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.EffectiveSetCoolingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )
        self.heating_season_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.HeatingSeason, lt.LoadTypes.ANY, lt.Units.BINARY, True
        )
        self.thermal_power_set_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerSetInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The thermal power the heater is to deliver, in W; negative for cooling.",
        )
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_room_thermostat())
        self.add_default_connections(self.get_default_connections_from_heating_curve())

    @staticmethod
    def get_default_connections_from_building() -> List[cp.ComponentConnection]:
        """Return the default connection of the building's indoor air temperature."""
        return [
            cp.ComponentConnection(
                IdealizedElectricHeaterController.TemperatureIndoorAir, "Building", "TemperatureIndoorAir"
            )
        ]

    @staticmethod
    def get_default_connections_from_room_thermostat() -> List[cp.ComponentConnection]:
        """Return the default connections of the room thermostat's effective heating and cooling set points."""
        return [
            cp.ComponentConnection(
                IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius,
                "RoomThermostat",
                "EffectiveSetHeatingTemperatureInCelsius",
            ),
            cp.ComponentConnection(
                IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius,
                "RoomThermostat",
                "EffectiveSetCoolingTemperatureInCelsius",
            ),
        ]

    @staticmethod
    def get_default_connections_from_heating_curve() -> List[cp.ComponentConnection]:
        """Return the default connection of the heating curve's heating season."""
        return [
            cp.ComponentConnection(
                IdealizedElectricHeaterController.HeatingSeason, "HeatingCurveController", "HeatingSeason"
            )
        ]

    def initial_state(self) -> IdealizedHeaterControllerState:
        """Return the initial state before step 0: heater off with zero integral."""
        return IdealizedHeaterControllerState(state=0)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def decide(
        self,
        *,
        timestep: int,
        stsv: cp.SingleTimeStepValues,
        state: IdealizedHeaterControllerState,
    ) -> IdealizedHeaterControllerState:
        """Compute this pass's direction, opening and next-step integral via the PI room thermostat."""
        previous_pass = self.state_of_last_free_pass
        decision = self.pi_valve.decide_step(
            room_temperature_in_celsius=stsv.get_input_value(self.room_temperature_channel),
            set_heating_temperature_in_celsius=stsv.get_input_value(self.effective_set_heating_temperature_channel),
            set_cooling_temperature_in_celsius=stsv.get_input_value(self.effective_set_cooling_temperature_channel),
            is_heating_season=stsv.get_input_value(self.heating_season_channel) > 0.5,
            cooling_enabled=self.config.cooling_enabled,
            integral_heating=state.integral_heating,
            integral_cooling=state.integral_cooling,
            previous_state=previous_pass.state,
            previous_opening=previous_pass.opening,
            previous_secant=previous_pass.secant,
            timestep=timestep,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )
        return IdealizedHeaterControllerState(
            state=decision.state,
            opening=decision.opening,
            integral_heating=decision.integral_heating,
            integral_cooling=decision.integral_cooling,
            secant=decision.secant,
        )

    def publish(self, *, stsv: cp.SingleTimeStepValues, state: IdealizedHeaterControllerState) -> None:
        """Publish the signed thermal power command ``ThermalPowerSetInWatt``."""
        thermal_power_in_watt = float(state.state) * state.opening * self.maximum_thermal_power_in_watt
        stsv.set_output_value(self.thermal_power_set_channel, thermal_power_in_watt)

    def write_to_report(self) -> List[str]:
        """Return the report lines of the controller.

        Returns:
            Its report title.
        """
        return ["Idealized Electric Heater Controller"]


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

    def get_component_kpi_entries(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        return []
