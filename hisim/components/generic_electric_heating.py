"""Electric Heating Module."""

import math
from dataclasses import dataclass, field
from typing import Any, ClassVar, List, NamedTuple, Optional, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import hydronics, loadtypes as lt
from hisim.component import ComponentConnection, ComponentInput, ComponentOutput, L1ControllerComponent, PhysicsComponent, SingleTimeStepValues
from hisim.config import (
    ComponentID,
    ConfigBase,
    ConfigSizingError,
    DisplayConfig,
    FactContribution,
    Sizable,
    Size,
    SizingContext,
    concrete,
    preset,
    require_positive_power_or_unsized,
    sized_field,
)
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort, FluidLoop, LoopFluid, StatisticTag
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.explicit_state_controller import ExplicitStateController
from hisim.loadtypes import EnergyBalanceCarrier, EnergyRole, HeatingMode, InandOutputType, LoadTypes, OutputAggregation, StatisticRole, Units
from hisim.part_load import PartLoadRule
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pi_thermostat import PiThermostatValve, PiValveDecision
from hisim.subcomponents.pumps import ControllerLiftPump
from hisim.subcomponents.valves import DiverterValve


@dataclass_json
@dataclass
class ElectricHeatingConfig(ConfigBase):
    """Configuration of the Electric Heating class.

    Direct electric heating -- a radiator, an electric boiler, a fan heater -- serving space
    heating and, optionally, domestic hot water. The named default is :meth:`preset_resistive`,
    and the one field that depends on the building is sizable, so the preset leaves it ``AUTO``
    and ``.resolve(ctx)`` copies the building's heating load into it. An author who knows the
    appliance pins the field instead::

        ElectricHeatingConfig.preset_resistive("ElectricHeating").resolve(
            SizingContext(heating_load_in_watt=7780.75)
        )

    ``maximum_electric_power_w`` is both the electric and the thermal cap: the component sets its
    thermal output equal to its electric input, so the heat delivered is limited by this field
    alone.
    """

    MAIN_CLASS = "hisim.components.generic_electric_heating.ElectricHeating"

    component_id: ComponentID
    #: Whether the appliance also heats domestic hot water, in which case it declares the DHW
    #: inputs and outputs and prioritises that demand over space heating.
    with_domestic_hot_water_preparation: bool = False
    #: Largest electric power the appliance draws, and therefore also the largest thermal power
    #: it delivers. Sizable: left ``AUTO`` it is the building's heating load exactly, the
    #: appliance covering the design load with no reserve.
    maximum_electric_power_w: Sizable[float] = sized_field(rule=Size.HEATING_LOAD_IN_WATT, unit=Units.WATT)
    #: The highest supply temperature the hot-water side delivers, °C. A charge whose return plus lift would exceed
    #: it is throttled to it. 80 °C is the usual upper setting of the thermostat of a
    #: domestic electric water heater, whose safety cut-out acts above it (EN 60335-2-21); it lies above the
    #: controller's 75 °C hot-water supply aim (the 60 °C aim plus its 15 K hysteresis).
    maximal_dhw_supply_temperature_in_celsius: float = field(default=80.0, metadata={"unit": Units.CELSIUS})

    def __post_init__(self) -> None:
        """Refuse a concrete maximum electric power that is not finite or not above 0 W."""
        self.require_valid_power()

    def require_valid_power(self) -> None:
        """Refuse a stated maximum electric power that is not a finite number above 0 W.

        The heater asks again when it is built and before the first step, since a setup may change the field in between.

        Raises:
            ValueError: If the power is stated and is not a finite number above 0 W.
        """
        require_positive_power_or_unsized(self.maximum_electric_power_w, "ElectricHeatingConfig.maximum_electric_power_w")

    @staticmethod
    def sizing_facts(config: "ElectricHeatingConfig", ctx: SizingContext) -> dict:
        """Contributes the appliance's resolved thermal power for the components around it.

        Runs after the appliance itself resolved, so the value is the final concrete number
        whether it came from the law, from the preset or from an override. The contributed
        quantity is ``maximum_electric_power_w`` unconverted: resistive heating delivers as much
        heat as it draws current, and the component caps both space heating and domestic hot
        water at that one number.

        Args:
            config: this electric heating configuration, fully resolved.
            ctx: the sizing context; unused, the value is this config's own.

        Returns:
            dict: the one fact named in :attr:`SIZING_CONTRIBUTIONS`.
        """
        del ctx
        config.require_valid_power()
        power = concrete(config.maximum_electric_power_w)
        if power is None or isinstance(power, str):
            raise ConfigSizingError(f"ElectricHeatingConfig.maximum_electric_power_w must be concrete, got {power!r}.")
        return {"maximal_thermal_power_in_watt": power}

    #: Sizing facts this config contributes: its resolved thermal power, under the name the
    #: heating-generator family shares, so a consumer sizes from electric heating exactly as it
    #: sizes from a boiler. With two generators in one scenario each is addressable as
    #: "<its name>.maximal_thermal_power_in_watt" and a consumer must say which one it means.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution.with_provenance({"maximal_thermal_power_in_watt": ("maximum_electric_power_w",)}, compute=sizing_facts),
    )

    @preset
    @classmethod
    def preset_resistive(cls, name: str) -> "ElectricHeatingConfig":
        """Resistive electric heating, scaled to the building it heats.

        The field defaults are that appliance: every watt drawn becomes a watt of heat, for space
        heating only. What the preset does
        not fix is how large the appliance is: ``maximum_electric_power_w`` stays ``AUTO`` so
        that it is copied from the building's heating load.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            ElectricHeatingConfig: The preset configuration, power unsized.
        """
        return cls(component_id=ComponentID(name=name))


class SpaceHeatingDelivery(NamedTuple):
    """The heat an electric heater delivers to the rooms in one step.

    A value object, so the power and the energy cannot be swapped by position. The power is the controller's commanded
    share of the appliance's maximal electric power, at most what a hot-water charge in the same step leaves; the energy
    is this power over the length of the step. For example, half of 2 kW over 900 s is 1000 W and 250 Wh.
    """

    #: The heat flow into the rooms, in W.
    power_in_watt: float
    #: The heat of the step, in Wh.
    energy_in_watt_hour: float


