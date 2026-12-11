"""Simple air-conditioning component with a Carnot-efficiency cooling model and hysteresis controller.

This module provides a physically-grounded, minimal air-conditioning component for HiSim.
The :class:`SimpleAirConditioner` computes a Carnot-limited coefficient of performance (COP)
for cooling and delivers a negative thermal power (heat removed from the space) when commanded
by the :class:`SimpleAirConditionerController`.  The controller uses a hysteresis band around a
24 °C setpoint to avoid rapid on/off cycling.

Sign convention (matching the existing ``AirConditioner``):
    * ``ThermalPowerDelivered`` is **negative** when cooling.
    * ``ModulatingPowerSignal`` is **-1.0** for cooling at full capacity and **0.0** when off.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import component as cp
from hisim.component import (
    CapexCostDataClass,
    OpexCostDataClass,
)
from hisim.config import ConfigBase, ComponentID, DisplayConfig, FactContribution, SizingContext, preset
from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig
from hisim.postprocessing.kpi_computation.kpi_structure import (
    KpiEntry,
    KpiTagEnumClass,
)
from hisim.simulationparameters import SimulationParameters
from hisim.postprocessing.cost_and_emission_computation.capex_computation import prorate_to_simulated_period
from hisim.loadtypes import EnergyBalanceCarrier, EnergyRole, InandOutputType, LoadTypes, Units
from hisim.components.weather import Weather
from hisim.components.building import Building
from hisim.components.room_set_points import RoomSetPointDefaults, RoomSetPointOutputs, RoomSetPointSignals
from hisim import utils
from hisim.economics.facts import CostRelevance
from hisim.energy_port import EnergyPort


# ==============================================================================
# Configuration
# ==============================================================================


@dataclass_json
@dataclass
class SimpleAirConditionerConfig(ConfigBase):
    """Configuration of the simple air conditioner: a cooling machine described by three numbers.

    The component names no device. It delivers up to ``nominal_cooling_power_w`` of cooling and
    draws the electricity a Carnot process between the indoor and the outdoor temperature would
    need, spoiled by ``eta_carnot``; ``temperature_epsilon_k`` is the temperature difference
    below which the two are treated as equal, so that the COP cannot run away as the difference
    approaches zero. There is nothing to size against a building and no catalogue row behind
    the numbers, which is why the class ships one preset and no constructor.

    The named default is :meth:`preset_standard`::

        SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    """

    MAIN_CLASS = "hisim.components.simple_air_conditioner.SimpleAirConditioner"

    component_id: ComponentID
    #: Cooling power the machine delivers at full modulation, in W.
    nominal_cooling_power_w: float = field(default=2000.0, metadata={"unit": Units.WATT})
    #: Share of the Carnot coefficient of performance the machine actually reaches.
    eta_carnot: float = 0.3
    #: Temperature difference, in K, below which outdoor and indoor air count as equally warm.
    temperature_epsilon_k: float = 0.01

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> SimpleAirConditionerConfig:
        """A 2 kW split unit at 30 % of the Carnot coefficient of performance.

        The field defaults are the whole machine: 2000 W of cooling power, an efficiency of
        0.3 and a 0.01 K dead band. The preset is called ``standard`` because a Carnot-factor
        model of that size describes no device, no standard and no building — there is nothing
        else to name it after.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            SimpleAirConditionerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


# ==============================================================================
# Component
# ==============================================================================


