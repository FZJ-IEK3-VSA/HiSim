"""The room thermostat: the L2 controller that owns a building's room band, its heating and cooling set points.

Every house with a building has exactly one room thermostat. It owns the configured band and publishes it every step,
together with the band effective in the step: the heating set point shifted by the energy manager's raise and by the
night setback, the two L2 signals that shift a room set point. The controllers that decide on a room temperature,
the heating curve and the building read the band from its outputs instead of keeping a copy, and the sizing fact
``set_heating_temperature_in_celsius`` comes from its configuration. It commands no device.
"""

from dataclasses import dataclass
from typing import ClassVar, List, Tuple

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import (
    CapexCostDataClass,
    ComponentConnection,
    ComponentInput,
    ComponentOutput,
    L2ControllerComponent,
    SingleTimeStepValues,
    StatelessComponent,
)
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.night_setback_controller import NightSetbackController
from hisim.config import ComponentID, ConfigBase, DisplayConfig, FactContribution, SizingContext, preset
from hisim.economics.facts import CostRelevance
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class RoomThermostatConfig(ConfigBase):
    """Configuration of the room thermostat: the heating and the cooling set point of the rooms, in °C.

    The named default is :meth:`preset_reference_band`, the band of the German single-family reference house::

        RoomThermostatConfig.preset_reference_band("RoomThermostat")

    gives a heating set point of 20 °C and a cooling set point of 25 °C. By default the two set points are not checked
    against each other: heating applies only inside the heating season and cooling only outside it, and the heating
    curve decides the season, so a band whose heating set point lies above its cooling set point is accepted (owner
    decision of 2026-12-05). When the building enables ``both_set_points_every_step``, the effective heating set point
    (energy-manager raise included) must stay at or below the effective cooling set point in every step, or the
    building refuses the step with ``ValueError``.
    """

    MAIN_CLASS = "hisim.components.room_thermostat.RoomThermostat"

    component_id: ComponentID
    #: The room temperature the house is heated to, in °C, before the energy manager's raise and the night setback.
    set_heating_temperature_in_celsius: float = 20.0
    #: The room temperature above which the house is cooled, in °C.
    set_cooling_temperature_in_celsius: float = 25.0

    @staticmethod
    def sizing_facts(config: "RoomThermostatConfig", ctx: SizingContext) -> dict:
        """Return the heating set point the thermostat contributes to the house, in °C.

        The emitters, the heating curve and the heat pump's space-heating controller are sized for the room this
        set point heats to, so they read it as the fact ``set_heating_temperature_in_celsius``.

        Args:
            config: This thermostat's configuration.
            ctx: The sizing context; unused, the configuration states the set point itself.

        Returns:
            The fact named in :attr:`SIZING_CONTRIBUTIONS`.
        """
        del ctx
        return {"set_heating_temperature_in_celsius": config.set_heating_temperature_in_celsius}

    #: The sizing fact this config contributes: the heating set point, which the room thermostat alone provides.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(facts=("set_heating_temperature_in_celsius",), compute=sizing_facts),
    )

    @preset
    @classmethod
    def preset_reference_band(cls, name: str) -> "RoomThermostatConfig":
        """The band of the German single-family reference house: heating to 20 °C, cooling above 25 °C.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            The configuration, with the two set points at their defaults.
        """
        return cls(component_id=ComponentID(name=name))