class ElectricHeating(PhysicsComponent):
    """Electric Heating class.

    This component refers to direct electric heating like radiators, electric boilers, fan heaters etc.
    """

    cost_relevance = CostRelevance.PRICED

    # Inputs
    HeatingMode = "HeatingMode"

    # Inputs for space heating
    #: Dimensionless power share in ``[0, 1]`` commanded by the controller's PI room thermostat.
    SpaceHeatingPowerShare = "SpaceHeatingPowerShare"

    # Inputs for DHW
    DeltaTemperatureNeededForDHW = "DeltaTemperatureNeededForDHW"
    #: The hot-water supply temperature the controller aims at: the heater's hot-water supply never exceeds it.
    SupplyTemperatureSetForDHWInCelsius = "SupplyTemperatureSetForDHWInCelsius"
    WaterInputTemperatureDhw = "WaterInputTemperatureDhw"
    #: The hot-water loop's flow returning to the heater, in kg/s: its own flow, passed back by the tank.
    WaterInputMassFlowRateReturningDhw = "WaterInputMassFlowRateReturningDhw"

    #: The lift at which the hot-water side runs at its maximal power, in K: it regulates its power as
    #: ``P = P_max lift / 100 K``, so a 25 K lift draws a quarter of the maximal power.
    REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN: ClassVar[float] = 100.0

    #: The hot-water return temperature a heater without a hot-water tank uses for its idle hot-water circuit, in °C.
    #: Its hot-water circuit never runs, so the value only marks the circuit's published supply temperature.
    HOT_WATER_RETURN_WITHOUT_TANK_IN_CELSIUS: ClassVar[float] = 0.0

    # Output
    #: The largest share of the maximal power the heater can give the rooms in this step: 1 less the share the hot water takes.
    MaximumSpaceHeatingPowerShare = "MaximumSpaceHeatingPowerShare"
    ThermalOutputShPower = "ThermalOutputShPower"
    ThermalOutputShEnergy = "ThermalOutputShEnergy"

    WaterOutputDhwTemperature = "WaterOutputDhwTemperature"
    ThermalOutputDhwPower = "ThermalOutputDhwPower"
    ThermalOutputDhwEnergy = "ThermalOutputDhwEnergy"
    WaterOutputDhwMassFlowRate = "WaterOutputDhwMassFlowRate"
    ElectricOutputShPower = "ElectricOutputShPower"
    ElectricOutputShEnergy = "ElectricOutputShEnergy"
    ElectricOutputDhwPower = "ElectricOutputDhwPower"
    ElectricOutputDhwEnergy = "ElectricOutputDhwEnergy"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: ElectricHeatingConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Construct all the neccessary attributes."""
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.electric_heating_config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.config.require_valid_power()
        self.maximum_electric_power_in_watt: float = float(concrete(self.config.maximum_electric_power_w))
        #: The hot-water circuit's pump: it carries the power the heater regulates over the lift the controller asks
        #: for, ``m = P / (c lift)``, without bounds. For example, 1.5 kW over a 25 K lift pump 0.0144 kg/s. The rooms
        #: are heated directly, without a pump.
        self.hot_water_pump: ControllerLiftPump = ControllerLiftPump()
        # The heater's water loop to the hot-water tank (complete Sankey spec §5.1): the hot-water heat is what it
        # carries. The heater pumps and supplies it and never cools it. A heater without hot-water preparation tags
        # no channel with it.
        self.hot_water_loop = FluidLoop(
            "dhw",
            carrier=EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT,
            fluid=LoopFluid.WATER,
            supplies=True,
            may_cool=False,
            pumps=True,
        )
        with_hot_water = self.config.with_domestic_hot_water_preparation
        # Inputs
        self.heating_mode_channel: ComponentInput = self.add_input(
            self.component_name, ElectricHeating.HeatingMode, LoadTypes.ANY, Units.ANY, True
        )
        self.delta_temperature_for_dhw_channel: ComponentInput = self.add_input(
            self.component_name, ElectricHeating.DeltaTemperatureNeededForDHW, LoadTypes.TEMPERATURE, Units.KELVIN, True
        )
        self.space_heating_power_share_channel: ComponentInput = self.add_input(
            self.component_name, self.SpaceHeatingPowerShare, LoadTypes.ANY, Units.FRACTION, True
        )

        # The tank's step mean, the hot-water circuit's return; a heater without a tank has no such input.
        self.water_input_temperature_dhw_channel: Optional[ComponentInput] = None
        if with_hot_water:
            self.supply_temperature_set_for_dhw_in_celsius_channel: ComponentInput = self.add_input(
                self.component_name, ElectricHeating.SupplyTemperatureSetForDHWInCelsius, LoadTypes.TEMPERATURE, Units.CELSIUS, True
            )
            self.water_input_temperature_dhw_channel = self.add_input(
                self.component_name, ElectricHeating.WaterInputTemperatureDhw, LoadTypes.TEMPERATURE, Units.CELSIUS, True,
                fluid_loop=self.hot_water_loop.temperature_in,
            )
            self.water_input_mass_flow_dhw_channel: ComponentInput = self.add_input(
                self.component_name, ElectricHeating.WaterInputMassFlowRateReturningDhw, LoadTypes.WARM_WATER, Units.KG_PER_SEC, False,
                fluid_loop=self.hot_water_loop.flow_in,
            )

        self.maximum_space_heating_power_share_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.MaximumSpaceHeatingPowerShare,
            load_type=LoadTypes.ANY,
            unit=Units.FRACTION,
            output_description="The largest share of its maximal power the heater can give the rooms beside its hot-water charge, in [0, 1].",
            aggregation=OutputAggregation.NONE,
        )
        # Outputs Space Heating
        heater_statistic = StatisticTag(StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=self.maximum_electric_power_in_watt)
        self.thermal_output_power_sh_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalOutputShPower,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description="Thermal power output for space heating",
            energy_port=EnergyPort(EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT),
            statistic=heater_statistic,
        )
        self.thermal_output_energy_sh_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalOutputShEnergy,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT_HOUR,
            output_description="Thermal energy output for space heating",
        )
        self.electric_output_power_sh_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricOutputShPower,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            output_description="Electric power output for space heating",
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY),
        )
        self.electric_output_energy_sh_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricOutputShEnergy,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            output_description="Electric energy output for space heating",
        )

        # Outputs DHW
        self.water_mass_flow_dhw_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            ElectricHeating.WaterOutputDhwMassFlowRate,
            LoadTypes.WARM_WATER,
            Units.KG_PER_SEC,
            output_description="Water mass flow rate for domestic hot water.",
            fluid_loop=self.hot_water_loop.flow_out if with_hot_water else None,
        )
        self.water_output_temperature_dhw_channel: ComponentOutput = self.add_output(
            self.component_name,
            ElectricHeating.WaterOutputDhwTemperature,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            output_description="Water output temperature for domestic hot water.",
            fluid_loop=self.hot_water_loop.temperature_out if with_hot_water else None,
        )
        self.thermal_output_power_dhw_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalOutputDhwPower,
            load_type=LoadTypes.WARM_WATER,
            unit=Units.WATT,
            output_description="Thermal power output for domestic hot water.",
            statistic=heater_statistic,
        )
        self.thermal_output_energy_dhw_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalOutputDhwEnergy,
            load_type=LoadTypes.WARM_WATER,
            unit=Units.WATT_HOUR,
            output_description="Thermal energy output for domestic hot water.",
        )
        self.electric_output_power_dhw_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricOutputDhwPower,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            output_description="Electric power output for domestic hot water",
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY),
        )
        self.electric_output_energy_dhw_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricOutputDhwEnergy,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            output_description="Electric energy output for domestic hot water",
        )

        self.add_default_connections(self.get_default_connections_from_electric_heating_controller())
        if self.config.with_domestic_hot_water_preparation:
            self.add_default_connections(self.get_default_connections_from_simple_dhw_storage())
            self.add_default_connections(self.get_default_connections_from_stratified_dhw_storage())

    def get_default_connections_from_electric_heating_controller(
        self,
    ):
        """Return the heater's default connections from its controller: mode, power share, hot-water lift and set temperature.

        The set temperature is connected only when the heater prepares hot water, because only then does it declare
        the input that reads it.
        """
        controller_classname = "ElectricHeatingController"
        connections = [
            ComponentConnection(
                ElectricHeating.HeatingMode,
                controller_classname,
                "HeatingMode",
            ),
            ComponentConnection(
                ElectricHeating.SpaceHeatingPowerShare,
                controller_classname,
                "SpaceHeatingPowerShare",
            ),
            ComponentConnection(
                ElectricHeating.DeltaTemperatureNeededForDHW,
                controller_classname,
                "DeltaTemperatureNeededForDHW",
            ),
        ]
        if self.config.with_domestic_hot_water_preparation:
            connections.append(
                ComponentConnection(
                    ElectricHeating.SupplyTemperatureSetForDHWInCelsius,
                    controller_classname,
                    "SupplyTemperatureSetForDHWInCelsius",
                )
            )
        return connections

    def get_default_connections_from_simple_dhw_storage(
        self,
        hws_classname: str = "SimpleDHWStorage",
    ) -> List[ComponentConnection]:
        """Return the default connections from the hot-water tank: the hot-water circuit's return and its flow back.

        The heater pumps the hot-water circuit itself and books its heat from its own flow; it reads the temperature
        the tank sends back and, as the loop's fourth wire, its own flow passed back by the tank's primary coil, which
        it does not compute with. For example, a tank whose step mean is 50 °C sends 50 °C back to the heater, which
        heats that water to its hot-water supply temperature.

        Returns:
            The connections from ``<storage>.StepMeanWaterTemperatureToHeatGeneratorInCelsius`` to
            ``WaterInputTemperatureDhw`` and from ``<storage>.WaterMassFlowRateToHeatGenerator`` to
            ``WaterInputMassFlowRateReturningDhw``.
        """
        return [
            ComponentConnection(ElectricHeating.WaterInputTemperatureDhw, hws_classname, "StepMeanWaterTemperatureToHeatGeneratorInCelsius"),
            ComponentConnection(ElectricHeating.WaterInputMassFlowRateReturningDhw, hws_classname, "WaterMassFlowRateToHeatGenerator"),
        ]

    def get_default_connections_from_stratified_dhw_storage(self) -> List[ComponentConnection]:
        """Return the default connections from the stratified hot-water tank."""
        return self.get_default_connections_from_simple_dhw_storage("StratifiedDHWStorage")

    def i_prepare_simulation(self) -> None:
        """Validate the configured power before stepping the simulation."""
        self.config.require_valid_power()
        self.maximum_electric_power_in_watt = float(concrete(self.config.maximum_electric_power_w))

    def write_to_report(self) -> List[str]:
        """Write a report."""
        return self.electric_heating_config.get_string_dict()

    def i_save_state(self) -> None:
        """Save the current state."""
        pass

    def i_restore_state(self) -> None:
        """Restore the previous state."""
        pass

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def i_simulate(
        self,
        timestep: int,
        stsv: SingleTimeStepValues,
        force_convergence: bool,
    ) -> None:
        """Heat the rooms and the hot water as the controller's mode asks, and publish the heat and electricity.

        A direct electric heater turns its electricity into heat one to one, so every heat it publishes is also its
        electricity. The hot water comes first: the rooms get at most the power it leaves. It calculates in forced passes too.

        Raises:
            ValueError: If the mode is unknown, the lift of a hot-water charge is negative or above 100 K, or
                ``SpaceHeatingPowerShare`` lies outside [0, 1] or is not a number while the rooms are heated.
        """
        heating_mode = HeatingMode(stsv.get_input_value(self.heating_mode_channel))
        if heating_mode in DiverterValve.CHARGING_MODES:
            hot_water = self.hot_water_circuit_of_step(stsv, timestep)
        elif heating_mode in (HeatingMode.SPACE_HEATING, HeatingMode.OFF):
            hot_water = hydronics.FluidStream.idle(t_return_c=self.hot_water_return_temperature_in_celsius(stsv))
        else:
            raise ValueError("Unknown heating mode")
        maximum_power_share = self.maximum_space_heating_power_share(hot_water.power_w)
        stsv.set_output_value(self.maximum_space_heating_power_share_channel, maximum_power_share)
        space_heating = self.space_heating_delivery(stsv, heating_mode, maximum_power_share)
        self.publish_heat(stsv, space_heating, hot_water)

    def hot_water_return_temperature_in_celsius(self, stsv: SingleTimeStepValues) -> float:
        """Return the tank's step-mean temperature, the return of the hot-water circuit, or the marker without a tank, in °C."""
        if self.water_input_temperature_dhw_channel is None:
            return self.HOT_WATER_RETURN_WITHOUT_TANK_IN_CELSIUS
        return stsv.get_input_value(self.water_input_temperature_dhw_channel)

    def hot_water_circuit_of_step(self, stsv: SingleTimeStepValues, timestep: int) -> hydronics.FluidStream:
        """Return the hot-water circuit of a step that charges the tank, from the controller's lift and set point.

        Raises:
            ValueError: If the lift is negative or above 100 K.
        """
        lift_in_kelvin = stsv.get_input_value(self.delta_temperature_for_dhw_channel)
        self._check_delta_temperature(lift_in_kelvin, timestep)
        return self.hot_water_circuit(
            return_temperature_in_celsius=self.hot_water_return_temperature_in_celsius(stsv),
            lift_in_kelvin=lift_in_kelvin,
            supply_temperature_set_in_celsius=stsv.get_input_value(
                self.supply_temperature_set_for_dhw_in_celsius_channel
            ),
            maximal_supply_temperature_in_celsius=self.config.maximal_dhw_supply_temperature_in_celsius,
            maximal_power_in_watt=self.maximum_electric_power_in_watt,
            pump=self.hot_water_pump,
        )

    def maximum_space_heating_power_share(self, hot_water_power_in_watt: float) -> float:
        """Return the share of the maximal power a hot-water charge leaves for the rooms, from 0 to 1.

        For example, a 2 kW heater that charges the tank with 500 W has 0.75 left, and one that charges it with 2 kW has 0.

        Raises:
            ValueError: If ``hot_water_power_in_watt`` is negative, NaN or infinite.
        """
        if not 0.0 <= hot_water_power_in_watt < math.inf:
            raise ValueError(f"hot_water_power_in_watt must be finite and >= 0 W, got {hot_water_power_in_watt!r}.")
        if hot_water_power_in_watt == 0.0:
            return 1.0
        return max(0.0, 1.0 - hot_water_power_in_watt / self.maximum_electric_power_in_watt)

    def space_heating_delivery(
        self, stsv: SingleTimeStepValues, heating_mode: "lt.HeatingMode", maximum_power_share: float
    ) -> "SpaceHeatingDelivery":
        """Return the heat the heater delivers to the rooms in this step, as power and energy.

        In the two modes that heat the rooms the heater delivers ``SpaceHeatingPowerShare * maximum_electric_power_w``, at
        most the share the hot water leaves; in the others it delivers nothing.

        Args:
            stsv: The step's values, to read the commanded share from.
            heating_mode: The controller's mode.
            maximum_power_share: The share of the maximal power left for the rooms (:meth:`maximum_space_heating_power_share`).

        Returns:
            The heat to the rooms.

        Raises:
            ValueError: If ``SpaceHeatingPowerShare`` or ``maximum_power_share`` is outside ``[0, 1]`` or not a number.
        """
        maximum_power_share = PartLoadRule.validated_ratio(maximum_power_share, self.MaximumSpaceHeatingPowerShare)
        if heating_mode not in (HeatingMode.SPACE_HEATING, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL):
            return SpaceHeatingDelivery(power_in_watt=0.0, energy_in_watt_hour=0.0)
        power_share = PartLoadRule.validated_ratio(
            stsv.get_input_value(self.space_heating_power_share_channel), self.space_heating_power_share_channel.fullname
        )
        delivered_power_in_watt = min(power_share, maximum_power_share) * self.maximum_electric_power_in_watt
        return SpaceHeatingDelivery(
            power_in_watt=delivered_power_in_watt,
            energy_in_watt_hour=(
                delivered_power_in_watt
                * self.my_simulation_parameters.seconds_per_timestep
                / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
            ),
        )

    def publish_heat(
        self, stsv: SingleTimeStepValues, space_heating: "SpaceHeatingDelivery", hot_water: hydronics.FluidStream
    ) -> None:
        """Publish the rooms' heat, the hot-water circuit and the electricity, which equals the heat."""
        hot_water_energy_in_watt_hour = (
            hot_water.power_w
            * self.my_simulation_parameters.seconds_per_timestep
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )
        stsv.set_output_value(self.thermal_output_power_dhw_channel, hot_water.power_w)
        stsv.set_output_value(self.thermal_output_energy_dhw_channel, hot_water_energy_in_watt_hour)
        stsv.set_output_value(self.water_output_temperature_dhw_channel, hot_water.t_supply_c)
        stsv.set_output_value(self.water_mass_flow_dhw_output_channel, hot_water.mass_flow_kg_per_s)
        stsv.set_output_value(self.thermal_output_power_sh_channel, space_heating.power_in_watt)
        stsv.set_output_value(self.thermal_output_energy_sh_channel, space_heating.energy_in_watt_hour)
        # a direct electric heater: its electricity is its heat
        stsv.set_output_value(self.electric_output_power_sh_channel, space_heating.power_in_watt)
        stsv.set_output_value(self.electric_output_energy_sh_channel, space_heating.energy_in_watt_hour)
        stsv.set_output_value(self.electric_output_power_dhw_channel, hot_water.power_w)
        stsv.set_output_value(self.electric_output_energy_dhw_channel, hot_water_energy_in_watt_hour)

    def _check_delta_temperature(self, delta_temperature: float, timestep: int) -> None:
        """Refuse a hot-water lift that is negative or above 100 K, naming the step.

        Raises:
            ValueError: If the lift is negative, which would ask a heater to cool, or above 100 K.
        """
        if delta_temperature < 0:
            raise ValueError(
                f"Delta temperature is {delta_temperature} °C"
                "but it should not be negative because electric heating cannot provide cooling. "
                "Please check your electric heating controller."
            )
        if not delta_temperature <= self.REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN:
            raise ValueError(
                f"Delta temperature is {delta_temperature} °C in timestep {timestep}. "
                f"Expected a finite value between 0 and {self.REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN} K."
            )

    @staticmethod
    def hot_water_circuit(
        *,
        return_temperature_in_celsius: float,
        lift_in_kelvin: float,
        supply_temperature_set_in_celsius: float,
        maximal_supply_temperature_in_celsius: float,
        maximal_power_in_watt: float,
        pump: ControllerLiftPump,
    ) -> hydronics.FluidStream:
        """Return the electric heater's hot-water circuit for one step: its flow, its supply and the heat it carries.

        The heater holds the lift its controller asks for and regulates its power as
        ``P = P_max lift / REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN``, at most ``P_max``; its pump
        (:attr:`hot_water_pump`) runs ``m = P / (c lift)`` and the heater supplies the return plus the
        lift, capped at the lower of its maximal supply temperature and the controller's set temperature
        (:func:`hisim.hydronics.capped_hot_water_supply_temperature_c`). The heat is what the water carries,
        ``m c (T_sup - T_ret)``, which is ``P`` while nothing caps the supply. Without a lift the circuit moves no
        water. For example, a 6 kW heater asked for a 25 K lift on a 50 °C return heats with 1.5 kW at
        0.0144 kg/s and supplies 75 °C; with a 70 °C set temperature it supplies 70 °C and carries 1.2 kW.

        Args:
            return_temperature_in_celsius: The circuit's return temperature, the tank's step mean, in °C.
            lift_in_kelvin: The lift the controller asks for, in K; 0 or less asks for no hot water.
            supply_temperature_set_in_celsius: The supply temperature the controller aims at, in °C.
            maximal_supply_temperature_in_celsius: The heater's maximal hot-water supply temperature, in °C.
            maximal_power_in_watt: The heater's maximal electric power, in W.
            pump: The heater's hot-water pump, :attr:`hot_water_pump`.

        Returns:
            The circuit's mass flow, supply temperature and heat.
        """
        if lift_in_kelvin <= 0:
            return hydronics.FluidStream.idle(t_return_c=return_temperature_in_celsius)
        regulated_power_in_watt = min(
            maximal_power_in_watt * lift_in_kelvin / ElectricHeating.REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN,
            maximal_power_in_watt,
        )
        pumped = pump.operating_point(
            heat_power_in_watt=regulated_power_in_watt,
            return_temperature_in_celsius=return_temperature_in_celsius,
            lift_to_supply_set_temperature_in_kelvin=lift_in_kelvin,
        )
        mass_flow_in_kg_per_second = pumped.mass_flow_in_kg_per_second
        supply_temperature_in_celsius = hydronics.capped_hot_water_supply_temperature_c(
            unthrottled_supply_c=pumped.supply_temperature_in_celsius,
            return_c=return_temperature_in_celsius,
            maximal_supply_c=maximal_supply_temperature_in_celsius,
            set_supply_c=supply_temperature_set_in_celsius,
        )
        return hydronics.FluidStream.carrying(
            mass_flow_kg_per_s=mass_flow_in_kg_per_second,
            t_supply_c=supply_temperature_in_celsius,
            t_return_c=return_temperature_in_celsius,
        )

    def _electricity_consumption_in_kwh(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> tuple[float, float]:
        """Integrate space-heating and domestic-hot-water electricity demand in kWh."""
        sh_consumption_in_kwh = None
        dhw_consumption_in_kwh = None
        factor = self.my_simulation_parameters.seconds_per_timestep / 3.6e6
        for index, output in enumerate(all_outputs):
            if output.component_name != self.component_name or output.load_type != LoadTypes.ELECTRICITY or output.unit != Units.WATT:
                continue
            if output.field_name == self.ElectricOutputShPower:
                sh_consumption_in_kwh = sum(postprocessing_results.iloc[:, index]) * factor
            elif output.field_name == self.ElectricOutputDhwPower:
                dhw_consumption_in_kwh = sum(postprocessing_results.iloc[:, index]) * factor
        if sh_consumption_in_kwh is None:
            raise ValueError(f"Could not find {self.ElectricOutputShPower} output for component {self.component_name}")
        if dhw_consumption_in_kwh is None:
            raise ValueError(f"Could not find {self.ElectricOutputDhwPower} output for component {self.component_name}")
        return sh_consumption_in_kwh, dhw_consumption_in_kwh

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        sh_consumption_in_kwh, dhw_consumption_in_kwh = self._electricity_consumption_in_kwh(
            all_outputs, postprocessing_results
        )
        total_consumption_in_kwh = round(sh_consumption_in_kwh + dhw_consumption_in_kwh, 1)
        tag = KpiTagEnumClass.ELECTRIC_HEATING
        desc = self.component_name
        return [
            KpiEntry(name="Total energy consumption", unit="kWh", value=total_consumption_in_kwh, tag=tag, description=desc),
            KpiEntry(name="Energy consumption for space heating", unit="kWh", value=round(sh_consumption_in_kwh, 1), tag=tag, description=desc),
            KpiEntry(name="Energy consumption for domestic hot water", unit="kWh", value=round(dhw_consumption_in_kwh, 1), tag=tag, description=desc),
        ]


@dataclass_json
@dataclass
class ElectricHeatingControllerConfig(ConfigBase):
    """Configuration of the direct electric heating appliance's controller.

    The switch and the room control in front of the appliance: each time step it decides whether the heat goes to
    space heating, to domestic hot water, to both at once or nowhere, and which share of the
    maximal power holds the rooms at the room thermostat's set point. Space heating runs only in
    the heating season, which the heating curve (:class:`~hisim.components.heating_curve.HeatingCurveController`)
    publishes at the configured heating limit (default 15 °C for every building); the controller reads it from there
    instead of keeping a threshold of its own, so an electrically heated house switches off on the same day a
    water-heated one does. The named default is :meth:`preset_standard`.
    """

    MAIN_CLASS = "hisim.components.generic_electric_heating.ElectricHeatingController"

    component_id: ComponentID
    #: Whether the appliance this controls also prepares domestic hot water, in which case the
    #: controller reads the vessel's temperature and can prioritise it over space heating.
    with_domestic_hot_water_preparation: bool = False
    #: Width of the hysteresis band on the hot water temperature, in kelvin: how far below the
    #: 60 °C aim the vessel may cool before it is heated again, and the margin the controller
    #: adds to the delta temperature it then asks the appliance for.
    hysteresis_water_temperature_offset: float = 15.0
    #: Whether space heating and hot water may be served in the same time step. False makes the
    #: two exclusive, with hot water taking precedence.
    parallel_space_heating_and_dhw_option: bool = False

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "ElectricHeatingControllerConfig":
        """The one electric heating controller the fleet runs.

        The field defaults are that controller: space heating only, exclusive of hot water
        where the appliance prepares it as well, and a fifteen-kelvin hysteresis band on the
        vessel temperature.

        Args:
            name: Instance name of the controller in the simulation.

        Returns:
            The configuration.
        """
        return cls(component_id=ComponentID(name=name))


class _ElectricHeatingControllerStateFields(NamedTuple):
    """Tuple layout of :class:`ElectricHeatingControllerState`."""

    mode: HeatingMode
    delta_temperature_for_dhw_in_kelvin: float = 0.0
    space_heating_power_share: float = 0.0
    valve: PiValveDecision = PiValveDecision.shut()


class ElectricHeatingControllerState(_ElectricHeatingControllerStateFields):
    """The whole memory of the direct electric heating controller.

    It holds the published operating mode, hot-water lift and clamped space-heating power share, plus the PI room
    thermostat decision whose opening is bounded by the heater's available power share.
    """

    def __new__(
        cls,
        mode: HeatingMode,
        delta_temperature_for_dhw_in_kelvin: float = 0.0,
        space_heating_power_share: float = 0.0,
        valve: PiValveDecision = PiValveDecision.shut(),
    ) -> "ElectricHeatingControllerState":
        """Construct a controller state after checking mode, lift, share and valve consistency."""
        if not 0.0 <= space_heating_power_share <= 1.0:
            raise ValueError(f"space_heating_power_share must be in [0, 1], got {space_heating_power_share!r}.")
        if mode in DiverterValve.CHARGING_MODES:
            if not 0.0 <= delta_temperature_for_dhw_in_kelvin < math.inf:
                raise ValueError(f"delta_temperature_for_dhw_in_kelvin must be finite and >= 0, got {delta_temperature_for_dhw_in_kelvin!r}.")
        elif delta_temperature_for_dhw_in_kelvin != 0.0:
            raise ValueError(f"delta_temperature_for_dhw_in_kelvin must be 0.0 outside charging modes, got {delta_temperature_for_dhw_in_kelvin!r}.")
        if mode in (HeatingMode.SPACE_HEATING, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL):
            if space_heating_power_share <= 0.0 or valve.state != 1:
                raise ValueError(f"space-heating mode requires positive share and heating valve state, got {space_heating_power_share!r}, {valve.state!r}.")
        elif space_heating_power_share != 0.0:
            raise ValueError(f"outside space-heating modes requires space_heating_power_share == 0.0, got {space_heating_power_share!r}.")
        return super().__new__(cls, mode, delta_temperature_for_dhw_in_kelvin, space_heating_power_share, valve)

    def _replace(self, **kwargs: Any) -> "ElectricHeatingControllerState":  # type: ignore[override]  # pylint: disable=arguments-differ
        """Return a new state with selected fields replaced, re-enforcing invariants."""
        return type(self)(**{**self._asdict(), **kwargs})


class ElectricHeatingController(ExplicitStateController[ElectricHeatingControllerState], L1ControllerComponent):
    """L1 controller of direct electric heating: PI room-thermostat modulation and hot-water hysteresis.

    It reads the room thermostat's effective heating set point, the building's indoor air temperature and the heating
    curve's season, and runs :class:`hisim.subcomponents.pi_thermostat.PiThermostatValve` (2 K centred band, T_i = 1 h
    updated once per step with anti-windup, bracketed secant step on ``[0, 1]``) to command ``SpaceHeatingPowerShare``
    in the heating season. The hot water comes first: while the heater charges the tank, it publishes the share it has left
    for the rooms (``MaximumSpaceHeatingPowerShare``), and the integral of the thermostat waits while the rooms ask for more.
    When domestic hot water preparation is enabled, it also decides the hot-water charge mode
    and lift from the tank's start-of-step temperature. Everything it remembers lives in
    :class:`ElectricHeatingControllerState`.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    TemperatureIndoorAir = "TemperatureIndoorAir"
    EffectiveSetHeatingTemperatureInCelsius = "EffectiveSetHeatingTemperatureInCelsius"
    #: 1 on a day of the heating season, 0 otherwise, as the heating curve publishes it.
    HeatingSeason = "HeatingSeason"
    #: The largest share of its power the heater can give the rooms in this step, as the heater publishes it.
    MaximumSpaceHeatingPowerShare = "MaximumSpaceHeatingPowerShare"

    # Relevant when used for dhw as well
    WaterTemperatureInputFromWarmWaterStorage = "WaterTemperatureInputFromWarmWaterStorage"

    # Outputs
    DeltaTemperatureNeededForDHW = "DeltaTemperatureNeededForDHW"
    #: The hot-water supply temperature the controller aims at: its 60 °C aim plus its hysteresis, 75 °C by default.
    SupplyTemperatureSetForDHWInCelsius = "SupplyTemperatureSetForDHWInCelsius"
    OperatingMode = "HeatingMode"
    #: Continuous space-heating power share in ``[0, 1]``, modulated by the PI room thermostat.
    SpaceHeatingPowerShare = "SpaceHeatingPowerShare"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: ElectricHeatingControllerConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Construct the controller, validate its hysteresis and declare its ports."""
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.electric_heating_controller_config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        self.pi_valve = PiThermostatValve()
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.build()

        # Input channels
        self.room_temperature_channel: ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureIndoorAir,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.effective_set_heating_temperature_channel: ComponentInput = self.add_input(
            self.component_name,
            self.EffectiveSetHeatingTemperatureInCelsius,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        if self.config.with_domestic_hot_water_preparation:
            self.water_temperature_input_channel_dhw: ComponentInput = self.add_input(
                self.component_name,
                self.WaterTemperatureInputFromWarmWaterStorage,
                LoadTypes.TEMPERATURE,
                Units.CELSIUS,
                True,
            )
        self.heating_season_channel: ComponentInput = self.add_input(
            self.component_name,
            self.HeatingSeason,
            LoadTypes.ANY,
            Units.BINARY,
            True,
        )
        self.maximum_space_heating_power_share_channel: ComponentInput = self.add_input(
            self.component_name,
            self.MaximumSpaceHeatingPowerShare,
            LoadTypes.ANY,
            Units.FRACTION,
            True,
        )

        # Output channels
        self.delta_temperature_for_dhw_to_electric_heating_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.DeltaTemperatureNeededForDHW,
            LoadTypes.TEMPERATURE,
            Units.KELVIN,
            output_description="The lift the hot water still needs to reach its set temperature, a temperature difference in K; 0 while no hot water is charged.",
        )
        self.supply_temperature_set_for_dhw_in_celsius_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.SupplyTemperatureSetForDHWInCelsius,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            output_description=(
                "The hot-water supply temperature the controller aims at, the warm-water aim plus the hysteresis "
                "(75 °C by default). The heater's hot-water supply stops at it, so a charge ends at its target inside "
                "the step."
            ),
        )
        self.heating_mode_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.OperatingMode,
            LoadTypes.ANY,
            Units.ANY,
            output_description="Operating mode of electric heating.",
            aggregation=OutputAggregation.NONE,
        )
        self.space_heating_power_share_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.SpaceHeatingPowerShare,
            LoadTypes.ANY,
            Units.FRACTION,
            output_description=(
                "The continuous space-heating power share in [0, 1], modulated by the PI room thermostat and "
                "capped at MaximumSpaceHeatingPowerShare."
            ),
            aggregation=OutputAggregation.NONE,
        )

        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_room_thermostat())
        self.add_default_connections(self.get_default_connections_from_heating_curve())
        self.add_default_connections(self.get_default_connections_from_electric_heating())

        if self.config.with_domestic_hot_water_preparation:
            self.add_default_connections(self.get_default_connections_from_simple_dhw_storage())
            self.add_default_connections(self.get_default_connections_from_stratified_dhw_storage())

    @staticmethod
    def get_default_connections_from_building() -> List[ComponentConnection]:
        """Return the default connection of the building's indoor air temperature."""
        return [
            ComponentConnection(
                ElectricHeatingController.TemperatureIndoorAir,
                "Building",
                "TemperatureIndoorAir",
            ),
        ]

    @staticmethod
    def get_default_connections_from_room_thermostat() -> List[ComponentConnection]:
        """Return the default connection of the room thermostat's effective heating set point."""
        return [
            ComponentConnection(
                ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius,
                "RoomThermostat",
                "EffectiveSetHeatingTemperatureInCelsius",
            ),
        ]

    def get_default_connections_from_simple_dhw_storage(
        self,
        storage_classname: str = "SimpleDHWStorage",
    ) -> List[ComponentConnection]:
        """Get DHW storage default connections."""
        return [
            # the tank's start-of-step temperature T0: the controller decides on a value the step's iteration does not move
            ComponentConnection(
                ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage,
                storage_classname,
                "WaterTemperatureAtStartOfStepInCelsius",
            ),
        ]

    def get_default_connections_from_stratified_dhw_storage(self) -> List[ComponentConnection]:
        """Get stratified DHW storage default connections."""
        return self.get_default_connections_from_simple_dhw_storage("StratifiedDHWStorage")

    @staticmethod
    def get_default_connections_from_heating_curve() -> List[ComponentConnection]:
        """Return the default connection from the heating curve: the heating season it publishes.

        Returns:
            The one connection of ``HeatingSeason``.
        """
        return [
            ComponentConnection(
                ElectricHeatingController.HeatingSeason,
                "HeatingCurveController",
                "HeatingSeason",
            ),
        ]

    @staticmethod
    def get_default_connections_from_electric_heating() -> List[ComponentConnection]:
        """Return the default connection from the heater: the largest share of its power it can give the rooms."""
        return [
            ComponentConnection(
                ElectricHeatingController.MaximumSpaceHeatingPowerShare,
                "ElectricHeating",
                "MaximumSpaceHeatingPowerShare",
            ),
        ]

    def initial_state(self) -> ElectricHeatingControllerState:
        """Return the state before the first step: heater off with zero power share and zero integral."""
        return ElectricHeatingControllerState(mode=HeatingMode.OFF)

    def build(
        self,
    ) -> None:
        """Set static hot-water aim constants and validate the configured hysteresis."""
        # warm water should aim for 55°C, should be 60°C when leaving heat generator, see source below
        # https://www.umweltbundesamt.de/umwelttipps-fuer-den-alltag/heizen-bauen/warmwasser#undefined
        self.warm_water_temperature_aim_in_celsius: float = 60.0
        self.diverter_valve = DiverterValve(
            dhw_set_temperature_in_celsius=self.warm_water_temperature_aim_in_celsius,
            hysteresis_in_kelvin=self.config.hysteresis_water_temperature_offset,
            with_domestic_hot_water_preparation=self.config.with_domestic_hot_water_preparation,
            parallel_space_heating_and_dhw_option=self.config.parallel_space_heating_and_dhw_option,
        )
        # the supply temperature a hot-water charge aims at: the warm-water aim plus the hysteresis
        self.hot_water_supply_temperature_set_in_celsius: float = (
            self.warm_water_temperature_aim_in_celsius + self.config.hysteresis_water_temperature_offset
        )

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def write_to_report(
        self,
    ) -> List[str]:
        """Write important variables to report."""
        return self.electric_heating_controller_config.get_string_dict()

    def decide(
        self,
        *,
        timestep: int,
        stsv: SingleTimeStepValues,
        state: ElectricHeatingControllerState,
    ) -> ElectricHeatingControllerState:
        """Decide the heater's mode, hot-water lift and PI space-heating power share for this pass.

        A hot-water charge without the parallel option shuts the thermostat, whose integral then waits for the next step
        that heats the rooms; the end of the heating season sets it to 0.

        Args:
            timestep: The step.
            stsv: The step's values, to read the inputs from.
            state: The state at the start of the step.

        Returns:
            The state after this pass.
        """
        is_heating_season = stsv.get_input_value(self.heating_season_channel) > 0.5
        dhw_temperature_in_celsius = (
            stsv.get_input_value(self.water_temperature_input_channel_dhw)
            if self.config.with_domestic_hot_water_preparation
            else None
        )
        base_mode, delta_temperature_for_dhw_in_kelvin = self.determine_operating_mode(
            previous_mode=state.mode,
            is_heating_season=is_heating_season,
            dhw_current_temperature_deg_c=dhw_temperature_in_celsius,
        )
        if base_mode == HeatingMode.DOMESTIC_HOT_WATER:
            valve = PiValveDecision.shut(integral_heating=state.valve.integral_heating if is_heating_season else 0.0)
            space_heating_power_share = 0.0
        else:
            largest_opening = PartLoadRule.validated_ratio(
                stsv.get_input_value(self.maximum_space_heating_power_share_channel),
                self.maximum_space_heating_power_share_channel.fullname,
            )
            valve = self.pi_valve.decide_step(
                room_temperature_in_celsius=stsv.get_input_value(self.room_temperature_channel),
                set_heating_temperature_in_celsius=stsv.get_input_value(self.effective_set_heating_temperature_channel),
                set_cooling_temperature_in_celsius=None,
                is_heating_season=is_heating_season,
                at_step_start=state.valve,
                last_pass=self.state_of_last_free_pass.valve,
                timestep=timestep,
                seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
                largest_opening=largest_opening,
            )
            space_heating_power_share = min(valve.opening, largest_opening)
        mode = base_mode
        if space_heating_power_share == 0.0:
            mode = HeatingMode.DOMESTIC_HOT_WATER if base_mode in DiverterValve.CHARGING_MODES else HeatingMode.OFF
        return ElectricHeatingControllerState(
            mode=mode,
            delta_temperature_for_dhw_in_kelvin=delta_temperature_for_dhw_in_kelvin,
            space_heating_power_share=space_heating_power_share,
            valve=valve,
        )

    def publish(self, *, stsv: SingleTimeStepValues, state: ElectricHeatingControllerState) -> None:
        """Write ``DeltaTemperatureNeededForDHW``, ``SupplyTemperatureSetForDHWInCelsius``, ``HeatingMode`` and ``SpaceHeatingPowerShare``."""
        stsv.set_output_value(
            self.delta_temperature_for_dhw_to_electric_heating_channel,
            state.delta_temperature_for_dhw_in_kelvin,
        )
        stsv.set_output_value(
            self.supply_temperature_set_for_dhw_in_celsius_channel,
            self.hot_water_supply_temperature_set_in_celsius,
        )
        stsv.set_output_value(self.heating_mode_output_channel, state.mode.value)
        stsv.set_output_value(self.space_heating_power_share_channel, state.space_heating_power_share)

    def determine_operating_mode(
        self,
        *,
        previous_mode: HeatingMode,
        is_heating_season: bool,
        dhw_current_temperature_deg_c: Optional[float],
    ) -> Tuple[HeatingMode, float]:
        """Return the base operating mode and hot-water lift from the season and tank temperature.

        Args:
            previous_mode: Operating mode committed at the start of the step.
            is_heating_season: Whether the heating curve publishes this day as one of the heating season.
            dhw_current_temperature_deg_c: The hot-water tank's start-of-step temperature, in °C; None without hot
                water.

        Returns:
            Tuple of ``(mode, lift_in_kelvin)``, with ``lift_in_kelvin == 0.0`` when no hot-water charge runs.
        """
        mode = self.diverter_valve.determine_operating_mode(
            current_controller_mode=previous_mode,
            space_heating_requested=is_heating_season,  # no water circuit whose temperature could end the request
            dhw_storage_temperature_in_celsius=dhw_current_temperature_deg_c,
        )
        if mode in (HeatingMode.SPACE_HEATING, HeatingMode.OFF):
            return mode, 0.0
        if mode in (HeatingMode.DOMESTIC_HOT_WATER, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL):
            assert dhw_current_temperature_deg_c is not None
            lift = self.diverter_valve.hot_water_lift_in_kelvin(storage_temperature_in_celsius=dhw_current_temperature_deg_c)
            return mode, lift
        raise ValueError("Electric Heating Controller control_signal unknown.")

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        return []
