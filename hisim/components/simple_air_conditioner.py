"""Simple air-conditioning component with a Carnot-efficiency cooling model and hysteresis controller.

This module provides a physically-grounded, minimal air-conditioning component for HiSim.
The :class:`SimpleAirConditioner` computes an energy efficiency ratio (EER) from a Carnot cycle
between the evaporator and condenser refrigerant temperatures, and delivers a negative thermal
power (heat removed from the space) whenever :class:`SimpleAirConditionerController` commands
cooling. The controller cools only outside the heating season and holds the room thermostat's cooling
set point within a hysteresis band, which avoids rapid on/off cycling.

The EER is the cooling power divided by the electrical power; the electrical power and the heat
drawn from the building together leave the device as heat to the ambient air. The unit cools even
when the outdoor air is cooler than the indoor air. The preset's two heat-exchanger approaches add
12 K + 10 K = 22 K to the outdoor-minus-indoor temperature difference, so on their own they keep the
refrigerant lift positive only down to outdoor air 22 K below the indoor air; below that, only the
documented 10 K minimum lift keeps the EER positive and finite. That clamp takes effect whenever the
outdoor air is more than 12 K below the indoor air, and the component logs one warning the first time
it does.

Sign convention (matching the existing ``AirConditioner``):
    * ``ThermalPowerDelivered`` is **negative** when cooling.
    * ``ModulatingPowerSignal`` is **-1.0** for cooling at full capacity and **0.0** when off.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import ClassVar

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import component as cp
from hisim import log
from hisim.component import (
    CapexCostDataClass,
    OpexCostDataClass,
)
from hisim.config import ConfigBase, ComponentID, DisplayConfig, preset
from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig
from hisim.postprocessing.kpi_computation.kpi_structure import (
    KpiEntry,
    KpiTagEnumClass,
)
from hisim.simulationparameters import SimulationParameters
from hisim.postprocessing.cost_and_emission_computation.capex_computation import prorate_to_simulated_period
from hisim.loadtypes import AirConditionerType, EnergyBalanceCarrier, EnergyRole, InandOutputType, LoadTypes, Units
from hisim import utils
from hisim.economics.facts import CostRelevance
from hisim.energy_port import EnergyPort


# ==============================================================================
# Configuration
# ==============================================================================


class RefrigerantCycle:
    """Physical constants and the parameter domain shared by the cooling law and the configuration that calibrates it."""

    #: Thermodynamic temperature of 0 °C, in K, by the definition of the kelvin and the degree Celsius.
    ZERO_CELSIUS_IN_KELVIN: ClassVar[float] = 273.15

    @staticmethod
    def check_parameters(
        *,
        eta_carnot: float,
        evaporator_approach_in_kelvin: float,
        condenser_approach_in_kelvin: float,
        minimal_refrigerant_lift_in_kelvin: float,
    ) -> None:
        """Raise if a parameter of the Carnot cooling law is outside its domain.

        The domain is: ``eta_carnot`` in (0, 1], both approaches finite and not negative, the minimum lift finite and
        positive. For example, ``minimal_refrigerant_lift_in_kelvin=float("nan")`` raises, because ``max(lift, nan)``
        returns the lift and so would drop the clamp and let the EER turn negative. The configuration and the law
        both call this, so the two cannot check different domains.

        Args:
            eta_carnot: Dimensionless share of the Carnot EER the machine reaches.
            evaporator_approach_in_kelvin: Indoor air minus evaporating refrigerant temperature, in K.
            condenser_approach_in_kelvin: Condensing refrigerant minus outdoor air temperature, in K.
            minimal_refrigerant_lift_in_kelvin: Smallest refrigerant lift the law is evaluated at, in K.

        Raises:
            ValueError: If a parameter is NaN, infinite or outside its domain; the message names it and its value.
        """
        if not math.isfinite(eta_carnot) or not 0.0 < eta_carnot <= 1.0:
            raise ValueError(f"eta_carnot is a share of the Carnot EER in (0, 1], not {eta_carnot}.")
        if not math.isfinite(evaporator_approach_in_kelvin) or evaporator_approach_in_kelvin < 0.0:
            raise ValueError(f"The evaporator approach must be finite and not negative, not {evaporator_approach_in_kelvin} K.")
        if not math.isfinite(condenser_approach_in_kelvin) or condenser_approach_in_kelvin < 0.0:
            raise ValueError(f"The condenser approach must be finite and not negative, not {condenser_approach_in_kelvin} K.")
        if not math.isfinite(minimal_refrigerant_lift_in_kelvin) or minimal_refrigerant_lift_in_kelvin <= 0.0:
            raise ValueError(
                f"The minimum refrigerant lift must be finite and positive, not {minimal_refrigerant_lift_in_kelvin} K."
            )


@dataclass_json
@dataclass
class SimpleAirConditionerConfig(ConfigBase):
    """Configuration of the simple air conditioner: a 2 kW split unit with a Carnot-efficiency cooling law.

    The machine works between its refrigerant temperatures, not between the two air temperatures. At every step::

        T_evaporator[K] = indoor_air_temperature_in_celsius - evaporator_approach_in_kelvin + 273.15
        T_condenser[K] = outdoor_air_temperature_in_celsius + condenser_approach_in_kelvin + 273.15
        EER = eta_carnot * T_evaporator[K] / max(T_condenser[K] - T_evaporator[K], minimal_refrigerant_lift_in_kelvin)
        electrical_power_in_watt = cooling_power_in_watt / EER

    ``eta_carnot`` (:attr:`eta_carnot`) follows from the rated EER: the law gives that EER at the EN 14511 cooling
    rating condition (35 °C outdoor dry bulb, 27 °C indoor dry bulb). The default is a named split unit. The source is the Daikin FTXP20N + RXP20N
    pair: 2.00 kW nominal cooling capacity, 0.530 kW nominal cooling power input and a nominal EER of 3.75, in
    "FTXP-N + RXP-N Product flyer" ECPEN23-046 (01/2023),
    https://www.daikin.eu/content/dam/document-library/catalogues/ac/split/FTXP-N,%20RXP-N_Product%20flyer_ECPEN23-046_English.pdf,
    read 2026-12-10. With approaches of 12 K and 10 K the rated lift is 35 + 10 - 27 + 12 = 30 K and the evaporator
    is at 27 - 12 + 273.15 = 288.15 K, so ``eta_carnot = 3.75 * 30 / 288.15 = 0.390421``. With other approaches
    ``eta_carnot`` changes and the rated EER stays.

    The 10 K minimum lift is the model limit the owner chose on 2026-12-10: below it the Carnot law has no evidence
    and the EER would grow without bound. It is a clamp on the model, not a device limit; it is written down here,
    and the component logs one warning per run when it first takes effect.

    The named default is :meth:`preset_standard`::

        SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    """

    MAIN_CLASS = "hisim.components.simple_air_conditioner.SimpleAirConditioner"

    #: Rated EER of the Daikin FTXP20N + RXP20N at 35/27 °C, dimensionless (product flyer named in the class docstring).
    RATED_ENERGY_EFFICIENCY_RATIO: ClassVar[float] = 3.75
    #: Outdoor dry-bulb temperature of the EN 14511 cooling rating point, in °C (same product flyer).
    RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 35.0
    #: Indoor dry-bulb temperature of the EN 14511 cooling rating point, in °C (same product flyer).
    RATING_INDOOR_AIR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 27.0
    #: Upper end of the typical direct-expansion air-coil evaporator approach, in K; see the field's source.
    DEFAULT_EVAPORATOR_APPROACH_IN_KELVIN: ClassVar[float] = 12.0
    #: A value inside the typical 8-15 K air-cooled condenser approach, 1.5 K below its middle, in K; see the field's source.
    DEFAULT_CONDENSER_APPROACH_IN_KELVIN: ClassVar[float] = 10.0
    #: Smallest refrigerant lift the law is evaluated at, in K (owner decision, 2026-12-10).
    DEFAULT_MINIMAL_REFRIGERANT_LIFT_IN_KELVIN: ClassVar[float] = 10.0

    component_id: ComponentID
    #: Nominal cooling power of the Daikin FTXP20N + RXP20N at 35/27 °C, in W (product flyer named above).
    nominal_cooling_power_w: float = field(default=2000.0, metadata={"unit": Units.WATT})
    #: Cooling power divided by electrical power at the EN 14511 rating condition of 35 °C outdoors and 27 °C indoors,
    #: dimensionless. At most about 9.6 with the default approaches, where the machine would reach the Carnot limit.
    rated_energy_efficiency_ratio: float = field(default=RATED_ENERGY_EFFICIENCY_RATIO, metadata={"unit": Units.ANY})
    #: Difference between indoor air and evaporating refrigerant, in K: 12 K, the upper end of the typical 8-12 K
    #: direct-expansion air-coil range in the Elysia Tools "Condensing / Evaporating Temperature Calculator",
    #: https://elysiatools.com/en/tools/condensing-temperature-calculator (last updated 2026-07-25, read 2026-12-10).
    evaporator_approach_in_kelvin: float = field(default=DEFAULT_EVAPORATOR_APPROACH_IN_KELVIN, metadata={"unit": Units.KELVIN})
    #: Difference between condensing refrigerant and outdoor air, in K: 10 K, inside the typical 8-15 K air-cooled
    #: condenser range of the same Elysia Tools calculator (last updated 2026-07-25, read 2026-12-10).
    condenser_approach_in_kelvin: float = field(default=DEFAULT_CONDENSER_APPROACH_IN_KELVIN, metadata={"unit": Units.KELVIN})
    #: Smallest refrigerant lift the Carnot law is evaluated at, in K (owner decision, 2026-12-10).
    minimal_refrigerant_lift_in_kelvin: float = field(
        default=DEFAULT_MINIMAL_REFRIGERANT_LIFT_IN_KELVIN, metadata={"unit": Units.KELVIN}
    )
    #: The kind of unit. Only the lifecycle cost engine reads it; the cooling law is the same for every kind.
    air_conditioner_type: AirConditionerType = AirConditionerType.SPLIT

    @property
    def eta_carnot(self) -> float:
        """Return the share of the Carnot EER the machine reaches, from its rated EER.

        Example: 3.75 * 30 K / 288.15 K = 0.390421 for the default unit.
        """
        rated_lift_in_kelvin = max(
            self.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS
            + self.condenser_approach_in_kelvin
            - self.RATING_INDOOR_AIR_TEMPERATURE_IN_CELSIUS
            + self.evaporator_approach_in_kelvin,
            self.minimal_refrigerant_lift_in_kelvin,
        )
        rated_evaporator_temperature_in_kelvin = (
            self.RATING_INDOOR_AIR_TEMPERATURE_IN_CELSIUS - self.evaporator_approach_in_kelvin + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
        )
        return self.rated_energy_efficiency_ratio * rated_lift_in_kelvin / rated_evaporator_temperature_in_kelvin

    def __post_init__(self) -> None:
        """Refuse a configuration that would make the cooling power or the EER undefined.

        Raises:
            ValueError: If the nominal power, the rated EER, an approach or the minimum lift is NaN, infinite or outside
                its domain, or if the rated EER is above the Carnot limit.
        """
        if not math.isfinite(self.nominal_cooling_power_w) or self.nominal_cooling_power_w <= 0.0:
            raise ValueError(f"The nominal cooling power must be finite and positive, not {self.nominal_cooling_power_w} W.")
        if not math.isfinite(self.rated_energy_efficiency_ratio) or self.rated_energy_efficiency_ratio <= 0.0:
            raise ValueError(f"The rated EER must be finite and positive, not {self.rated_energy_efficiency_ratio}.")
        if 1.0 < self.eta_carnot < math.inf:
            raise ValueError(
                f"rated_energy_efficiency_ratio is {self.rated_energy_efficiency_ratio:g}, above the Carnot limit of "
                f"{self.rated_energy_efficiency_ratio / self.eta_carnot:.2f} at 35 °C outdoors and 27 °C indoors."
            )
        RefrigerantCycle.check_parameters(
            eta_carnot=self.eta_carnot,
            evaporator_approach_in_kelvin=self.evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=self.condenser_approach_in_kelvin,
            minimal_refrigerant_lift_in_kelvin=self.minimal_refrigerant_lift_in_kelvin,
        )

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> SimpleAirConditionerConfig:
        """Return the 2 kW Daikin FTXP20N + RXP20N split unit with its sourced rated EER.

        The 2 kW nominal cooling power, the 12 K evaporator and 10 K condenser approaches, the 10 K minimum
        refrigerant lift and the rated EER of 3.75 at 35/27 °C are the machine the
        preset names. ``standard`` is the one fleet default; a different unit is configured through its fields.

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

    The component reads outdoor and indoor air temperatures plus a modulating power signal from its controller.
    Whenever the signal is negative it cools: :meth:`energy_efficiency_ratio` computes the EER of a Carnot cycle
    between the evaporator and condenser refrigerant temperatures, and the cooling power divided by that EER is
    the electrical power. Outdoors cooler than indoors is no reason to stop. The heat-exchanger approaches keep the
    refrigerant lift positive only down to outdoor air 22 K below the indoor air (with the preset's 12 K and 10 K);
    below that, only the documented minimum lift keeps the EER positive and finite. The minimum lift takes effect as
    soon as the unclamped lift falls below it, and the first step at which it does logs one ``log.warning`` per run
    (modelling guide §4). All outputs are zero when the signal is zero.

    Its energy ports (complete Sankey spec, PR 5a): it consumes electricity (``ElectricalPowerConsumption``), draws
    heat from the building (``HeatDrawnForCoolingInWatt``, carrier ``COOLING``) and rejects both to the outside air
    (``HeatToAmbientInWatt``). It never heats, so it has no space-heating port.
    """

    cost_relevance = CostRelevance.PRICED

    #: Seconds in one hour, used to turn a step's mean power in W into its energy in Wh (1 h = 3600 s by definition).
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    #: The largest fraction of nominal cooling power the signed controller signal can ask for, dimensionless.
    FULL_MODULATION_RATIO: ClassVar[float] = 1.0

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
            energy_port=EnergyPort(
                EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, cooling_only=True
            ),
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
            output_description="Energy efficiency ratio (EER), cooling power divided by electrical power, dimensionless (0 when off).",
        )
        self.running_state_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.RunningState,
            LoadTypes.ON_OFF,
            Units.ANY,
            output_description="Running state (1 = cooling, 0 = off).",
        )

        #: Whether the run has logged that the minimum refrigerant lift took effect; the warning comes once per run.
        self.minimal_refrigerant_lift_warning_logged: bool = False

        # --- Default connections ---
        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_controller())

    def get_default_connections_from_weather(self) -> list[cp.ComponentConnection]:
        """Connect to default weather component for outside temperature."""
        return [
            cp.ComponentConnection(
                self.TemperatureOutside,
                "Weather",
                "TemperatureOutside",
            )
        ]

    def get_default_connections_from_building(self) -> list[cp.ComponentConnection]:
        """Return the connection of the indoor air temperature at the start of the step, which is the same in every pass."""
        return [
            cp.ComponentConnection(
                self.TemperatureIndoorAir,
                "Building",
                "TemperatureIndoorAirAtStartOfStepInCelsius",
            )
        ]

    def get_default_connections_from_controller(self) -> list[cp.ComponentConnection]:
        """Connect to default controller for the modulating power signal."""
        return [
            cp.ComponentConnection(
                self.ModulatingPowerSignal,
                "SimpleAirConditionerController",
                "ModulatingPowerSignal",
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

    @staticmethod
    def energy_efficiency_ratio(
        *,
        indoor_air_temperature_in_celsius: float,
        outdoor_air_temperature_in_celsius: float,
        evaporator_approach_in_kelvin: float,
        condenser_approach_in_kelvin: float,
        eta_carnot: float,
        minimal_refrigerant_lift_in_kelvin: float,
    ) -> float:
        """Return the dimensionless cooling EER of a Carnot cycle between the refrigerant temperatures.

        An EER is cooling power divided by electrical power. The evaporator is colder than the indoor air by its
        approach and the condenser warmer than the outdoor air by its approach; the lift between them is held at
        ``minimal_refrigerant_lift_in_kelvin`` when the air temperatures would make it smaller. For example, the
        preset at 35 °C outdoors and 27 °C indoors gives 3.75.

        Args:
            indoor_air_temperature_in_celsius: Indoor air dry-bulb temperature, in °C.
            outdoor_air_temperature_in_celsius: Outdoor air dry-bulb temperature, in °C.
            evaporator_approach_in_kelvin: Indoor air minus evaporating refrigerant temperature, in K.
            condenser_approach_in_kelvin: Condensing refrigerant minus outdoor air temperature, in K.
            eta_carnot: Dimensionless share of the Carnot EER the machine reaches, in (0, 1].
            minimal_refrigerant_lift_in_kelvin: Smallest refrigerant lift the law is evaluated at, in K.

        Returns:
            The dimensionless energy efficiency ratio.

        Raises:
            ValueError: If a parameter is NaN, infinite or outside its domain (:meth:`RefrigerantCycle.check_parameters`),
                or if the evaporator is not above absolute zero.
        """
        RefrigerantCycle.check_parameters(
            eta_carnot=eta_carnot,
            evaporator_approach_in_kelvin=evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=condenser_approach_in_kelvin,
            minimal_refrigerant_lift_in_kelvin=minimal_refrigerant_lift_in_kelvin,
        )
        evaporator_temperature_in_kelvin = (
            indoor_air_temperature_in_celsius - evaporator_approach_in_kelvin + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
        )
        if evaporator_temperature_in_kelvin <= 0.0:
            raise ValueError(f"The evaporator temperature must be above 0 K, not {evaporator_temperature_in_kelvin} K.")
        lift_in_kelvin = max(
            SimpleAirConditioner.refrigerant_lift_in_kelvin(
                indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
                outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
                evaporator_approach_in_kelvin=evaporator_approach_in_kelvin,
                condenser_approach_in_kelvin=condenser_approach_in_kelvin,
            ),
            minimal_refrigerant_lift_in_kelvin,
        )
        return eta_carnot * evaporator_temperature_in_kelvin / lift_in_kelvin

    @staticmethod
    def refrigerant_lift_in_kelvin(
        *,
        indoor_air_temperature_in_celsius: float,
        outdoor_air_temperature_in_celsius: float,
        evaporator_approach_in_kelvin: float,
        condenser_approach_in_kelvin: float,
    ) -> float:
        """Return the condensing minus the evaporating refrigerant temperature, in K, before the minimum-lift clamp.

        The condenser is warmer than the outdoor air by its approach and the evaporator colder than the indoor air by
        its approach. For example, the preset's approaches of 10 K and 12 K give 35 + 10 - (27 - 12) = 30 K at 35 °C
        outdoors and 27 °C indoors, 0 K at 2 °C outdoors and 24 °C indoors, and a negative lift below that.
        :meth:`energy_efficiency_ratio` evaluates the Carnot law at this lift or at the minimum lift, whichever is
        larger; :meth:`i_simulate` compares the two to log when the clamp first takes effect.

        Args:
            indoor_air_temperature_in_celsius: Indoor air dry-bulb temperature, in °C.
            outdoor_air_temperature_in_celsius: Outdoor air dry-bulb temperature, in °C.
            evaporator_approach_in_kelvin: Indoor air minus evaporating refrigerant temperature, in K.
            condenser_approach_in_kelvin: Condensing refrigerant minus outdoor air temperature, in K.

        Returns:
            The unclamped refrigerant lift, in K; it may be zero or negative.
        """
        condenser_temperature_in_celsius = outdoor_air_temperature_in_celsius + condenser_approach_in_kelvin
        evaporator_temperature_in_celsius = indoor_air_temperature_in_celsius - evaporator_approach_in_kelvin
        return condenser_temperature_in_celsius - evaporator_temperature_in_celsius

    def warn_once_when_the_minimal_lift_takes_effect(
        self, *, indoor_air_temperature_in_celsius: float, outdoor_air_temperature_in_celsius: float
    ) -> None:
        """Log one warning per run the first time the minimum refrigerant lift replaces the lift of the two air temperatures.

        The minimum lift is a model limit, not a device limit, so modelling guide §4 asks for one ``log.warning`` when it
        takes effect. For example, the preset cooling at 10 °C outdoors and 24 °C indoors has an unclamped lift of
        10 + 10 - (24 - 12) = 8 K, below the 10 K minimum, so it warns and sets
        :attr:`minimal_refrigerant_lift_warning_logged`; every later call returns without a second warning.

        Args:
            indoor_air_temperature_in_celsius: Indoor air dry-bulb temperature of the cooling step, in °C.
            outdoor_air_temperature_in_celsius: Outdoor air dry-bulb temperature of the cooling step, in °C.
        """
        if self.minimal_refrigerant_lift_warning_logged:
            return
        refrigerant_lift_in_kelvin = self.refrigerant_lift_in_kelvin(
            indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
            outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
            evaporator_approach_in_kelvin=self.config.evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=self.config.condenser_approach_in_kelvin,
        )
        minimal_refrigerant_lift_in_kelvin = self.config.minimal_refrigerant_lift_in_kelvin
        if refrigerant_lift_in_kelvin >= minimal_refrigerant_lift_in_kelvin:
            return
        log.warning(
            f"{self.component_name}: cooling at {outdoor_air_temperature_in_celsius} °C outdoors and "
            f"{indoor_air_temperature_in_celsius} °C indoors gives a refrigerant lift of {refrigerant_lift_in_kelvin:.2f} K, "
            f"below the model's minimum of {minimal_refrigerant_lift_in_kelvin} K, so the EER is evaluated at the minimum "
            "lift. The minimum lift is a model limit, not a device limit; this warning is logged once per run."
        )
        self.minimal_refrigerant_lift_warning_logged = True

    def i_simulate(
        self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool
    ) -> None:
        """Read the two air temperatures and the controller signal, then publish one step of cooling and its energies."""
        if force_convergence:
            return

        outdoor_air_temperature_in_celsius = stsv.get_input_value(self.t_out_channel)
        indoor_air_temperature_in_celsius = stsv.get_input_value(self.t_indoor_channel)
        modulating_power_signal = stsv.get_input_value(self.modulating_power_signal_channel)

        # A negative signal means cooling, whatever the two air temperatures are (signed convention of the existing AC).
        is_cooling = modulating_power_signal < 0
        if is_cooling:
            energy_efficiency_ratio = self.energy_efficiency_ratio(
                indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
                outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
                evaporator_approach_in_kelvin=self.config.evaporator_approach_in_kelvin,
                condenser_approach_in_kelvin=self.config.condenser_approach_in_kelvin,
                eta_carnot=self.config.eta_carnot,
                minimal_refrigerant_lift_in_kelvin=self.config.minimal_refrigerant_lift_in_kelvin,
            )
            self.warn_once_when_the_minimal_lift_takes_effect(
                indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
                outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
            )
            cooling_modulation_ratio = min(abs(modulating_power_signal), self.FULL_MODULATION_RATIO)
            cooling_power_in_watt = self.config.nominal_cooling_power_w * cooling_modulation_ratio
            electrical_power_in_watt = cooling_power_in_watt / energy_efficiency_ratio
            thermal_power_delivered_in_watt = -cooling_power_in_watt
            running_state = 1
        else:
            energy_efficiency_ratio = 0.0
            cooling_power_in_watt = 0.0
            electrical_power_in_watt = 0.0
            thermal_power_delivered_in_watt = 0.0
            running_state = 0

        seconds_per_timestep_in_seconds = self.my_simulation_parameters.seconds_per_timestep
        thermal_energy_in_watt_hour = (
            thermal_power_delivered_in_watt * seconds_per_timestep_in_seconds / self.SECONDS_PER_HOUR
        )
        electrical_energy_in_watt_hour = (
            electrical_power_in_watt * seconds_per_timestep_in_seconds / self.SECONDS_PER_HOUR
        )

        stsv.set_output_value(self.thermal_power_generation_channel, thermal_power_delivered_in_watt)
        stsv.set_output_value(self.heat_drawn_for_cooling_channel, cooling_power_in_watt)
        # The outside air receives the heat drawn from the building plus the electricity that drove the compressor.
        stsv.set_output_value(self.heat_to_ambient_channel, cooling_power_in_watt + electrical_power_in_watt)
        stsv.set_output_value(self.thermal_energy_generation_channel, thermal_energy_in_watt_hour)
        stsv.set_output_value(self.electrical_power_consumption_channel, electrical_power_in_watt)
        stsv.set_output_value(self.electrical_energy_consumption_channel, electrical_energy_in_watt_hour)
        stsv.set_output_value(self.cop_channel, energy_efficiency_ratio)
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
    """Configuration of the simple air conditioner's controller: the dead band around the room's cooling set point.

    Cooling starts when the indoor air rises above the set point plus ``deadband_k`` and stops when it falls below the
    set point minus ``deadband_k``. The set point is the room thermostat's, so it is no field here.

    The named default is :meth:`preset_standard`::

        SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    """

    MAIN_CLASS = "hisim.components.simple_air_conditioner.SimpleAirConditionerController"

    component_id: ComponentID
    #: Half-width of the hysteresis band around the cooling set point, in kelvin; finite and positive.
    deadband_k: float = field(default=0.5, metadata={"unit": Units.KELVIN})

    def __post_init__(self) -> None:
        """Refuse a dead band that would switch the machine wrongly.

        Raises:
            ValueError: If the dead band is NaN, infinite or not positive. A negative band swaps the two switching
                temperatures, NaN keeps the machine in its first state, and zero switches it on and off every step.
        """
        if not math.isfinite(self.deadband_k) or self.deadband_k <= 0.0:
            raise ValueError(f"The simple air conditioner controller needs a finite positive deadband_k, not {self.deadband_k!r} K.")

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> SimpleAirConditionerControllerConfig:
        """Return a dead band of half a kelvin either side of the set point.

        Example: with the room thermostat's cooling set point of 25 °C cooling starts at 25.5 °C and stops at 24.5 °C.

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
    """Whether the :class:`SimpleAirConditionerController` cools.

    It is committed at the end of every time step, and every pass of the next step starts from the committed copy.

    Attributes:
        is_cooling: Whether the machine runs.
    """

    def __init__(self, is_cooling: bool = False) -> None:
        """Create the state."""
        self.is_cooling: bool = is_cooling

    def clone(self) -> SimpleAirConditionerControllerState:
        """Return a copy of the state."""
        return SimpleAirConditionerControllerState(self.is_cooling)


# ==============================================================================
# Controller
# ==============================================================================


class SimpleAirConditionerController(cp.L1ControllerComponent):
    """Two-point controller of the :class:`SimpleAirConditioner`.

    It cools only outside the heating season, which the heating curve publishes. So in winter the machine does not cool
    away the heat of a boiler, whatever the two set points of the room are.

    Outside the season cooling starts when the indoor air is above the room thermostat's cooling set point plus
    ``deadband_k`` and stops when it is below the set point minus ``deadband_k``. In between the machine stays as it is.
    With the first day of the heating season it stops.

    All three inputs are the same in every pass of a step: the indoor air temperature is the one at the start of the
    step. So the signal does not depend on the order in which the components are evaluated.

    The signal is ``-1.0`` for cooling at full capacity and ``0.0`` when off.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Input channel names
    TemperatureIndoorAir: str = "TemperatureIndoorAir"
    EffectiveSetCoolingTemperatureInCelsius: str = "EffectiveSetCoolingTemperatureInCelsius"
    HeatingSeason: str = "HeatingSeason"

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
        self.state: SimpleAirConditionerControllerState = SimpleAirConditionerControllerState()
        self.previous_state: SimpleAirConditionerControllerState = self.state.clone()

        # --- Inputs ---
        self.indoor_air_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureIndoorAir,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.cooling_set_temperature_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.EffectiveSetCoolingTemperatureInCelsius,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            True,
        )
        self.heating_season_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HeatingSeason,
            LoadTypes.ANY,
            Units.BINARY,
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

        # --- Default connections ---
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_room_thermostat())
        self.add_default_connections(self.get_default_connections_from_heating_curve())

    def get_default_connections_from_building(self) -> list[cp.ComponentConnection]:
        """Return the connection of the indoor air temperature at the start of the step."""
        return [
            cp.ComponentConnection(
                self.TemperatureIndoorAir,
                "Building",
                "TemperatureIndoorAirAtStartOfStepInCelsius",
            )
        ]

    def get_default_connections_from_room_thermostat(self) -> list[cp.ComponentConnection]:
        """Return the connection of the room's cooling set point."""
        return [
            cp.ComponentConnection(
                self.EffectiveSetCoolingTemperatureInCelsius,
                "RoomThermostat",
                "EffectiveSetCoolingTemperatureInCelsius",
            )
        ]

    def get_default_connections_from_heating_curve(self) -> list[cp.ComponentConnection]:
        """Return the connection of the heating season."""
        return [
            cp.ComponentConnection(
                self.HeatingSeason,
                "HeatingCurveController",
                "HeatingSeason",
            )
        ]

    # --- Lifecycle ---

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation (no preparation needed)."""
        pass

    def i_save_state(self) -> None:
        """Commit the state the last pass of the previous step left, for every pass of this step."""
        self.previous_state = self.state.clone()

    def i_restore_state(self) -> None:
        """Start the pass from the committed state, discarding whatever an earlier pass of this step wrote."""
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
            f"Deadband: {self.config.deadband_k} K",
        ]

    # --- Simulation ---

    def i_simulate(
        self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool
    ) -> None:
        """Decide whether the machine cools in this step, and send the signal.

        Args:
            timestep: Index of the time step being simulated.
            stsv: The step's values.
            force_convergence: Unused; the signal is the same in every pass.
        """
        del timestep, force_convergence
        is_cooling = self.is_cooling_needed(
            was_cooling=self.previous_state.is_cooling,
            indoor_air_temperature_in_celsius=stsv.get_input_value(self.indoor_air_temperature_channel),
            cooling_set_temperature_in_celsius=stsv.get_input_value(self.cooling_set_temperature_channel),
            deadband_in_kelvin=self.config.deadband_k,
            is_heating_season=stsv.get_input_value(self.heating_season_channel) > 0.5,
        )
        self.state = SimpleAirConditionerControllerState(is_cooling)
        stsv.set_output_value(self.operation_modulating_signal_channel, -1.0 if is_cooling else 0.0)

    @staticmethod
    def is_cooling_needed(
        *,
        was_cooling: bool,
        indoor_air_temperature_in_celsius: float,
        cooling_set_temperature_in_celsius: float,
        deadband_in_kelvin: float,
        is_heating_season: bool,
    ) -> bool:
        """Return whether the machine cools in this step.

        Example: with a set point of 25 °C and a dead band of 0.5 K, 25.6 °C starts it and 25.0 °C leaves it as it was;
        in the heating season it is off at any temperature.

        Args:
            was_cooling: Whether it cooled in the step before.
            indoor_air_temperature_in_celsius: The air at the start of the step.
            cooling_set_temperature_in_celsius: The room thermostat's cooling set point.
            deadband_in_kelvin: How far the air may leave the set point before the machine switches.
            is_heating_season: Whether the day belongs to the heating season.
        """
        if is_heating_season:
            return False
        excess_in_kelvin = indoor_air_temperature_in_celsius - cooling_set_temperature_in_celsius
        return excess_in_kelvin > deadband_in_kelvin or (was_cooling and excess_in_kelvin >= -deadband_in_kelvin)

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