class SimpleAirConditioner(cp.PhysicsComponent):
    """Simple air-conditioning component with a Carnot-efficiency cooling model.

    The component reads outside and inside temperatures plus a modulating power
    signal from its controller.  When the signal is negative (cooling commanded)
    and the outside temperature exceeds the inside temperature by more than
    ``temperature_epsilon_k``, it computes a Carnot-limited COP and delivers
    negative thermal power (heat removed from the space).  Otherwise all outputs
    are zero.

    Its energy ports (complete Sankey spec, PR 5a): it consumes electricity (``ElectricalPowerConsumption``), draws
    heat from the building (``HeatDrawnForCoolingInWatt``, carrier ``COOLING``) and rejects both to the outside air
    (``HeatToAmbientInWatt``). It never heats, so it has no space-heating port.
    """

    cost_relevance = CostRelevance.PRICED

    # Input channel names
    TemperatureOutside: str = "TemperatureOutside"
    TemperatureIndoorAir: str = "TemperatureIndoorAir"
    ModulatingPowerSignal: str = "ModulatingPowerSignal"

    # Output channel names
    ThermalPowerDelivered: str = "ThermalPowerDelivered"
    #: Minus ThermalPowerDelivered, the heat taken from the building while cooling, in W, >= 0.
    HeatDrawnForCoolingInWatt: str = "HeatDrawnForCoolingInWatt"
    #: The heat rejected to the outside air while cooling, in W, >= 0.
    HeatToAmbientInWatt: str = "HeatToAmbientInWatt"
    ThermalEnergyDelivered: str = "ThermalEnergyDelivered"
    ElectricalPowerConsumption: str = "ElectricalPowerConsumption"
    ElectricalEnergyConsumption: str = "ElectricalEnergyConsumption"
    CoefficientOfPerformance: str = "CoefficientOfPerformance"
    RunningState: str = "RunningState"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: SimpleAirConditionerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the simple air conditioner component."""
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.my_simulation_parameters: SimulationParameters = my_simulation_parameters
        self.config: SimpleAirConditionerConfig = config
        self.simple_air_conditioner_config: SimpleAirConditionerConfig = config
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        # --- Inputs ---
        self.t_out_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureOutside,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.t_indoor_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureIndoorAir,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.modulating_power_signal_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.ModulatingPowerSignal,
            LoadTypes.ANY,
            Units.PERCENT,
            True,
        )

        # --- Outputs ---
        self.thermal_power_generation_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerDelivered,
            LoadTypes.HEATING,
            Units.WATT,
            output_description="Thermal power delivered (negative = cooling).",
        )
        # The cooling direction of the signed heat above, >= 0, which the building reads through its input port
        # beside its signed heat, since a port books one direction only; the device never heats.
        self.heat_drawn_for_cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatDrawnForCoolingInWatt,
            LoadTypes.COOLING,
            Units.WATT,
            output_description=(
                f"Heat the device takes out of the building while it cools, in W, >= 0: minus {self.ThermalPowerDelivered} "
                "in a step in which that is negative, else 0. The building books it as the cooling it gives the device."
            ),
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.COOLING),
        )
        # The outside air takes the heat drawn from the building and the electricity; the energy balance links it to
        # the "ambient heat sink" boundary node (owner decision Q-M).
        self.heat_to_ambient_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatToAmbientInWatt,
            LoadTypes.HEATING,
            Units.WATT,
            output_description=(
                f"Heat the device rejects to the outside air while it cools, in W, >= 0: {self.HeatDrawnForCoolingInWatt} "
                f"plus {self.ElectricalPowerConsumption}."
            ),
            energy_port=EnergyPort(EnergyRole.PRODUCTION, EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        self.thermal_energy_generation_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalEnergyDelivered,
            LoadTypes.HEATING,
            Units.WATT_HOUR,
            output_description="Thermal energy delivered (negative = cooling).",
        )
        self.electrical_power_consumption_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ElectricalPowerConsumption,
            LoadTypes.ELECTRICITY,
            Units.WATT,
            output_description="Electrical power consumption.",
            # the electricity meter bills it, so the KPIs count it as the household's consumption as well
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY),
        )
        self.electrical_energy_consumption_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ElectricalEnergyConsumption,
            LoadTypes.ELECTRICITY,
            Units.WATT_HOUR,
            output_description="Electrical energy consumption.",
        )
        self.cop_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.CoefficientOfPerformance,
            LoadTypes.ANY,
            Units.ANY,
            output_description="Coefficient of performance (Carnot-scaled).",
        )
        self.running_state_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.RunningState,
            LoadTypes.ON_OFF,
            Units.ANY,
            output_description="Running state (1 = cooling, 0 = off).",
        )

        # --- Default connections ---
        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_controller())

    def get_default_connections_from_weather(self) -> list[cp.ComponentConnection]:
        """Connect to default weather component for outside temperature."""
        return [
            cp.ComponentConnection(
                self.TemperatureOutside,
                Weather.get_classname(),
                Weather.TemperatureOutside,
            )
        ]

    def get_default_connections_from_building(self) -> list[cp.ComponentConnection]:
        """Connect to default building component for indoor air temperature."""
        return [
            cp.ComponentConnection(
                self.TemperatureIndoorAir,
                Building.get_classname(),
                Building.TemperatureIndoorAir,
            )
        ]

    def get_default_connections_from_controller(self) -> list[cp.ComponentConnection]:
        """Connect to default controller for the modulating power signal."""
        return [
            cp.ComponentConnection(
                self.ModulatingPowerSignal,
                SimpleAirConditionerController.get_classname(),
                SimpleAirConditionerController.ModulatingPowerSignal,
            )
        ]

    # --- Lifecycle ---

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation (no preparation needed for this stateless component)."""
        pass

    def i_save_state(self) -> None:
        """Save state (component is stateless; nothing to save)."""
        pass

    def i_restore_state(self) -> None:
        """Restore state (component is stateless; nothing to restore)."""
        pass

    def i_doublecheck(
        self, timestep: int, stsv: cp.SingleTimeStepValues
    ) -> None:
        """Double-check (no checks needed for this component)."""
        pass

    def write_to_report(self) -> list[str]:
        """Write configuration to the simulation report."""
        return self.config.get_string_dict()

    # --- Simulation ---

    def i_simulate(
        self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool
    ) -> None:
        """Simulate one timestep.

        Computes the Carnot-limited COP for cooling and the corresponding
        electrical and thermal power outputs based on the modulating power
        signal from the controller.
        """
        if force_convergence:
            return

        t_out_c = stsv.get_input_value(self.t_out_channel)
        t_in_c = stsv.get_input_value(self.t_indoor_channel)
        modulation_signal = stsv.get_input_value(
            self.modulating_power_signal_channel
        )

        t_in_k = t_in_c + 273.15
        t_out_k = t_out_c + 273.15
        delta_t_in_k = t_out_k - t_in_k

        # modulation_signal < 0 means cooling (signed convention from existing AC)
        is_cooling = modulation_signal < 0

        if is_cooling and delta_t_in_k > self.config.temperature_epsilon_k:
            cop_carnot = t_in_k / delta_t_in_k
            cop_real = self.config.eta_carnot * cop_carnot
            # modulation_signal is negative; abs() gives the fraction, clamped to [0, 1]
            modulation_fraction = min(abs(modulation_signal), 1.0)
            thermal_cooling_w = (
                self.config.nominal_cooling_power_w * modulation_fraction
            )
            electric_w = thermal_cooling_w / cop_real
            thermal_power_delivered_w = -thermal_cooling_w
            running_state = 1
        else:
            cop_real = 0.0
            thermal_cooling_w = 0.0
            electric_w = 0.0
            thermal_power_delivered_w = 0.0
            running_state = 0

        seconds_per_timestep_in_s = self.my_simulation_parameters.seconds_per_timestep
        # Convert watts to watt-hours: W * seconds / 3600 = Wh (3.6e3 = 3600 s/h)
        thermal_energy_wh = thermal_power_delivered_w * seconds_per_timestep_in_s / 3.6e3
        electric_energy_wh = electric_w * seconds_per_timestep_in_s / 3.6e3

        stsv.set_output_value(
            self.thermal_power_generation_channel, thermal_power_delivered_w
        )
        stsv.set_output_value(self.heat_drawn_for_cooling_channel, max(0.0, -thermal_power_delivered_w))
        stsv.set_output_value(self.heat_to_ambient_channel, thermal_cooling_w + electric_w)
        stsv.set_output_value(
            self.thermal_energy_generation_channel, thermal_energy_wh
        )
        stsv.set_output_value(
            self.electrical_power_consumption_channel, electric_w
        )
        stsv.set_output_value(
            self.electrical_energy_consumption_channel, electric_energy_wh
        )
        stsv.set_output_value(self.cop_channel, cop_real)
        stsv.set_output_value(self.running_state_channel, running_state)

    # --- Cost / KPI ---

    @staticmethod
    def get_cost_capex(
        config: SimpleAirConditionerConfig,
        simulation_parameters: SimulationParameters,
    ) -> CapexCostDataClass:
        """Return capital expenditure (CAPEX) and CO2 footprint for the simulation duration."""
        investment_cost = 1500.0
        co2_footprint_in_kg = 100.0
        lifetime_in_years = 15

        # No maintenance rate is configured for this component -- its cost figures are the
        # three hardcoded above -- so the proration receives zero and the maintenance fields
        # keep their zero defaults.
        prorated = prorate_to_simulated_period(
            investment_in_euro=investment_cost,
            co2_footprint_in_kg=co2_footprint_in_kg,
            maintenance_in_euro_per_year=0.0,
            lifetime_in_years=lifetime_in_years,
            simulation_parameters=simulation_parameters,
        )

        return CapexCostDataClass(
            capex_investment_cost_in_euro=investment_cost,
            device_co2_footprint_in_kg=co2_footprint_in_kg,
            lifetime_in_years=lifetime_in_years,
            capex_investment_cost_for_simulated_period_in_euro=prorated.investment_for_simulated_period_in_euro,
            device_co2_footprint_for_simulated_period_in_kg=prorated.co2_footprint_for_simulated_period_in_kg,
            kpi_tag=KpiTagEnumClass.AIR_CONDITIONER,
        )

    def get_cost_opex(
        self, all_outputs: list[cp.ComponentOutput], postprocessing_results: pd.DataFrame
    ) -> OpexCostDataClass:
        """Return operational expenditure (OPEX) based on electricity consumption."""
        electricity_consumption_kwh: float = 0.0
        for index, output in enumerate(all_outputs):
            if (
                output.component_name == self.component_name
                and output.field_name == self.ElectricalEnergyConsumption
                and output.unit == Units.WATT_HOUR
            ):
                electricity_consumption_kwh = round(
                    sum(postprocessing_results.iloc[:, index]) * 1e-3, 1
                )
                break

        emissions_and_cost_factors = (
            EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(
                self.my_simulation_parameters.year,
                self.my_simulation_parameters.country,
            )
        )

        return OpexCostDataClass(
            opex_energy_cost_in_euro=electricity_consumption_kwh
            * emissions_and_cost_factors.electricity_costs_in_euro_per_kwh,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=electricity_consumption_kwh
            * emissions_and_cost_factors.electricity_footprint_in_kg_per_kwh,
            total_consumption_in_kwh=electricity_consumption_kwh,
            loadtype=LoadTypes.ELECTRICITY,
            kpi_tag=KpiTagEnumClass.AIR_CONDITIONER,
        )

    def get_component_kpi_entries(
        self,
        all_outputs: list[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> list[KpiEntry]:
        """Calculate KPIs for the simple air conditioner and return them as a list."""
        list_of_kpi_entries: list[KpiEntry] = []
        opex_dataclass = self.get_cost_opex(
            all_outputs=all_outputs,
            postprocessing_results=postprocessing_results,
        )
        capex_dataclass = self.get_cost_capex(
            self.config, self.my_simulation_parameters
        )

        # Energy-related KPIs
        electricity_consumption_kwh = KpiEntry(
            name="Electrical energy consumption",
            unit="kWh",
            value=opex_dataclass.total_consumption_in_kwh,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(electricity_consumption_kwh)

        thermal_energy_delivered_cooling_in_kwh: float = 0.0
        for index, output in enumerate(all_outputs):
            if output.component_name == self.component_name:
                if (
                    output.field_name == self.ThermalEnergyDelivered
                    and output.unit == Units.WATT_HOUR
                ):
                    thermal_energy_delivered_cooling_in_kwh = round(
                        postprocessing_results.iloc[:, index][
                            postprocessing_results.iloc[:, index] < 0
                        ].sum()
                        * 1e-3,
                        1,
                    )
                    break

        thermal_energy_delivered_cooling_entry = KpiEntry(
            name="Thermal energy delivered - cooling",
            unit="kWh",
            value=thermal_energy_delivered_cooling_in_kwh,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(thermal_energy_delivered_cooling_entry)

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
            name="OPEX - Electricity costs",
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
            name="Total Costs (CAPEX for simulated period + OPEX energy and maintenance)",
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
            value=capex_dataclass.device_co2_footprint_for_simulated_period_in_kg
            + opex_dataclass.co2_footprint_in_kg,
            tag=opex_dataclass.kpi_tag,
            description=self.component_name,
        )
        list_of_kpi_entries.append(total_co2_footprint)

        return list_of_kpi_entries


# ==============================================================================
# Controller configuration
# ==============================================================================


@dataclass_json
@dataclass
class SimpleAirConditionerControllerConfig(ConfigBase):
    """Configuration of the simple air conditioner's controller: a setpoint and a dead band.

    A two-point hysteresis thermostat. Cooling starts when the indoor air rises above
    ``setpoint_temperature_c + deadband_k`` and stops when it falls below
    ``setpoint_temperature_c - deadband_k``; inside the band the previous state is kept,
    which is what stops the machine cycling on and off every time step.

    The named default is :meth:`preset_standard`::

        SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")

    The setpoint is the temperature the residents ask for and the dead band is how much
    cycling they will tolerate, so neither is derived from the building and no field is
    sizable.
    """

    MAIN_CLASS = "hisim.components.simple_air_conditioner.SimpleAirConditionerController"

    component_id: ComponentID
    #: Indoor air temperature the controller aims at, in °C; the middle of the dead band.
    setpoint_temperature_c: float = 24.0
    #: Half-width of the hysteresis band around the setpoint, in kelvin.
    deadband_k: float = 0.5
    #: The building's heating set point this room thermostat owns, in °C.
    set_heating_temperature_in_celsius: float = RoomSetPointDefaults.SET_HEATING_TEMPERATURE_IN_CELSIUS
    #: The building's cooling set point this room thermostat owns, in °C.
    set_cooling_temperature_in_celsius: float = RoomSetPointDefaults.SET_COOLING_TEMPERATURE_IN_CELSIUS

    @staticmethod
    def sizing_facts(config: "SimpleAirConditionerControllerConfig", ctx: SizingContext) -> dict:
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

    #: Sizing facts this config contributes: the building's comfort band belongs to this L1 controller.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(
            facts=("set_heating_temperature_in_celsius",),
            compute=sizing_facts,
        ),
    )

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> SimpleAirConditionerControllerConfig:
        """The one thermostat the fleet runs: 24 °C with half a kelvin either side.

        The two field defaults are the whole thermostat, so cooling starts at 24.5 °C and
        stops at 23.5 °C. The preset is called ``standard`` because a setpoint and a dead
        band describe no device and no standard — there is nothing else to name it after.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            SimpleAirConditionerControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


# ==============================================================================
# Controller state
# ==============================================================================


class SimpleAirConditionerControllerState:
    """Internal state of the :class:`SimpleAirConditionerController`."""

    def __init__(self, state: int = 0) -> None:
        """Initialize the controller state.

        Args:
            state: 1 = cooling, 0 = off.
        """
        self.state: int = state

    def clone(self) -> SimpleAirConditionerControllerState:
        """Return a deep copy of the current state."""
        return SimpleAirConditionerControllerState(self.state)


# ==============================================================================
# Controller
# ==============================================================================


class SimpleAirConditionerController(cp.L1ControllerComponent):
    """Hysteresis controller for the :class:`SimpleAirConditioner`.

    Turns cooling on when the indoor temperature rises above
    ``setpoint_temperature_c + deadband_k`` and off when it falls below
    ``setpoint_temperature_c - deadband_k``.  Within the deadband the previous
    state is maintained (hysteresis) to prevent rapid cycling.

    The controller outputs a signed modulating power signal:
    ``-1.0`` for cooling at full capacity, ``0.0`` when off.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Input channel names
    TemperatureIndoorAir: str = "TemperatureIndoorAir"

    # Output channel names
    ModulatingPowerSignal: str = "ModulatingPowerSignal"

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: SimpleAirConditionerControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the simple air conditioner controller component."""
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.config: SimpleAirConditionerControllerConfig = config
        self.my_simulation_parameters: SimulationParameters = my_simulation_parameters
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        # State initialization
        self.state: SimpleAirConditionerControllerState = SimpleAirConditionerControllerState(0)
        self.previous_state: SimpleAirConditionerControllerState = self.state.clone()

        # --- Inputs ---
        self.indoor_air_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureIndoorAir,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )

        # --- Outputs ---
        self.operation_modulating_signal_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ModulatingPowerSignal,
            LoadTypes.ANY,
            Units.PERCENT,
            output_description="Modulating power signal for the simple air conditioner (-1.0 = cooling, 0.0 = off).",
        )
        #: The configured and effective room band this thermostat owns and publishes every pass.
        self.room_set_point_outputs = RoomSetPointOutputs(self)
        #: The energy manager's raise and the night setback, read by this thermostat alone.
        self.room_set_point_signals = RoomSetPointSignals(self)

        # --- Default connections ---
        self.add_default_connections(self.get_default_connections_from_building())

    def get_default_connections_from_building(self) -> list[cp.ComponentConnection]:
        """Connect the controller input to the building indoor air temperature."""
        return [
            cp.ComponentConnection(
                self.TemperatureIndoorAir,
                Building.get_classname(),
                Building.TemperatureIndoorAir,
            )
        ]

    # --- Lifecycle ---

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation (no preparation needed)."""
        pass

    def i_save_state(self) -> None:
        """Save the current state before a timestep iteration."""
        self.previous_state = self.state.clone()

    def i_restore_state(self) -> None:
        """Restore the state from the beginning of the timestep iteration."""
        self.state = self.previous_state.clone()

    def i_doublecheck(
        self, timestep: int, stsv: cp.SingleTimeStepValues
    ) -> None:
        """Double-check (no checks needed)."""
        pass

    def write_to_report(self) -> list[str]:
        """Write configuration to the simulation report."""
        return self.config.get_string_dict() + [
            "Simple Air Conditioner Controller",
            f"Setpoint temperature: {self.config.setpoint_temperature_c} °C",
            f"Deadband: {self.config.deadband_k} K",
        ]

    # --- Simulation ---

    def i_simulate(
        self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool
    ) -> None:
        """Publish the room band and simulate one controller timestep using hysteresis control."""
        self.room_set_point_outputs.publish(
            stsv,
            self.room_set_point_signals.effective_values(
                stsv,
                set_heating_temperature_in_celsius=self.config.set_heating_temperature_in_celsius,
                set_cooling_temperature_in_celsius=self.config.set_cooling_temperature_in_celsius,
            ),
        )
        if force_convergence:
            return

        t_in_in_celsius = stsv.get_input_value(self.indoor_air_temperature_channel)
        upper_threshold_in_celsius = self.config.setpoint_temperature_c + self.config.deadband_k
        lower_threshold_in_celsius = self.config.setpoint_temperature_c - self.config.deadband_k

        if t_in_in_celsius > upper_threshold_in_celsius:
            self.state.state = 1  # turn on cooling
        elif t_in_in_celsius < lower_threshold_in_celsius:
            self.state.state = 0  # turn off cooling
        # else: within deadband -> maintain previous state (hysteresis)

        # Encode state as signed modulating signal: 0.0 = off, -1.0 = cooling
        if self.state.state == 1:
            modulation = -1.0
        else:
            modulation = 0.0
        stsv.set_output_value(self.operation_modulating_signal_channel, modulation)

    # --- Cost / KPI (controller has no direct costs) ---

    @staticmethod
    def get_cost_capex(
        config: SimpleAirConditionerControllerConfig,
        simulation_parameters: SimulationParameters,
    ) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Return default CAPEX (controller has no direct investment cost)."""
        return CapexCostDataClass.get_default_capex_cost_data_class()

    def get_cost_opex(
        self, all_outputs: list[cp.ComponentOutput], postprocessing_results: pd.DataFrame
    ) -> OpexCostDataClass:  # pylint: disable=unused-argument
        """Return default OPEX (controller has no direct operational cost)."""
        return OpexCostDataClass.get_default_opex_cost_data_class()

    def get_component_kpi_entries(
        self,
        all_outputs: list[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> list[KpiEntry]:  # pylint: disable=unused-argument
        """Return an empty KPI list (controller has no direct KPIs)."""
        return []
