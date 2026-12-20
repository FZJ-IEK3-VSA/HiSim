"""District heating module.

This module provides the :class:`DistrictHeating` component and the
:class:`DistrictHeatingController` for simulating a district heating
supply to space heating and domestic hot water circuits.
"""

# Owned
# import importlib
from dataclasses import dataclass
import logging
from typing import ClassVar, List, Optional, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim.components.dual_circuit_system import DiverterValve, DualCircuitHotWater
from hisim.components.shared import SetTemperatureConfig
from hisim import hydronics
from hisim import loadtypes as lt
from hisim.energy_port import EnergyPort, FluidLoop, LoopFluid
from hisim.loadtypes import (
    DesignSupplyClass,
    EnergyBalanceCarrier,
    EnergyRole,
    HeatingMode,
    LoadTypes,
    Units,
    ComponentType,
    OutputAggregation,
)
from hisim.component import (
    L1ControllerComponent,
    PhysicsComponent,
    ComponentConnection,
    SingleTimeStepValues,
    ComponentInput,
    ComponentOutput,
    OpexCostDataClass,
    CapexCostDataClass,
)
from hisim.config import (
    ComponentID,
    ConfigBase,
    DisplayConfig,
    FactContribution,
    Sizable,
    Size,
    SizingContext,
    concrete,
    preset,
    sized_field,
)
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.simple_water_storage import SimpleDHWStorage
from hisim.components.configuration import (
    EmissionFactorsAndCostsForFuelsConfig,
)
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pumps import FixedLiftPump
from hisim.postprocessing.kpi_computation.kpi_structure import (
    KpiEntry,
    KpiTagEnumClass,
)
from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions
from hisim.economics.facts import CostRelevance