class RoomThermostat(StatelessComponent, L2ControllerComponent):
    """L2 controller of a building's room band: it publishes the configured and the effective set points.

    Every step it reads the energy manager's raise and the night setback's lowering, both in K and 0 K when unwired,
    and publishes:

    - ``SetHeatingTemperatureInCelsius`` and ``SetCoolingTemperatureInCelsius``, the configured band;
    - ``EffectiveSetHeatingTemperatureInCelsius``, the configured heating set point plus both shifts
      (:meth:`effective_heating_set_temperature_in_celsius`);
    - ``EffectiveSetCoolingTemperatureInCelsius``, the configured cooling set point, which no L2 signal shifts.

    The thermostat holds no state and commands no device. The heating curve reads its effective heating set point; the
    air conditioner's controller reads the effective band; the building reads all four under the exception listed in
    ``system_docs/component_design_principles.md`` §A.
    """

    cost_relevance = CostRelevance.FREE_OF_COST
    MODELS_NO_DEVICE: ClassVar[bool] = True

    # Inputs
    EnergyManagerTemperatureModifierInKelvin: ClassVar[str] = "EnergyManagerTemperatureModifierInKelvin"
    NightSetbackTemperatureModifierInKelvin: ClassVar[str] = "NightSetbackTemperatureModifierInKelvin"

    # Outputs
    SetHeatingTemperatureInCelsius: ClassVar[str] = "SetHeatingTemperatureInCelsius"
    SetCoolingTemperatureInCelsius: ClassVar[str] = "SetCoolingTemperatureInCelsius"
    EffectiveSetHeatingTemperatureInCelsius: ClassVar[str] = "EffectiveSetHeatingTemperatureInCelsius"
    EffectiveSetCoolingTemperatureInCelsius: ClassVar[str] = "EffectiveSetCoolingTemperatureInCelsius"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: RoomThermostatConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Build the thermostat from its configuration and declare its ports.

        Args:
            my_simulation_parameters: The simulation parameters.
            config: The configuration.
            my_display_config: How the component appears in reports.
        """
        self.config = config
        self.my_simulation_parameters = my_simulation_parameters
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.energy_manager_modifier_channel: ComponentInput = self.add_input(
            self.component_name,
            self.EnergyManagerTemperatureModifierInKelvin,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.KELVIN,
            mandatory=False,
        )
        self.night_setback_modifier_channel: ComponentInput = self.add_input(
            self.component_name,
            self.NightSetbackTemperatureModifierInKelvin,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.KELVIN,
            mandatory=False,
        )
        self.set_heating_temperature_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.SetHeatingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The configured heating set point of the rooms, in °C.",
        )
        self.set_cooling_temperature_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.SetCoolingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The configured cooling set point of the rooms, in °C.",
        )
        self.effective_set_heating_temperature_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.EffectiveSetHeatingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The heating set point of the rooms in this step, in °C: the configured one plus the energy manager's "
                "raise and the night setback's lowering."
            ),
        )
        self.effective_set_cooling_temperature_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.EffectiveSetCoolingTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The cooling set point of the rooms in this step, in °C: the configured one.",
        )
        self.add_default_connections(self.get_default_connections_from_energy_management_system())
        self.add_default_connections(self.get_default_connections_from_night_setback())

    @staticmethod
    def get_default_connections_from_energy_management_system() -> List[ComponentConnection]:
        """Return the connection of the energy manager's raise of the heating set point.

        Returns:
            The one connection.
        """
        return [
            ComponentConnection(
                RoomThermostat.EnergyManagerTemperatureModifierInKelvin,
                L2GenericEnergyManagementSystem.get_classname(),
                L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin,
            )
        ]

    @staticmethod
    def get_default_connections_from_night_setback() -> List[ComponentConnection]:
        """Return the connection of the night setback's lowering of the heating set point.

        Returns:
            The one connection.
        """
        return [
            ComponentConnection(
                RoomThermostat.NightSetbackTemperatureModifierInKelvin,
                NightSetbackController.get_classname(),
                NightSetbackController.BuildingTemperatureModifierInKelvin,
            )
        ]

    @staticmethod
    def effective_heating_set_temperature_in_celsius(
        *,
        set_heating_temperature_in_celsius: float,
        energy_manager_modifier_in_kelvin: float,
        night_setback_modifier_in_kelvin: float,
    ) -> float:
        """Return the heating set point of a step: the configured one shifted by both L2 signals, in °C.

        The energy manager raises the heating set point on a PV surplus and the night setback lowers it during its
        window; the two shifts add. For example, 20 °C with a +2 K raise and a -4 K setback gives 18 °C.

        Args:
            set_heating_temperature_in_celsius: The configured heating set point, in °C.
            energy_manager_modifier_in_kelvin: The energy manager's raise, in K; 0 K when it sends none.
            night_setback_modifier_in_kelvin: The night setback's lowering, in K; 0 K outside its window.

        Returns:
            The effective heating set point, in °C.
        """
        return set_heating_temperature_in_celsius + energy_manager_modifier_in_kelvin + night_setback_modifier_in_kelvin

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Publish the configured and the effective room band of this pass.

        The outputs are a function of the two shifts of the same pass, so they follow the energy manager and the night
        setback in every pass, forced or not.
        """
        stsv.set_output_value(self.set_heating_temperature_channel, self.config.set_heating_temperature_in_celsius)
        stsv.set_output_value(self.set_cooling_temperature_channel, self.config.set_cooling_temperature_in_celsius)
        stsv.set_output_value(
            self.effective_set_heating_temperature_channel,
            self.effective_heating_set_temperature_in_celsius(
                set_heating_temperature_in_celsius=self.config.set_heating_temperature_in_celsius,
                energy_manager_modifier_in_kelvin=stsv.get_input_value(self.energy_manager_modifier_channel),
                night_setback_modifier_in_kelvin=stsv.get_input_value(self.night_setback_modifier_channel),
            ),
        )
        stsv.set_output_value(
            self.effective_set_cooling_temperature_channel, self.config.set_cooling_temperature_in_celsius
        )

    def write_to_report(self) -> List[str]:
        """Return the report lines of the thermostat: its configuration.

        Returns:
            One line per configuration field.
        """
        return self.config.get_string_dict()

    @staticmethod
    def get_cost_capex(
        config: RoomThermostatConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Return no investment: the thermostat is control logic, not a device.

        Returns:
            The zero investment.
        """
        return CapexCostDataClass.get_default_capex_cost_data_class()