@dataclass_json
@dataclass
class DistrictHeatingConfig(ConfigBase):
    """Configuration of the District Heating class.

    A house's connection to a district heating network, serving space heating and, optionally,
    domestic hot water. The named default is :meth:`preset_standard`, and the one field that
    depends on the building is sizable, so the preset leaves it ``AUTO`` and ``.resolve(ctx)``
    copies the building's heating load into it. An author who knows the contracted connection
    pins the field instead::

        DistrictHeatingConfig.preset_standard("DistrictHeating").resolve(
            SizingContext(heating_load_in_watt=7780.75)
        )

    The connection burns nothing on site, which is why :attr:`HEATING_VALUE_IN_KWH_PER_LITER`
    and :attr:`FUEL_DENSITY_IN_KG_PER_M3` are ``None``: the meter that accounts the heat taken
    from the network has no litres and no kilograms to convert into.
    """

    MAIN_CLASS = "hisim.components.generic_district_heating.DistrictHeating"

    #: The carrier this connection delivers, contributed for the meter that accounts it. A
    #: constant rather than a field: district heat is what makes this class district heating, and
    #: a connection delivering oil would be a different component.
    ENERGY_CARRIER: ClassVar[LoadTypes] = LoadTypes.DISTRICTHEATING

    #: Heating value of the fuel, ``None`` because the network burns its fuel elsewhere and
    #: delivers kilowatt hours of heat. Contributed so that a meter beside this connection copies
    #: the absence instead of stating a value for a fuel the house never sees.
    HEATING_VALUE_IN_KWH_PER_LITER: ClassVar[Optional[float]] = None

    #: Density of the fuel, ``None`` for the same reason as the heating value above.
    FUEL_DENSITY_IN_KG_PER_M3: ClassVar[Optional[float]] = None

    #: The supply temperatures the connection is built for, contributed as the sizing fact
    #: ``generator_design_supply_class``: a district heating substation is ``CONVENTIONAL``, so the radiators
    #: beside it are designed for 70/55 °C (owner decision D11 of 2026-12-10).
    DESIGN_SUPPLY_CLASS: ClassVar[DesignSupplyClass] = DesignSupplyClass.CONVENTIONAL

    component_id: ComponentID
    #: Whether the connection also prepares domestic hot water, in which case it declares the DHW
    #: inputs and outputs and prioritises that demand over space heating.
    with_domestic_hot_water_preparation: bool = False
    #: Whether the substation pumps its space-heating loop (D16 of ``roadmap/fluid_loops_spec.md``). False, the
    #: default and the only value it supports yet: the substation has no space-heating pump and heats the flow the
    #: heat distribution system pumps, passing it on. True is refused until a pump model for that side exists.
    pumps_space_heating_loop: bool = False
    #: CO2 footprint of investment in kg. Unset throughout the repository, which is what makes
    #: postprocessing look the connection up in the cost database instead.
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years
    lifetime_in_years: Optional[float] = None
    # maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: Optional[float] = None
    # subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: Optional[float] = None
    #: Largest thermal power the connection may draw from the network, the contracted connected
    #: load. Sizable: left ``AUTO`` it is the building's heating load exactly, the connection
    #: covering the design load with no reserve.
    connected_load_in_w: Sizable[float] = sized_field(rule=Size.HEATING_LOAD_IN_WATT, unit=Units.WATT)

    @staticmethod
    def sizing_facts(config: "DistrictHeatingConfig", ctx: SizingContext) -> dict:
        """Contributes the connection's resolved power, its carrier and its design-supply class for the components around it.

        Runs after the connection itself resolved, so the power is the final concrete number
        whether it came from the law, from the preset or from an override. The fuel half is the
        three class constants: the meter accounting the heat taken from the network copies them
        instead of stating a carrier and two constants of its own, exactly as it copies a
        boiler's. The design-supply class, :attr:`DESIGN_SUPPLY_CLASS`, is what the
        heat-distribution controller designs its emitters for.

        Args:
            config: this district heating configuration, fully resolved.
            ctx: the sizing context; unused, every value is this config's own.

        Returns:
            dict: the five facts named in :attr:`SIZING_CONTRIBUTIONS`.
        """
        del ctx
        return {
            "maximal_thermal_power_in_watt": concrete(config.connected_load_in_w),
            "energy_carrier": DistrictHeatingConfig.ENERGY_CARRIER,
            "heating_value_of_fuel_in_kwh_per_liter": DistrictHeatingConfig.HEATING_VALUE_IN_KWH_PER_LITER,
            "fuel_density_in_kg_per_m3": DistrictHeatingConfig.FUEL_DENSITY_IN_KG_PER_M3,
            "generator_design_supply_class": DistrictHeatingConfig.DESIGN_SUPPLY_CLASS,
        }

    #: Sizing facts this config contributes: its resolved power, under the name the
    #: heating-generator family shares, its carrier plus the two fuel constants, for the meter
    #: that accounts what it delivers, and its design-supply class for the heat-distribution controller. With two generators in one scenario each is addressable as
    #: "<its name>.maximal_thermal_power_in_watt" and a consumer must say which one it means.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(
            facts=(
                "maximal_thermal_power_in_watt",
                "energy_carrier",
                "heating_value_of_fuel_in_kwh_per_liter",
                "fuel_density_in_kg_per_m3",
                "generator_design_supply_class",
            ),
            compute=sizing_facts,
        ),
    )

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "DistrictHeatingConfig":
        """A house's connection to a district heating network, scaled to the building it heats.

        The only preset the class has, and it pins almost nothing: a connection to a network has
        no technology to name and no catalogue to pick from -- what distinguishes one from
        another is how much power it is contracted for, and that stays ``AUTO`` so it is copied
        from the building's heating load. Space heating only, with the investment costs left to
        the cost database.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            DistrictHeatingConfig: The preset configuration, connected load unsized.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass(frozen=True)
class SpaceHeatingCircuit:

    """The substation's space-heating circuit in one step: its heat, its supply and the flow it heats.

    A value object, so the four quantities cannot be swapped by position. The flow is the heat distribution
    system's, which pumps it.
    """

    #: The heat the circuit delivers, in W.
    thermal_power_in_watt: float
    #: The heat of the step, in Wh.
    thermal_energy_in_watt_hour: float
    #: The circuit's supply temperature, in °C.
    supply_temperature_in_celsius: float
    #: The circuit's mass flow, in kg/s.
    mass_flow_in_kg_per_second: float

    @staticmethod
    def idle(*, supply_temperature_in_celsius: float) -> "SpaceHeatingCircuit":
        """Return the circuit of a step without space heating: no heat, no flow, its supply at its return.

        Args:
            supply_temperature_in_celsius: The circuit's return temperature, which the idle supply equals, in °C.
        """
        return SpaceHeatingCircuit(
            thermal_power_in_watt=0.0,
            thermal_energy_in_watt_hour=0.0,
            supply_temperature_in_celsius=supply_temperature_in_celsius,
            mass_flow_in_kg_per_second=0.0,
        )


class DistrictHeating(PhysicsComponent):
    """District heating component.

    This component delivers heat from a district heating network to a
    space-heating circuit and, optionally, a domestic hot water (DHW)
    circuit. Its operation is modulated by a
    :class:`DistrictHeatingController`, and the maximum thermal power
    the connection can deliver is configurable via
    :attr:`DistrictHeatingConfig.connected_load_in_w`.
    """

    cost_relevance = CostRelevance.PRICED

    # Inputs
    HeatingMode = "HeatingMode"

    # Inputs for space heating
    DeltaTemperatureNeededForSH = "DeltaTemperatureNeededForSH"  # how much water temperature needs to be increased
    WaterInputTemperatureSh = "WaterInputTemperatureSh"
    WaterInputMassFlowRateFromHeatDistributionSystem = "WaterInputMassFlowRateFromHeatDistributionSystem"

    # Inputs for DHW
    DeltaTemperatureNeededForDHW = "DeltaTemperatureNeededForDHW"
    SupplyTemperatureSetForDHWInCelsius = "SupplyTemperatureSetForDHWInCelsius"
    WaterInputTemperatureDhw = "WaterInputTemperatureDhw"
    #: The hot-water loop's flow returning to the substation, in kg/s: its own flow, passed back by the tank.
    WaterInputMassFlowRateReturningDhw = "WaterInputMassFlowRateReturningDhw"

    # Output
    WaterOutputShTemperature = "WaterOutputShTemperature"
    ThermalOutputShPower = "ThermalOutputShPower"
    ThermalOutputShEnergy = "ThermalOutputShEnergy"
    WaterOutputShMassFlowRate = "WaterOutputShMassFlowRate"
    WaterOutputDhwTemperature = "WaterOutputDhwTemperature"
    ThermalOutputDhwPower = "ThermalOutputDhwPower"
    ThermalOutputDhwEnergy = "ThermalOutputDhwEnergy"
    WaterOutputDhwMassFlowRate = "WaterOutputDhwMassFlowRate"
    #: The heat taken from the network in this step, what the meter bills: space heating plus hot water (Wh).
    DistrictHeatDrawn = "DistrictHeatDrawn"

    #: The lift over which the hot-water circuit's pump flow carries the connected load, in K: the pump runs at
    #: ``m = P_connected / (c * 100 K)``, so a connected load of 15 kW pumps 0.0359 kg/s. The owner fixed this flow
    #: at the connected load over a 100 K lift on 2026-10-09 (owner decision: the flow the former
    #: ``P_connected * lift / 100 K`` regulation implied).
    DHW_PUMP_DESIGN_LIFT_IN_KELVIN: ClassVar[float] = 100.0

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: DistrictHeatingConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Construct all the neccessary attributes."""
        if my_display_config is None:
            my_display_config = DisplayConfig(display_in_webtool=True)
        self.district_heating_config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        #: The hot-water circuit's pump: it carries the heat it is given over :attr:`DHW_PUMP_DESIGN_LIFT_IN_KELVIN`,
        #: ``m = Q / (c 100 K)``, without bounds. The substation gives it its connected load, so the flow is constant:
        #: for example, 15 kW pump 0.0359 kg/s. The space-heating circuit has no pump of its own, it reads the heat
        #: distribution system's flow.
        self.hot_water_pump: FixedLiftPump = FixedLiftPump(target_lift_in_kelvin=self.DHW_PUMP_DESIGN_LIFT_IN_KELVIN)
        # The substation's two water loops (complete Sankey spec §5.1): the heat it gives is what they carry. It
        # supplies both and cools neither. It pumps its hot-water loop; its space-heating loop runs on the
        # distribution system's flow, as its configuration states (pumps_space_heating_loop, D16 of
        # roadmap/fluid_loops_spec.md). A substation without hot-water preparation tags no channel with the hot-water
        # loop.
        if self.config.pumps_space_heating_loop:
            raise ValueError(
                f"{self.component_name}: pumps_space_heating_loop is true, but the district-heating substation has no "
                "space-heating pump: it heats the flow the heat distribution system pumps. Leave it false and let the "
                "heat distribution system pump the loop (pumps_the_distribution_loop)."
            )
        self.space_heating_loop = FluidLoop(
            "space_heating",
            carrier=EnergyBalanceCarrier.SPACE_HEATING_HEAT,
            fluid=LoopFluid.WATER,
            supplies=True,
            may_cool=False,
            pumps=self.config.pumps_space_heating_loop,
        )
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
            self.component_name,
            DistrictHeating.HeatingMode,
            LoadTypes.ANY,
            Units.ANY,
            True,
        )
        self.delta_temperature_for_dhw_channel: ComponentInput = self.add_input(
            self.component_name,
            DistrictHeating.DeltaTemperatureNeededForDHW,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.delta_temperature_for_sh_channel: ComponentInput = self.add_input(
            self.component_name,
            DistrictHeating.DeltaTemperatureNeededForSH,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.water_input_temperature_sh_channel: ComponentInput = self.add_input(
            self.component_name,
            DistrictHeating.WaterInputTemperatureSh,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
            fluid_loop=self.space_heating_loop.temperature_in,
        )
        self.water_input_mass_flow_rate_sh_channel: ComponentInput = self.add_input(
            self.component_name,
            DistrictHeating.WaterInputMassFlowRateFromHeatDistributionSystem,
            LoadTypes.WARM_WATER,
            Units.KG_PER_SEC,
            True,
            fluid_loop=self.space_heating_loop.flow_in,
        )
        # The tank's step mean, the hot-water circuit's return; a substation without a tank has no such input.
        self.water_input_temperature_dhw_channel: Optional[ComponentInput] = None
        if with_hot_water:
            self.supply_temperature_set_for_dhw_in_celsius_channel: ComponentInput = self.add_input(
                self.component_name,
                DistrictHeating.SupplyTemperatureSetForDHWInCelsius,
                LoadTypes.TEMPERATURE,
                Units.CELSIUS,
                True,
            )
            self.water_input_temperature_dhw_channel = self.add_input(
                self.component_name,
                DistrictHeating.WaterInputTemperatureDhw,
                LoadTypes.TEMPERATURE,
                Units.CELSIUS,
                True,
                fluid_loop=self.hot_water_loop.temperature_in,
            )
            self.water_input_mass_flow_dhw_channel: ComponentInput = self.add_input(
                self.component_name,
                DistrictHeating.WaterInputMassFlowRateReturningDhw,
                LoadTypes.WARM_WATER,
                Units.KG_PER_SEC,
                False,
                fluid_loop=self.hot_water_loop.flow_in,
            )

        # Outputs Space Heating
        self.water_mass_flow_sh_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            DistrictHeating.WaterOutputShMassFlowRate,
            LoadTypes.WARM_WATER,
            Units.KG_PER_SEC,
            output_description=(
                "Water mass flow rate for space heating, kg/s: the flow the heat distribution system pumps, which the "
                "substation heats and passes on while its space-heating circuit runs, 0 while it idles."
            ),
            fluid_loop=self.space_heating_loop.flow_out,
        )
        self.water_output_temperature_sh_channel: ComponentOutput = self.add_output(
            self.component_name,
            DistrictHeating.WaterOutputShTemperature,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            output_description="Water output temperature for space heating.",
            fluid_loop=self.space_heating_loop.temperature_out,
        )
        self.thermal_output_power_sh_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalOutputShPower,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description="Thermal power output for space heating",
        )
        self.thermal_output_energy_sh_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalOutputShEnergy,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT_HOUR,
            output_description="Thermal energy output for space heating",
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.DISTRICT_HEAT),
        )

        # Outputs DHW
        self.water_mass_flow_dhw_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            DistrictHeating.WaterOutputDhwMassFlowRate,
            LoadTypes.WARM_WATER,
            Units.KG_PER_SEC,
            output_description="Water mass flow rate for domestic hot water.",
            fluid_loop=self.hot_water_loop.flow_out if with_hot_water else None,
        )
        self.water_output_temperature_dhw_channel: ComponentOutput = self.add_output(
            self.component_name,
            DistrictHeating.WaterOutputDhwTemperature,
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
        )
        self.district_heat_drawn_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DistrictHeatDrawn,
            load_type=LoadTypes.DISTRICTHEATING,
            unit=Units.WATT_HOUR,
            output_description=(
                "Heat taken from the district heating network in this timestep: the sum of "
                "ThermalOutputShEnergy and ThermalOutputDhwEnergy, since the connection has no loss of its own. "
                "No meter reads it; the meter reads the two energy outputs."
            ),
        )
        self.thermal_output_energy_dhw_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalOutputDhwEnergy,
            load_type=LoadTypes.WARM_WATER,
            unit=Units.WATT_HOUR,
            output_description="Thermal energy output for domestic hot water.",
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.DISTRICT_HEAT),
        )
        self.add_default_connections(self.get_default_connections_from_district_heating_controller())
        self.add_default_connections(self.get_default_connections_from_heat_distribution_system())
        if with_hot_water:
            self.add_default_connections(self.get_default_connections_from_simple_dhw_storage())

    def get_default_connections_from_district_heating_controller(
        self,
    ):
        """Get Controller District Heating default connections."""
        # use importlib for importing the other component in order to avoid circular-import errors
        component_class = DistrictHeatingController
        connections = []
        controller_classname = component_class.get_classname()
        connections.append(
            ComponentConnection(
                DistrictHeating.HeatingMode,
                controller_classname,
                component_class.OperatingMode,
            )
        )
        connections.append(
            ComponentConnection(
                DistrictHeating.DeltaTemperatureNeededForDHW,
                controller_classname,
                component_class.DeltaTemperatureNeededForDHW,
            )
        )
        connections.append(
            ComponentConnection(
                DistrictHeating.DeltaTemperatureNeededForSH,
                controller_classname,
                component_class.DeltaTemperatureNeededForSH,
            )
        )
        if self.config.with_domestic_hot_water_preparation:
            connections.append(
                ComponentConnection(
                    DistrictHeating.SupplyTemperatureSetForDHWInCelsius,
                    controller_classname,
                    component_class.SupplyTemperatureSetForDHWInCelsius,
                )
            )
        return connections

    def get_default_connections_from_heat_distribution_system(
        self,
    ):
        """Get heat distribution system default connections."""

        component_class = HeatDistribution
        connections = []
        hws_classname = component_class.get_classname()
        connections.append(
            ComponentConnection(
                DistrictHeating.WaterInputTemperatureSh,
                hws_classname,
                component_class.WaterTemperatureOutput,
            )
        )
        connections.append(
            ComponentConnection(
                DistrictHeating.WaterInputMassFlowRateFromHeatDistributionSystem,
                hws_classname,
                component_class.WaterMassFlowHDS,
            )
        )
        return connections

    def get_default_connections_from_simple_dhw_storage(
        self,
    ) -> List[ComponentConnection]:
        """Return the default connections from the hot-water tank: the hot-water circuit's return and its flow back.

        The substation pumps the hot-water circuit itself and books its heat from its own flow; it reads the
        temperature the tank sends back and, as the loop's fourth wire, its own flow passed back by the tank's primary
        coil, which it does not compute with. For example, a tank whose step mean is 50 °C sends 50 °C back to the
        substation, which heats that water to its hot-water supply temperature.

        Returns:
            The connections from ``SimpleDHWStorage.StepMeanWaterTemperatureToHeatGeneratorInCelsius`` to
            ``WaterInputTemperatureDhw`` and from ``SimpleDHWStorage.WaterMassFlowRateToHeatGenerator`` to
            ``WaterInputMassFlowRateReturningDhw``.
        """

        component_class = SimpleDHWStorage
        connections = []
        hws_classname = component_class.get_classname()
        connections.append(
            ComponentConnection(
                DistrictHeating.WaterInputTemperatureDhw,
                hws_classname,
                component_class.StepMeanWaterTemperatureToHeatGeneratorInCelsius,
            )
        )
        connections.append(
            ComponentConnection(
                DistrictHeating.WaterInputMassFlowRateReturningDhw,
                hws_classname,
                component_class.WaterMassFlowRateToHeatGenerator,
            )
        )
        return connections

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def write_to_report(self) -> List[str]:
        """Write a report."""
        return self.district_heating_config.get_string_dict()

    def i_save_state(self) -> None:
        """Save the current state."""
        pass

    def i_restore_state(self) -> None:
        """Restore the previous state."""
        pass

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    #: The largest lift the controller may ask for, in K; a larger one points at a broken controller. A stated
    #: plausibility estimate borrowed from the hot-water pump's 100 K design lift
    #: (:attr:`DHW_PUMP_DESIGN_LIFT_IN_KELVIN`); :meth:`_check_delta_temperature` applies the same 100 K bound to
    #: both the hot-water and space-heating circuits.
    MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN: ClassVar[float] = 100.0

    def i_simulate(
        self,
        timestep: int,
        stsv: SingleTimeStepValues,
        force_convergence: bool,
    ) -> None:
        """Run the circuits the controller's mode asks for and publish their heat and the heat drawn from the network.

        The substation books the heat its circuits' water carries, and the network bills the sum of both circuits.
        Under ``force_convergence`` the outputs of the iteration before stay, which keeps the balance consistent:
        the storages integrate what the frozen supply carries.

        Raises:
            ValueError: If the mode is unknown, a lift is implausible, or the hot water takes the whole connected
                load in parallel mode.
        """
        if force_convergence:
            return
        heating_mode = HeatingMode(stsv.get_input_value(self.heating_mode_channel))
        if heating_mode in DiverterValve.CHARGING_MODES:
            hot_water = self.hot_water_circuit_of_step(stsv, timestep)
        elif heating_mode in (HeatingMode.SPACE_HEATING, HeatingMode.OFF):
            hot_water = hydronics.FluidStream.idle(
                t_return_c=DualCircuitHotWater.return_temperature_in_celsius(stsv, self.water_input_temperature_dhw_channel)
            )
        else:
            raise ValueError("Unknown heating mode")
        if heating_mode in (HeatingMode.SPACE_HEATING, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL):
            space_heating = self.space_heating_circuit_of_step(stsv, timestep, heating_mode, hot_water.power_w)
        else:
            space_heating = SpaceHeatingCircuit.idle(
                supply_temperature_in_celsius=stsv.get_input_value(self.water_input_temperature_sh_channel)
            )
        self.publish_circuits(stsv, space_heating, hot_water)

    def hot_water_circuit_of_step(self, stsv: SingleTimeStepValues, timestep: int) -> hydronics.FluidStream:
        """Return the hot-water circuit of a step with a hot-water request, from the controller's lift and set point.

        Raises:
            ValueError: If the lift is negative or implausibly large.
        """
        lift_in_kelvin = stsv.get_input_value(self.delta_temperature_for_dhw_channel)
        self._check_delta_temperature(lift_in_kelvin, timestep)
        return self.hot_water_circuit(
            return_temperature_in_celsius=DualCircuitHotWater.return_temperature_in_celsius(
                stsv, self.water_input_temperature_dhw_channel
            ),
            lift_in_kelvin=lift_in_kelvin,
            supply_temperature_set_in_celsius=stsv.get_input_value(
                self.supply_temperature_set_for_dhw_in_celsius_channel
            ),
            connected_load_in_watt=concrete(self.config.connected_load_in_w),
            pump=self.hot_water_pump,
        )

    def space_heating_circuit_of_step(
        self,
        stsv: SingleTimeStepValues,
        timestep: int,
        heating_mode: "lt.HeatingMode",
        hot_water_power_in_watt: float,
    ) -> "SpaceHeatingCircuit":
        """Return the space-heating circuit of a step with a space-heating request.

        In parallel mode the space heating gets the connected load the hot water leaves.

        Raises:
            ValueError: If the lift is implausible, or the hot water takes the whole connected load in parallel mode.
        """
        lift_in_kelvin = stsv.get_input_value(self.delta_temperature_for_sh_channel)
        self._check_delta_temperature(lift_in_kelvin, timestep)
        connected_load_in_watt = concrete(self.config.connected_load_in_w)
        if heating_mode == HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL:
            if connected_load_in_watt - hot_water_power_in_watt <= 0:
                raise ValueError(
                    f"Thermal load for DHW {hot_water_power_in_watt}W is equal or higher "
                    f"than maximal connected load {connected_load_in_watt}. "
                )
            available_load_in_watt = connected_load_in_watt - hot_water_power_in_watt
        else:
            available_load_in_watt = connected_load_in_watt
        return self._calculate_space_heating_outputs(
            stsv.get_input_value(self.water_input_mass_flow_rate_sh_channel),
            lift_in_kelvin,
            stsv.get_input_value(self.water_input_temperature_sh_channel),
            available_load_in_w=available_load_in_watt,
        )

    def publish_circuits(
        self, stsv: SingleTimeStepValues, space_heating: "SpaceHeatingCircuit", hot_water: hydronics.FluidStream
    ) -> None:
        """Publish both circuits and the heat drawn from the network, which is the sum of their heats."""
        hot_water_energy_in_watt_hour = (
            hot_water.power_w
            * self.my_simulation_parameters.seconds_per_timestep
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )
        stsv.set_output_value(self.thermal_output_power_dhw_channel, hot_water.power_w)
        stsv.set_output_value(self.thermal_output_energy_dhw_channel, hot_water_energy_in_watt_hour)
        stsv.set_output_value(self.water_output_temperature_dhw_channel, hot_water.t_supply_c)
        stsv.set_output_value(self.water_mass_flow_dhw_output_channel, hot_water.mass_flow_kg_per_s)
        stsv.set_output_value(self.thermal_output_power_sh_channel, space_heating.thermal_power_in_watt)
        stsv.set_output_value(self.thermal_output_energy_sh_channel, space_heating.thermal_energy_in_watt_hour)
        stsv.set_output_value(self.water_output_temperature_sh_channel, space_heating.supply_temperature_in_celsius)
        stsv.set_output_value(self.water_mass_flow_sh_output_channel, space_heating.mass_flow_in_kg_per_second)
        stsv.set_output_value(
            self.district_heat_drawn_channel, hot_water_energy_in_watt_hour + space_heating.thermal_energy_in_watt_hour
        )

    def _check_delta_temperature(self, delta_temperature: float, timestep: int) -> None:
        """Refuse a lift that is negative or larger than :attr:`MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN`, naming the step.

        Raises:
            ValueError: If the lift is negative, which would ask the substation to cool, or implausibly large.
        """
        if delta_temperature < 0:
            raise ValueError(
                f"Delta temperature is {delta_temperature} °C"
                "but it should not be negative because district heating cannot provide cooling. "
                "Please check your district heating controller."
            )
        if delta_temperature > self.MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN:
            raise ValueError(
                f"Delta temperature is {delta_temperature} °C in timestep {timestep}." "This is way too high. "
            )

    def _calculate_space_heating_outputs(
        self,
        water_mass_flow_rate_in_kg_per_s: float,
        delta_temperature_needed_in_celsius: float,
        water_input_temperature_deg_c: float,
        available_load_in_w: float,
    ) -> "SpaceHeatingCircuit":
        """Return the space-heating circuit at the distribution system's flow, its lift limited by the available load.

        The substation lifts the distribution system's flow by the lift its controller asks for, unless that heat
        exceeds the available load; then the lift is what the load can carry. For example, 0.2 kg/s asked for a
        10 K lift take 8360 W; with 5 kW available the lift is 5.98 K.
        """
        specific_heat_in_joule_per_kg_per_kelvin = hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
        thermal_power_delivered_in_w = (
            water_mass_flow_rate_in_kg_per_s * specific_heat_in_joule_per_kg_per_kelvin * delta_temperature_needed_in_celsius
        )

        if thermal_power_delivered_in_w > available_load_in_w:
            # make sure that not more power is delivered than available
            logging.debug("The needed thermal power for space heating is higher than the maximum connected load.")
            thermal_power_delivered_in_w = available_load_in_w
            delta_temperature_achieved = thermal_power_delivered_in_w / (
                water_mass_flow_rate_in_kg_per_s * specific_heat_in_joule_per_kg_per_kelvin
            )
            water_output_temperature_deg_c = water_input_temperature_deg_c + delta_temperature_achieved
        else:
            water_output_temperature_deg_c = water_input_temperature_deg_c + delta_temperature_needed_in_celsius

        thermal_energy_delivered_in_watt_hour = (
            thermal_power_delivered_in_w
            * self.my_simulation_parameters.seconds_per_timestep
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )
        return SpaceHeatingCircuit(
            thermal_power_in_watt=thermal_power_delivered_in_w,
            thermal_energy_in_watt_hour=thermal_energy_delivered_in_watt_hour,
            supply_temperature_in_celsius=water_output_temperature_deg_c,
            mass_flow_in_kg_per_second=water_mass_flow_rate_in_kg_per_s,
        )

    @staticmethod
    def hot_water_circuit(
        *,
        return_temperature_in_celsius: float,
        lift_in_kelvin: float,
        supply_temperature_set_in_celsius: float,
        connected_load_in_watt: float,
        pump: FixedLiftPump,
    ) -> hydronics.FluidStream:
        """Return the substation's hot-water circuit for one step: its flow, its supply and the heat it carries.

        The substation is a power-limited heat exchanger. While the controller asks for hot water (a positive lift),
        its pump (:attr:`hot_water_pump`) runs at ``m = P_connected / (c DHW_PUMP_DESIGN_LIFT_IN_KELVIN)``
        and it supplies the return plus the design lift, which is what the connected load can carry at that flow,
        throttled at the controller's set temperature (:func:`hisim.hydronics.throttled_supply_temperature_c`) and
        never below the return. A connected load of 0 W therefore pumps no water and carries no heat. The heat it
        books, and the network bills, is what that water carries, ``m c (T_sup - T_ret)``. Without a request the
        circuit moves no water. For example, a 15 kW connection with a 50 °C return and a 70 °C set temperature pumps
        0.0359 kg/s, supplies 70 °C and delivers 3 kW.

        Args:
            return_temperature_in_celsius: The circuit's return temperature, the tank's step mean, in °C.
            lift_in_kelvin: The lift the controller asks for, in K; 0 or less asks for no hot water.
            supply_temperature_set_in_celsius: The supply temperature the controller aims at, in °C.
            connected_load_in_watt: The substation's connected load, in W.
            pump: The substation's hot-water pump, :attr:`hot_water_pump`.

        Returns:
            The circuit's mass flow, supply temperature and heat.
        """
        if lift_in_kelvin <= 0:
            return hydronics.FluidStream.idle(t_return_c=return_temperature_in_celsius)
        pumped = pump.operating_point(
            heat_power_in_watt=connected_load_in_watt, return_temperature_in_celsius=return_temperature_in_celsius
        )
        mass_flow_in_kg_per_second = pumped.mass_flow_in_kg_per_second
        supply_temperature_in_celsius = hydronics.throttled_supply_temperature_c(
            unthrottled_supply_c=pumped.supply_temperature_in_celsius,
            return_c=return_temperature_in_celsius,
            supply_limit_c=supply_temperature_set_in_celsius,
        )
        return hydronics.FluidStream.carrying(
            mass_flow_kg_per_s=mass_flow_in_kg_per_second,
            t_supply_c=supply_temperature_in_celsius,
            t_return_c=return_temperature_in_celsius,
        )

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, consisting of energy and maintenance costs.

        The total heat consumption is rounded once from the unrounded sum of both parts; each part is
        rounded separately for its own KPI. Energy cost and CO2 are derived from the unrounded total,
        so they stay aligned with the fuel meter.
        """
        sh_consumption_in_kwh = None
        dhw_consumption_in_kwh = None
        for index, output in enumerate(all_outputs):
            if (
                output.component_name == self.component_name
                and output.load_type == LoadTypes.HEATING
                and output.field_name == self.ThermalOutputShPower
                and output.unit == Units.WATT
            ):
                sh_consumption_in_kwh = (
                    sum(postprocessing_results.iloc[:, index])
                    * self.my_simulation_parameters.seconds_per_timestep
                    / 3.6e6
                )
            if (
                output.component_name == self.component_name
                and output.load_type == LoadTypes.WARM_WATER
                and output.field_name == self.ThermalOutputDhwPower
                and output.unit == Units.WATT
            ):
                dhw_consumption_in_kwh = (
                    sum(postprocessing_results.iloc[:, index])
                    * self.my_simulation_parameters.seconds_per_timestep
                    / 3.6e6
                )
        assert sh_consumption_in_kwh is not None
        assert dhw_consumption_in_kwh is not None
        unrounded_total_consumption_in_kwh = sh_consumption_in_kwh + dhw_consumption_in_kwh
        total_consumption_in_kwh = round(unrounded_total_consumption_in_kwh, 1)
        sh_consumption_in_kwh = round(sh_consumption_in_kwh, 1)
        dhw_consumption_in_kwh = round(dhw_consumption_in_kwh, 1)

        emissions_and_cost_factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(
            self.my_simulation_parameters.year, self.my_simulation_parameters.country
        )
        co2_per_unit = emissions_and_cost_factors.district_heating_footprint_in_kg_per_kwh
        euro_per_unit = emissions_and_cost_factors.district_heating_costs_in_euro_per_kwh
        co2_per_simulated_period_in_kg = unrounded_total_consumption_in_kwh * co2_per_unit
        opex_energy_cost_per_simulated_period_in_euro = unrounded_total_consumption_in_kwh * euro_per_unit

        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=opex_energy_cost_per_simulated_period_in_euro,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=co2_per_simulated_period_in_kg,
            total_consumption_in_kwh=total_consumption_in_kwh,
            consumption_for_domestic_hot_water_in_kwh=dhw_consumption_in_kwh,
            consumption_for_space_heating_in_kwh=sh_consumption_in_kwh,
            loadtype=LoadTypes.DISTRICTHEATING,
            kpi_tag=KpiTagEnumClass.DISTRICT_HEATING,
        )

        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(
        config: DistrictHeatingConfig,
        simulation_parameters: SimulationParameters,
    ) -> CapexCostDataClass:
        """Returns investment cost, CO2 emissions and lifetime."""
        component_type = ComponentType.DISTRICT_HEATING
        kpi_tag = KpiTagEnumClass.DISTRICT_HEATING
        unit = Units.KILOWATT
        size_of_energy_system = concrete(config.connected_load_in_w) * 1e-3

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

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""

        list_of_kpi_entries: List[KpiEntry] = []
        opex_dataclass = self.get_cost_opex(
            all_outputs=all_outputs,
            postprocessing_results=postprocessing_results,
        )
        assert isinstance(self.config, DistrictHeatingConfig)
        capex_dataclass = self.get_cost_capex(self.config, self.my_simulation_parameters)

        # Energy related KPIs
        energy_consumption = KpiEntry(
            name="Total energy consumption",
            unit="kWh",
            value=opex_dataclass.total_consumption_in_kwh,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(energy_consumption)

        sh_energy_consumption = KpiEntry(
            name="Energy consumption for space heating",
            unit="kWh",
            value=opex_dataclass.consumption_for_space_heating_in_kwh,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(sh_energy_consumption)

        dhw_energy_consumption = KpiEntry(
            name="Energy consumption for domestic hot water",
            unit="kWh",
            value=opex_dataclass.consumption_for_domestic_hot_water_in_kwh,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(dhw_energy_consumption)

        # Economic and environmental KPIs
        capex = KpiEntry(
            name="CAPEX - Investment cost",
            unit="EUR",
            value=capex_dataclass.capex_investment_cost_in_euro,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(capex)

        co2_footprint_capex = KpiEntry(
            name="CAPEX - CO2 Footprint",
            unit="kg",
            value=capex_dataclass.device_co2_footprint_in_kg,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(co2_footprint_capex)

        opex = KpiEntry(
            name="OPEX - Energy costs",
            unit="EUR",
            value=opex_dataclass.opex_energy_cost_in_euro,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(opex)

        maintenance_costs = KpiEntry(
            name="OPEX - Maintenance costs",
            unit="EUR",
            value=opex_dataclass.opex_maintenance_cost_in_euro,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(maintenance_costs)

        co2_footprint = KpiEntry(
            name="OPEX - CO2 Footprint",
            unit="kg",
            value=opex_dataclass.co2_footprint_in_kg,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(co2_footprint)

        total_costs = KpiEntry(
            name="Total Costs (CAPEX for simulated period + OPEX fuel and maintenance)",
            unit="EUR",
            value=capex_dataclass.capex_investment_cost_for_simulated_period_in_euro
            + opex_dataclass.opex_energy_cost_in_euro
            + opex_dataclass.opex_maintenance_cost_in_euro,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(total_costs)

        total_co2_footprint = KpiEntry(
            name="Total CO2 Footprint (CAPEX for simulated period + OPEX)",
            unit="kg",
            value=capex_dataclass.device_co2_footprint_for_simulated_period_in_kg + opex_dataclass.co2_footprint_in_kg,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(total_co2_footprint)
        return list_of_kpi_entries


@dataclass_json
@dataclass
class DistrictHeatingControllerConfig(ConfigBase):
    """Configuration of the district heating connection's controller.

    The valve logic in front of the connection: it decides each time step whether the heat
    taken from the network goes to space heating, to domestic hot water, to both at once or
    nowhere. It aims space heating at the supply temperature the heating curve publishes and
    heats only in the heating season the curve publishes, so the controller switches off on the
    same day as the circuit it feeds. The named default is :meth:`preset_standard`::

        DistrictHeatingControllerConfig.preset_standard("DistrictHeatingController")
    """

    MAIN_CLASS = "hisim.components.generic_district_heating.DistrictHeatingController"

    component_id: ComponentID
    #: Whether the connection this controls also prepares domestic hot water, in which case
    #: the controller reads the vessel's temperature and can prioritise it over space heating.
    with_domestic_hot_water_preparation: bool = False
    #: Width of the hysteresis band on the water temperature, in kelvin: how far below the
    #: requested flow temperature the water may fall before heat is taken again. The 15 K is a stated estimate
    #: resting on the shipped bands of the sibling dual-circuit controllers: 15 K at the electric heater
    #: (`ElectricHeatingControllerConfig`) and 10 K at the boiler (`GenericBoilerControllerConfig`); no
    #: district-heating controller datasheet or measurement was available, so the wider 15 K band is kept,
    #: putting the 60 °C charge's switch-on point at 45 °C.
    hysteresis_water_temperature_offset_in_celsius: float = 15.0
    #: Whether space heating and hot water may be served in the same time step. False makes
    #: the two exclusive, with hot water taking precedence.
    parallel_space_heating_and_dhw_option: bool = False

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "DistrictHeatingControllerConfig":
        """The one district heating controller the fleet runs.

        The field defaults are that controller: space heating only, exclusive of hot water
        where the connection prepares it as well, and a fifteen-kelvin hysteresis band on
        the water temperature (the stated estimate on
        :attr:`hysteresis_water_temperature_offset_in_celsius`).

        Args:
            name: Instance name of the controller in the simulation.

        Returns:
            The configuration.
        """
        return cls(component_id=ComponentID(name=name))


class DistrictHeatingController(L1ControllerComponent):
    """District Heating Controller."""

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    WaterTemperatureInputFromHeatDistributionSystem = "WaterTemperatureInputFromHeatDistributionSystem"
    # The heating curve's signals: the space-heating supply temperature to aim at, and the heating season.
    SpaceHeatingSupplyTemperatureSetInCelsius = "SpaceHeatingSupplyTemperatureSetInCelsius"
    HeatingSeason = "HeatingSeason"

    # Relevant when used for dhw as well
    WaterTemperatureInputFromWarmWaterStorage = "WaterTemperatureInputFromWarmWaterStorage"

    # Outputs
    DeltaTemperatureNeededForDHW = "DeltaTemperatureNeededForDHW"
    DeltaTemperatureNeededForSH = "DeltaTemperatureNeededForSH"
    #: The supply temperature the substation's hot-water circuit aims at: the tank's start temperature plus the lift
    #: the controller asks for. Declared only with hot-water preparation.
    SupplyTemperatureSetForDHWInCelsius = "SupplyTemperatureSetForDHWInCelsius"
    OperatingMode = "HeatingMode"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: DistrictHeatingControllerConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Construct all the neccessary attributes."""
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.district_heating_controller_config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.build()

        # input channel
        self.water_temperature_input_channel_sh: ComponentInput = self.add_input(
            self.component_name,
            self.WaterTemperatureInputFromHeatDistributionSystem,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.supply_temperature_set_channel: ComponentInput = self.add_input(
            self.component_name,
            self.SpaceHeatingSupplyTemperatureSetInCelsius,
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

        if self.config.with_domestic_hot_water_preparation:
            self.water_temperature_input_channel_dhw: ComponentInput = self.add_input(
                self.component_name,
                self.WaterTemperatureInputFromWarmWaterStorage,
                LoadTypes.TEMPERATURE,
                Units.CELSIUS,
                True,
            )

        self.delta_temperature_for_dhw_to_district_heating_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.DeltaTemperatureNeededForDHW,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            output_description=f"here a description for {self.DeltaTemperatureNeededForDHW} will follow.",
        )
        self.delta_temperature_for_sh_to_district_heating_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.DeltaTemperatureNeededForSH,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            output_description=f"here a description for {self.DeltaTemperatureNeededForSH} will follow.",
        )
        if self.config.with_domestic_hot_water_preparation:
            self.supply_temperature_set_for_dhw_in_celsius_channel: ComponentOutput = self.add_output(
                self.component_name,
                self.SupplyTemperatureSetForDHWInCelsius,
                LoadTypes.TEMPERATURE,
                Units.CELSIUS,
                output_description=(
                    "The supply temperature the hot-water circuit aims at: the tank's start temperature plus the lift "
                    "asked for (DeltaTemperatureNeededForDHW), so the tank's start temperature itself while no hot "
                    "water is asked for."
                ),
            )

        self.controller_mode: HeatingMode
        self.previous_controller_mode: HeatingMode

        self.heating_mode_output_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.OperatingMode,
            LoadTypes.ANY,
            Units.ANY,
            output_description="Operating mode of district heating.",
            aggregation=OutputAggregation.NONE,
        )

        self.add_default_connections(self.get_default_connections_from_heat_distribution())
        self.add_default_connections(self.get_default_connections_from_heating_curve())

        if self.config.with_domestic_hot_water_preparation:
            self.add_default_connections(self.get_default_connections_from_simple_dhw_storage())

    def get_default_connections_from_simple_dhw_storage(
        self,
    ):
        """Get simple_water_storage default connections."""

        connections = []
        storage_classname = SimpleDHWStorage.get_classname()
        connections.append(
            ComponentConnection(
                DistrictHeatingController.WaterTemperatureInputFromWarmWaterStorage,
                storage_classname,
                # the tank's start-of-step temperature T0: the controller decides on a value the step's
                # iteration does not move
                SimpleDHWStorage.WaterTemperatureAtStartOfStepInCelsius,
            )
        )
        return connections

    def get_default_connections_from_heat_distribution(
        self,
    ):
        """Get heat ditribution default connections."""

        connections = []
        source_classname = HeatDistribution.get_classname()
        connections.append(
            ComponentConnection(
                DistrictHeatingController.WaterTemperatureInputFromHeatDistributionSystem,
                source_classname,
                HeatDistribution.WaterTemperatureOutput,
            )
        )
        return connections

    @staticmethod
    def get_default_connections_from_heating_curve() -> List[ComponentConnection]:
        """Return the connections of the supply temperature set point and the heating season from the heating curve.

        Returns:
            The two connections.
        """
        return [
            ComponentConnection(
                DistrictHeatingController.SpaceHeatingSupplyTemperatureSetInCelsius,
                HeatingCurveController.get_classname(),
                HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius,
            ),
            ComponentConnection(
                DistrictHeatingController.HeatingSeason,
                HeatingCurveController.get_classname(),
                HeatingCurveController.HeatingSeason,
            ),
        ]

    def build(
        self,
    ) -> None:
        """Build function.

        The function sets important constants and parameters for the calculations.
        """
        # Sth
        # warm water should aim for 55°C, should be 60°C when leaving heat generator, see source below
        # https://www.umweltbundesamt.de/umwelttipps-fuer-den-alltag/heizen-bauen/warmwasser#undefined
        self.warm_water_temperature_aim_in_celsius: float = 60.0
        DiverterValve.require_valid_hysteresis(
            hysteresis_in_kelvin=self.config.hysteresis_water_temperature_offset_in_celsius,
            set_temperature_in_celsius=self.warm_water_temperature_aim_in_celsius,
            field_name="hysteresis_water_temperature_offset_in_celsius",
            controller_description="The district heating controller",
        )
        self.controller_mode = HeatingMode.OFF
        self.previous_controller_mode = self.controller_mode

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_save_state(self) -> None:
        """Make the mode the step ended with the next step's start mode."""
        self.previous_controller_mode = self.controller_mode

    def i_restore_state(self) -> None:
        """Restore nothing: every pass decides from the start-of-step mode, which no pass changes.

        The end-of-step mode is not reset either. An unforced pass overwrites it; under forced convergence it stays
        the mode of the last unforced pass, the one the held output shows.
        """

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def write_to_report(
        self,
    ) -> List[str]:
        """Write important variables to report."""
        return self.district_heating_controller_config.get_string_dict()

    def i_simulate(
        self,
        timestep: int,
        stsv: SingleTimeStepValues,
        force_convergence: bool,
    ) -> None:
        """Simulate the district heating comtroller."""

        if force_convergence:
            return

        # Retrieves inputs
        water_temperature_input_from_heat_distibution_in_celsius = stsv.get_input_value(
            self.water_temperature_input_channel_sh
        )

        heating_flow_temperature_from_heat_distribution_in_celsius = stsv.get_input_value(
            self.supply_temperature_set_channel
        )
        water_temperature_input_from_warm_water_storage_in_celsius = None
        if self.config.with_domestic_hot_water_preparation:
            water_temperature_input_from_warm_water_storage_in_celsius = stsv.get_input_value(
                self.water_temperature_input_channel_dhw
            )

        # Determine which operating mode to use in dual-circuit system
        delta_temperature_for_dhw_in_celsius, delta_temperature_for_space_heating_in_celsius = (
            self.determine_operating_mode(
                stsv.get_input_value(self.heating_season_channel) > 0.5,
                water_temperature_input_from_heat_distibution_in_celsius,
                heating_flow_temperature_from_heat_distribution_in_celsius,
                water_temperature_input_from_warm_water_storage_in_celsius,
            )
        )
        stsv.set_output_value(
            self.delta_temperature_for_dhw_to_district_heating_channel,
            delta_temperature_for_dhw_in_celsius,
        )
        stsv.set_output_value(
            self.delta_temperature_for_sh_to_district_heating_channel,
            delta_temperature_for_space_heating_in_celsius,
        )
        if water_temperature_input_from_warm_water_storage_in_celsius is not None:
            stsv.set_output_value(
                self.supply_temperature_set_for_dhw_in_celsius_channel,
                water_temperature_input_from_warm_water_storage_in_celsius + delta_temperature_for_dhw_in_celsius,
            )
        stsv.set_output_value(self.heating_mode_output_channel, self.controller_mode.value)

    def determine_operating_mode(
        self,
        is_heating_season: bool,
        sh_current_temperature_deg_c: float,
        sh_set_temperature_deg_c: float,
        dhw_current_temperature_deg_c: Optional[float],
    ) -> Tuple[float, float]:
        """Determine operating mode."""

        self.controller_mode = DiverterValve.determine_operating_mode(
            with_domestic_hot_water_preparation=self.config.with_domestic_hot_water_preparation,
            current_controller_mode=self.previous_controller_mode,
            is_heating_season=is_heating_season,
            water_temperature_input_sh_in_celsius=sh_current_temperature_deg_c,
            water_temperature_input_dhw_in_celsius=(
                dhw_current_temperature_deg_c if self.config.with_domestic_hot_water_preparation else None
            ),
            set_temperatures=SetTemperatureConfig(
                set_temperature_space_heating_in_celsius=sh_set_temperature_deg_c,
                set_temperature_dhw_in_celsius=self.warm_water_temperature_aim_in_celsius,
                hysteresis_water_temperature_offset_in_celsius=self.config.hysteresis_water_temperature_offset_in_celsius,
            ),
            parallel_space_heating_and_dhw_option=self.config.parallel_space_heating_and_dhw_option,
        )

        if self.controller_mode == HeatingMode.SPACE_HEATING:
            # delta temperature should not be negative because district heating cannot provide cooling
            delta_temperature_for_space_heating_in_celsius = float(
                max(
                    sh_set_temperature_deg_c - sh_current_temperature_deg_c,
                    0.0,
                )
            )
            delta_temperature_for_dhw_in_celsius = 0.0
        elif self.controller_mode == HeatingMode.DOMESTIC_HOT_WATER:
            assert dhw_current_temperature_deg_c is not None
            delta_temperature_for_dhw_in_celsius = DualCircuitHotWater.lift_in_kelvin(
                aim_temperature_in_celsius=self.warm_water_temperature_aim_in_celsius,
                storage_temperature_in_celsius=dhw_current_temperature_deg_c,
                hysteresis_in_kelvin=self.config.hysteresis_water_temperature_offset_in_celsius,
            )
            delta_temperature_for_space_heating_in_celsius = 0.0
        elif self.controller_mode == HeatingMode.OFF:
            delta_temperature_for_dhw_in_celsius = 0.0
            delta_temperature_for_space_heating_in_celsius = 0.0
        elif self.controller_mode == HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL:
            assert dhw_current_temperature_deg_c is not None
            delta_temperature_for_dhw_in_celsius = DualCircuitHotWater.lift_in_kelvin(
                aim_temperature_in_celsius=self.warm_water_temperature_aim_in_celsius,
                storage_temperature_in_celsius=dhw_current_temperature_deg_c,
                hysteresis_in_kelvin=self.config.hysteresis_water_temperature_offset_in_celsius,
            )
            delta_temperature_for_space_heating_in_celsius = float(
                max(
                    sh_set_temperature_deg_c - sh_current_temperature_deg_c,
                    0.0,
                )
            )
        else:
            raise ValueError("District Heating Controller control_signal unknown.")
        return delta_temperature_for_dhw_in_celsius, delta_temperature_for_space_heating_in_celsius

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, consisting of electricity costs and revenues."""
        opex_cost_data_class = OpexCostDataClass.get_default_opex_cost_data_class()
        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(
        config: DistrictHeatingControllerConfig,
        simulation_parameters: SimulationParameters,
    ) -> CapexCostDataClass:  # pylint: disable=unused-argument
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
