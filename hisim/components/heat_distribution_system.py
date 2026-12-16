"""Heat Distribution Module."""

import importlib
import math
from enum import Enum, unique
from typing import Any, ClassVar, List, NamedTuple, Optional, Tuple, assert_never
from dataclasses import dataclass, field
from dataclasses_json import dataclass_json

import pandas as pd
import numpy as np

import hisim.component as cp
from hisim.explicit_state_controller import ExplicitStateController
from hisim.part_load import PartLoadCommand, StartOfStepPartLoadControl
from hisim.components.building import Building

# HeatDistributionSystemType and EmitterDesign live in heating_curve, which this module imports; their old import
# path through this module stays valid for the setups and tests that use it, but new code imports them from there.
from hisim.components.heating_curve import EmitterDesign, HeatDistributionSystemType, HeatingCurveController
from hisim.simulationparameters import SimulationParameters
from hisim.components.configuration import PhysicsConfig
from hisim import loadtypes as lt
from hisim.energy_port import EnergyPort, FluidLoop, LoopFluid
from hisim import utils
from hisim.component import OpexCostDataClass, CapexCostDataClass
from hisim.config import (
    ComponentID,
    ConfigBase,
    DisplayConfig,
    FactContribution,
    Sizable,
    Size,
    SizingContext,
    SizingLaw,
    concrete,
    law,
    preset,
    sized_field,
)
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions
from hisim.economics.facts import CostRelevance
from hisim.hydronics import Water
from hisim.subcomponents.base import Subcomponent
from hisim.subcomponents.pumps import ConstantFlowPump


@unique
class PositionHotWaterStorageInSystemSetup(str, Enum):
    """Set Postion of Hot Water Storage in system setup.

    Every member carries its own name as its value so that a serialized
    configuration spells the storage position out instead of encoding it as an
    integer. Only member identity is meaningful; no ordinal is used anywhere.

    PARALLEL:
    Hot Water Storage is parallel to heatpump and hds, mass flow of heatpump and heat distribution system are independent of each other.
    Heatpump mass flow is calculated in hp model, hds mass flow is calculated in hds model.

    SERIES:
    Hot Water Storage in series to hp/hds, mass flow of hds is an input and connected to hp, hot water storage is between output of hds and input of hp

    NO_STORAGE:
    No Hot Water Storage in system setup for space heating
    """

    PARALLEL = "PARALLEL"
    SERIES = "SERIES"
    NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR = "NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR"
    NO_STORAGE_MASS_FLOW_FIX = "NO_STORAGE_MASS_FLOW_FIX"


class EmitterLawDidNotConvergeError(ArithmeticError):
    """The Newton iteration of the emitter law found no root within its iteration limit."""


@dataclass(frozen=True)
class EmitterLaw(Subcomponent):
    """The heat an emitter gives the room by EN 442-2: its rating at its design point and its characteristic equation.

    Terms: the excess is the water's temperature above the room's, in K. The log-mean excess of an emitter is
    ``(θ_sup - θ_ret) / ln(θ_sup / θ_ret)`` of its supply and return excess. The characteristic equation of EN 442-2
    gives the heat as ``Q = Q_n * (ΔT_lm / ΔT_lm,n) ** n = K * ΔT_lm ** n``, ``Q_n`` being the rating at the design
    point, ``ΔT_lm,n`` the design point's log-mean excess, ``n`` the emitter exponent and ``K = Q_n / ΔT_lm,n ** n``.
    The design point is the emitters' supply and return temperature (:class:`EmitterDesign`) in a room at
    :attr:`EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS`. The circuit's design mass flow is not the law's: the
    heat-distribution controller sizes it for the emitters' heat in the house's own room
    (:class:`HeatDistributionControllerInformation`).

    For example, 70/55 °C radiators rated 16,270 W have a design log-mean excess of 42.06 K and ``K`` = 126.0 W/K^1.3;
    at 0.259 kg/s, the flow that carries their rating at the 15 K spread, a 43.3 °C supply in a 20 °C room gives
    6,296 W.

    Why: without a size, a circuit 5 K above the room delivered the building's whole demand; a real radiator gives a
    few per cent of its rating there, so a too-small emitter or a too-cool supply leaves the room colder.

    Args:
        emitter_design_load_in_watt: The rating ``Q_n`` at the design point, in W.
        emitter_design: The emitters' design point, by their type and design-supply class.

    Raises:
        ValueError: When built, if the rating is not above 0 W, or the design point's return is not above the design
            room or not below its supply.
    """

    #: The most Newton steps the law takes before it fails. The solve needs 2.8 to 3.5 on average over the emitter
    #: types (measured 2026-11-03 against a bracketed root finder); 20 leaves room for extreme flows.
    MAXIMAL_NEWTON_ITERATIONS: ClassVar[int] = 20
    #: The Newton step in ln u below which the solve has converged, dimensionless; the result then agrees with a
    #: bracketed root finder to a relative 2e-14 (measured 2026-11-03).
    NEWTON_STEP_TOLERANCE: ClassVar[float] = 1e-10
    #: The largest Newton step in ln u, dimensionless: a clamp that keeps the first steps from a poor start inside the
    #: range where the function's slope holds.
    MAXIMAL_NEWTON_STEP: ClassVar[float] = 2.0

    emitter_design_load_in_watt: float
    emitter_design: EmitterDesign
    #: The log-mean excess of the design point, in K.
    design_log_mean_excess_in_kelvin: float = field(init=False)
    #: ``K`` of the characteristic equation, in W/K^n.
    coefficient_in_watt_per_kelvin_to_the_exponent: float = field(init=False)

    def __post_init__(self) -> None:
        """Refuse an invalid rating or design point, and derive the law's constants from them."""
        if not math.isfinite(self.emitter_design_load_in_watt) or self.emitter_design_load_in_watt <= 0.0:
            raise ValueError(
                f"The emitter design load must be above 0 W, got {self.emitter_design_load_in_watt} W: an emitter "
                "without a rating gives the room no heat."
            )
        design_log_mean_excess_in_kelvin = self.emitter_design.log_mean_excess_in_kelvin(
            EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS
        )
        object.__setattr__(self, "design_log_mean_excess_in_kelvin", design_log_mean_excess_in_kelvin)
        object.__setattr__(
            self,
            "coefficient_in_watt_per_kelvin_to_the_exponent",
            self.emitter_design_load_in_watt / design_log_mean_excess_in_kelvin**self.emitter_design.exponent,
        )

    @staticmethod
    def heat_in_watt(
        *,
        excess_temperature_in_kelvin: float,
        heat_capacity_flow_in_watt_per_kelvin: float,
        coefficient_in_watt_per_kelvin_to_the_exponent: float,
        exponent: float,
    ) -> float:
        """Return the heat an emitter exchanges with the room at a supply excess and a water flow, in W.

        The emitter gives ``Q = K * ΔT_lm ** n`` (EN 442-2), and the water gives up ``Q = m c (T_sup - T_ret)``. With
        the number of transfer units ``u = ln(θ_sup / θ_ret)`` the return excess is ``θ e^-u``, the heat ``m c θ
        (1 - e^-u)`` and the log-mean excess ``θ (1 - e^-u) / u``. Setting the two heats equal gives one equation,
        ``f(u) = n ln u + (1 - n) ln(1 - e^-u) - ln R = 0`` with ``R = K θ ** (n - 1) / (m c)``, which rises strictly
        in ``u``, so its root is unique. Newton runs on ``ln u`` from ``u = R`` (exact for ``n`` = 1), each step
        clamped to :attr:`MAXIMAL_NEWTON_STEP`, until a step is below :attr:`NEWTON_STEP_TOLERANCE`. The heat stays
        below the flow's capacity ``m c θ``, so the return never crosses the room. An excess at or below 0 K (water
        not warmer than the room) exchanges nothing. For example, ``K`` = 126.0 W/K^1.3, n = 1.3, 50 K and
        0.259 kg/s x 4180 J/(kg K) give 16,270 W, the radiators' rating at 70/55 °C.

        Args:
            excess_temperature_in_kelvin: The supply's excess over the room, ``θ``, in K.
            heat_capacity_flow_in_watt_per_kelvin: The water's mass flow times its specific heat, ``m c``, in W/K;
                above 0.
            coefficient_in_watt_per_kelvin_to_the_exponent: ``K`` of the characteristic equation, in W/K^n.
            exponent: The emitter exponent ``n``, dimensionless.

        Returns:
            The heat, in W, at least 0.

        Raises:
            EmitterLawDidNotConvergeError: If Newton takes :attr:`MAXIMAL_NEWTON_ITERATIONS` steps without
                converging.
        """
        if excess_temperature_in_kelvin <= 0.0:
            return 0.0
        log_ratio = math.log(
            coefficient_in_watt_per_kelvin_to_the_exponent
            * excess_temperature_in_kelvin ** (exponent - 1.0)
            / heat_capacity_flow_in_watt_per_kelvin
        )
        transfer_units = math.exp(log_ratio)
        for _ in range(EmitterLaw.MAXIMAL_NEWTON_ITERATIONS):
            one_minus_decay = -math.expm1(-transfer_units)
            residual = exponent * math.log(transfer_units) + (1.0 - exponent) * math.log(one_minus_decay) - log_ratio
            slope = exponent + (1.0 - exponent) * transfer_units * math.exp(-transfer_units) / one_minus_decay
            step = residual / slope
            transfer_units *= math.exp(-max(-EmitterLaw.MAXIMAL_NEWTON_STEP, min(EmitterLaw.MAXIMAL_NEWTON_STEP, step)))
            if abs(step) < EmitterLaw.NEWTON_STEP_TOLERANCE:
                return heat_capacity_flow_in_watt_per_kelvin * excess_temperature_in_kelvin * -math.expm1(-transfer_units)
        raise EmitterLawDidNotConvergeError(
            f"The emitter law found no root in {EmitterLaw.MAXIMAL_NEWTON_ITERATIONS} Newton steps for an excess of "
            f"{excess_temperature_in_kelvin} K, a heat capacity flow of {heat_capacity_flow_in_watt_per_kelvin} W/K, "
            f"K = {coefficient_in_watt_per_kelvin_to_the_exponent} W/K^n and n = {exponent}."
        )


class EmitterExchange(NamedTuple):
    """What the circuit exchanges with the building in one pass: its return, its heat and the emitters' shortfall."""

    #: The water's temperature leaving the emitters, in °C.
    return_temperature_in_celsius: float
    #: The heat the circuit gives the building, in W: positive while it heats, negative while it cools.
    thermal_power_delivered_in_watt: float
    #: The heat the emitters at this flow fall short of the building's ideal heating demand, in W, at least 0.
    shortfall_in_watt: float


@dataclass_json
@dataclass
class HeatDistributionConfig(ConfigBase):
    """Configuration of the HeatDistribution class, the water circuit between generator and rooms.

    Every value it needs is a property of the building it serves or a choice of its controller — the emitter type,
    the emitters' rating and design point, the mass flow the circuit carries, the floor area it heats and whether the
    circuit may cool — so these seven fields are sizable and :meth:`preset_building_derived` pins none of them.
    """

    MAIN_CLASS = "hisim.components.heat_distribution_system.HeatDistribution"

    component_id: ComponentID
    heating_system: Sizable[HeatDistributionSystemType] = sized_field(
        rule=Size.HEAT_DISTRIBUTION_SYSTEM_TYPE, value_type=HeatDistributionSystemType
    )
    water_mass_flow_rate_in_kg_per_second: Sizable[float] = sized_field(
        rule=Size.WATER_MASS_FLOW_RATE_IN_KG_PER_SECOND.rounded(2)
    )
    absolute_conditioned_floor_area_in_m2: Sizable[float] = sized_field(rule=Size.CONDITIONED_FLOOR_AREA_IN_M2)
    #: The emitters' rating at their design point, in W, the heat-distribution controller's emitter design load; the
    #: emitter law (:class:`EmitterLaw`) caps the heat the circuit gives the building by it.
    emitter_design_load_in_watt: Sizable[float] = sized_field(rule=Size.EMITTER_DESIGN_LOAD_IN_WATT)
    #: The supply temperature of the emitters' design point, in °C, the heat-distribution controller's; the emitter
    #: law rates the emitters at it.
    emitter_design_supply_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.EMITTER_DESIGN_SUPPLY_TEMPERATURE_IN_CELSIUS
    )
    #: The return temperature of the emitters' design point, in °C, the heat-distribution controller's.
    emitter_design_return_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.EMITTER_DESIGN_RETURN_TEMPERATURE_IN_CELSIUS
    )
    #: Whether the circuit may cool, copied from the heat distribution controller's ``cooling_enabled``. Sizable: left
    #: ``AUTO`` it is the controller's own choice. The system refuses a cooling command (``State`` -1) when it is false.
    cooling_enabled: Sizable[bool] = sized_field(rule=Size.HEAT_DISTRIBUTION_COOLING_ENABLED)
    position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup = (
        PositionHotWaterStorageInSystemSetup.PARALLEL
    )
    #: Whether the system pumps its distribution loop (D16 of ``roadmap/fluid_loops_spec.md``): True, the default, for
    #: a system that pumps its design flow, behind a buffer or a substation without a pump; False for one that passes
    #: on the flow its heat generator pumps. It must agree with ``position_hot_water_storage_in_system`` until that
    #: field goes (stage 3 of the spec): ``PARALLEL`` and ``NO_STORAGE_MASS_FLOW_FIX`` pump, the other positions do not.
    pumps_the_distribution_loop: bool = True
    #: CO2 footprint of investment in kg; None means postprocessing looks it up.
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro; None means postprocessing looks it up.
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years; None means postprocessing looks it up.
    lifetime_in_years: Optional[float] = None
    # maintenance cost in euro per year; None means postprocessing looks it up.
    maintenance_costs_in_euro_per_year: Optional[float] = None
    # subsidies as percentage of investment costs; None means postprocessing looks it up.
    subsidy_as_percentage_of_investment_costs: Optional[float] = None

    @preset
    @classmethod
    def preset_building_derived(cls, name: str) -> "HeatDistributionConfig":
        """The one heat distribution system, sized entirely to the building it serves."""
        return cls(component_id=ComponentID(name=name))


@dataclass
class HeatDistributionSystemState:
    """The heat distribution system's values of the latest pass: its temperatures, its flow, its heat and the shortfall.

    The flow is kept with the temperatures and the heat, so a circuit that publishes the previous step's values (one
    without a buffer) publishes its flow from that step too, and flow, temperatures and heat describe one step.
    """

    water_output_temperature_in_celsius: float = 25.0
    water_input_temperature_in_celsius: float = 25.0
    #: The water temperature the emitters see after internal mixing, in °C.
    effective_supply_temperature_in_celsius: float = 25.0
    thermal_power_delivered_in_watt: float = 0.0
    #: The heat the emitters at full flow fall short of the building's ideal heating demand, in W.
    emitter_shortfall_in_watt: float = 0.0
    #: The flow drawn from the hot end, in kg/s: the one the circuit publishes on its fluid loop.
    mass_flow_drawn_in_kg_per_second: float = 0.0

    def self_copy(self) -> "HeatDistributionSystemState":
        """Copy the Heat Distribution State."""
        return HeatDistributionSystemState(
            water_output_temperature_in_celsius=self.water_output_temperature_in_celsius,
            water_input_temperature_in_celsius=self.water_input_temperature_in_celsius,
            effective_supply_temperature_in_celsius=self.effective_supply_temperature_in_celsius,
            thermal_power_delivered_in_watt=self.thermal_power_delivered_in_watt,
            emitter_shortfall_in_watt=self.emitter_shortfall_in_watt,
            mass_flow_drawn_in_kg_per_second=self.mass_flow_drawn_in_kg_per_second,
        )


class HeatDistribution(cp.PhysicsComponent):
    """Heat Distribution System.

    It simulates the heat exchange between heat generator and building.

    Its circuit is the fluid loop ``distribution``, tagged on its four channels in every position: the supply it
    reads (``WaterTemperatureInput``), the return it publishes (``WaterTemperatureOutput``), the flow it draws from the
    hot end where it pumps, or passes on where it does not (``WaterMassFlowHDS``), and the flow arriving
    (``WaterMassFlowInput``), which it computes with only where it does not pump (``pumps_the_distribution_loop``).

    In the energy balance (complete Sankey spec §5.1, hydronic stage E) the system declares its ports behind a
    buffer (``PARALLEL``), where it books this step's heat on the buffer's start-of-step temperature: its end of the
    buffer's circuit (the fluid loop ``distribution``, which the buffer supplies), the heat it delivers to the building
    while it heats (``HeatDeliveredInWatt``, ``PRODUCTION``, space-heating heat) and the heat it takes from the building
    while its controller cools (``HeatDrawnForCoolingInWatt``, ``CONSUMPTION`` of ``COOLING``): the two directions of
    its signed ``ThermalPowerDelivered``, which the building computes with and which carries no port, since a port
    books one direction only. Without a buffer it declares none yet and the balance does not book its loop
    (:meth:`port_sets_in_the_energy_balance`): there its outputs lag one step behind its circuit, so its balance would
    not close (bead hisim-pnw7, the pipe water as a start-of-step node); until that lands it is drawn as undeclared.

    The circuit cools only where its configuration allows it (``cooling_enabled``, copied from its controller's
    configuration and off in every preset): a cooling command (``State`` -1) received while cooling is not enabled
    is refused with a ``ValueError``, since only a controller that may cool sends one.

    The emitters have a size, their rating at their design point (``emitter_design_load_in_watt``). While water flows
    the circuit gives the building its ideal demand, capped by what the emitters give at that flow, the supply
    temperature and the room's start-of-step temperature by EN 442-2 (:class:`EmitterLaw`,
    :meth:`exchange_with_the_building`). A too-small emitter or a too-cool supply therefore leaves the room colder;
    ``EmitterShortfallInWatt`` reports by how much the emitters fell short of the ideal heating demand.

    Where the circuit has its own pump (``PARALLEL``, ``NO_STORAGE_MASS_FLOW_FIX``) it mixes internally, so a hot
    buffer or generator never reaches the emitters. They see at most their design supply plus
    :attr:`SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN` (``T_eff``), whatever the inlet ``T_in`` is. The emitter circuit runs
    its flow ``m_emitter`` at ``T_eff`` and returns ``T_ret``; the circuit draws only
    ``m_drawn = m_emitter (T_eff - T_ret) / (T_in - T_ret)`` from the hot end and recirculates the rest. Both ends
    therefore book the same heat, ``m_drawn c (T_in - T_ret) = m_emitter c (T_eff - T_ret)``. The system publishes
    ``m_drawn`` on its fluid loop, ``T_ret`` as the loop's return and ``T_eff`` beside its inlet ``T_in``.

    Where the circuit has no pump of its own (``SERIES``, ``NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR``) it cannot
    recirculate its return, so it does not mix: its emitters see the inlet, and it passes on the flow its generator
    pumps. A step in which water flows at an inlet above the emitters' maximal supply is refused after it converged
    (:meth:`refuse_an_unmixable_hot_inlet`, owner decision of 2026-12-13).
    """

    cost_relevance = CostRelevance.PRICED

    # Inputs
    State = "State"
    WaterTemperatureInput = "WaterTemperatureInput"
    TheoreticalThermalBuildingDemand = "TheoreticalThermalBuildingDemand"
    ResidenceTemperatureIndoorAir = "ResidenceTemperatureIndoorAir"
    WaterMassFlowInput = "WaterMassFlowInput"
    #: The requested part-load ratio: the fraction of the step the heat distribution controller commands the circuit to
    #: run.
    RequestedPartLoadRatio = "RequestedPartLoadRatio"

    # Outputs
    WaterTemperatureInlet = "WaterTemperatureInlet"
    #: What the emitters get, in °C: where the circuit has its own pump, the inlet capped at the emitters' design
    #: supply plus :attr:`SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN`; where it has none, the inlet.
    EffectiveSupplyTemperatureInCelsius = "EffectiveSupplyTemperatureInCelsius"
    WaterTemperatureOutput = "WaterTemperatureOutput"
    WaterTemperatureDifference = "WaterTemperatureDifference"
    ThermalPowerDelivered = "ThermalPowerDelivered"
    #: The positive part of ThermalPowerDelivered, the heat delivered while heating, in W.
    HeatDeliveredInWatt = "HeatDeliveredInWatt"
    #: Minus the negative part of ThermalPowerDelivered, the heat taken from the building while cooling, in W.
    HeatDrawnForCoolingInWatt = "HeatDrawnForCoolingInWatt"
    WaterMassFlowHDS = "WaterMassFlowHDS"
    #: The actual part-load ratio: the fraction of the step the circuit ran, reported back to the controller.
    ActualPartLoadRatio = "ActualPartLoadRatio"
    #: The heat the emitters at full flow fall short of the building's ideal heating demand, in W.
    EmitterShortfallInWatt = "EmitterShortfallInWatt"

    #: How far below the heating curve's set supply the circuit's supply may be before an hour counts in the KPI of
    #: hours below the curve, in K. Source: owner decision 2026-11-03 (spec section 4.5 (b)). The generators aim at or
    #: above the curve: the heat pump switches on when the buffer falls to the curve, a boiler with hot-water
    #: preparation charges the buffer 5 K above it, and a boiler without hot-water preparation charges it to the curve.
    #: The 2 K are a margin for a boiler of the last kind, whose buffer settles a little below the curve between
    #: charges, so the KPI marks a supply that stays well below the curve, not that control band.
    SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN: ClassVar[float] = 2.0
    #: How far above the emitters' design supply the circuit's internal mixing valve lets their supply go, in K, one
    #: value for every emitter type. The cap is the configured design supply
    #: (``emitter_design_supply_temperature_in_celsius``, from :meth:`EmitterDesign.for_type_and_class`) plus this
    #: margin: 35 + 5 = 40 °C for a floor heating, 55 + 5 = 60 °C for radiators under a heat pump, 70 + 5 = 75 °C for
    #: radiators under a boiler. Source: owner
    #: decision of 2026-12-10, bead hisim-floor-heating-50c-supply-a325, which also put the valve inside this component.
    #: No standard states a margin above the design supply; the standards state absolute limits that protect the
    #: floor from damage. EN 1264-4:2021, 4.2.2.5.1, asks for a safety device, independent of the control unit, that
    #: cuts the floor circuit's heat before the temperature around the pipes exceeds the screed's limit, which
    #: manufacturers' safety thermostats set at 55 °C; the BEAMA guide to underfloor heating controls for domestic
    #: properties asks for a high-limit thermostat at 60 °C. The floor's comfort limit, EN 1264-2's 29 °C surface in
    #: occupied zones, is kept by the 35/28 °C design point, not by this margin.
    SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN: ClassVar[float] = 5.0
    #: The heat distribution system reports two KPI families (owner decision D1 of 2026-12-13). The emitter family
    #: keeps the names the system reported before it mixed: the mean, maximal and minimal "flow temperature",
    #: "return temperature" and "temperature difference" (flow less return) of heat distribution system. A heating
    #: circuit's flow temperature is the water entering its emitters, after the mixing valve; wherever the circuit
    #: does not mix it is the inlet, so those KPIs keep their values there. The inlet family, the constants below,
    #: reports the hot end before the valve, what the buffer or generator delivers: the mean, maximal and minimal
    #: inlet temperature and the temperature difference between inlet and return. The return is one temperature, the
    #: water leaving the emitters, which is also the water flowing back to the hot end, so it is reported once, in the
    #: emitter family. RenoVisor's result reads KPI names as addresses.
    MEAN_FLOW_TEMPERATURE_KPI: ClassVar[str] = "Mean flow temperature of heat distribution system"
    MAXIMAL_FLOW_TEMPERATURE_KPI: ClassVar[str] = "Max flow temperature of heat distribution system"
    MINIMAL_FLOW_TEMPERATURE_KPI: ClassVar[str] = "Min flow temperature of heat distribution system"
    MEAN_RETURN_TEMPERATURE_KPI: ClassVar[str] = "Mean return temperature of heat distribution system"
    MAXIMAL_RETURN_TEMPERATURE_KPI: ClassVar[str] = "Max return temperature of heat distribution system"
    MINIMAL_RETURN_TEMPERATURE_KPI: ClassVar[str] = "Min return temperature of heat distribution system"
    MEAN_FLOW_RETURN_DIFFERENCE_KPI: ClassVar[str] = "Mean temperature difference of heat distribution system"
    MAXIMAL_FLOW_RETURN_DIFFERENCE_KPI: ClassVar[str] = "Max temperature difference of heat distribution system"
    MINIMAL_FLOW_RETURN_DIFFERENCE_KPI: ClassVar[str] = "Min temperature difference of heat distribution system"
    MEAN_INLET_TEMPERATURE_KPI: ClassVar[str] = "Mean inlet temperature of heat distribution system"
    MAXIMAL_INLET_TEMPERATURE_KPI: ClassVar[str] = "Max inlet temperature of heat distribution system"
    MINIMAL_INLET_TEMPERATURE_KPI: ClassVar[str] = "Min inlet temperature of heat distribution system"
    MEAN_INLET_RETURN_DIFFERENCE_KPI: ClassVar[str] = (
        "Mean temperature difference between inlet and return of heat distribution system"
    )
    MAXIMAL_INLET_RETURN_DIFFERENCE_KPI: ClassVar[str] = (
        "Max temperature difference between inlet and return of heat distribution system"
    )
    MINIMAL_INLET_RETURN_DIFFERENCE_KPI: ClassVar[str] = (
        "Min temperature difference between inlet and return of heat distribution system"
    )
    #: The names of the three emitter KPIs (:meth:`emitter_kpi_entries`), spelled from their constants so a changed
    #: tolerance renames its KPI with it; RenoVisor's result reads them.
    SUPPLY_BELOW_CURVE_HOURS_KPI: ClassVar[str] = (
        f"Hours of heat distribution supply more than {SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN:.1f} K below the heating "
        "curve in the heating season"
    )
    EMITTER_SHORTFALL_HOURS_KPI: ClassVar[str] = "Hours of emitter heat below the building's ideal heating demand"
    EMITTER_SHORTFALL_ENERGY_KPI: ClassVar[str] = "Energy of emitter heat below the building's ideal heating demand"

    #: The positions in which the heat distribution system pumps its own design flow, because the component at the
    #: other end of its circuit (a buffer, or a district-heating substation without a pump) moves no water itself.
    POSITIONS_PUMPING_THE_DESIGN_FLOW: ClassVar[Tuple[PositionHotWaterStorageInSystemSetup, ...]] = (
        PositionHotWaterStorageInSystemSetup.PARALLEL,
        PositionHotWaterStorageInSystemSetup.NO_STORAGE_MASS_FLOW_FIX,
    )

    # Similar components to connect to:
    # 1. Building
    @utils.measure_execution_time
    def __init__(
        self,
        config: HeatDistributionConfig,
        my_simulation_parameters: SimulationParameters,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct all the neccessary attributes."""
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.heat_distribution_system_config = config

        self.thermal_power_delivered_in_watt: float = 0.0
        self.water_temperature_output_in_celsius: float = 21
        self.water_input_temperature_in_celsius: float = 21

        self.heating_distribution_system_water_mass_flow_rate_in_kg_per_second: float = concrete(
            self.heat_distribution_system_config.water_mass_flow_rate_in_kg_per_second
        )

        self.absolute_conditioned_floor_area_in_m2: float = concrete(
            self.heat_distribution_system_config.absolute_conditioned_floor_area_in_m2
        )
        #: Whether the circuit may cool; a cooling command is refused when it is false.
        self.cooling_enabled: bool = concrete(self.heat_distribution_system_config.cooling_enabled)

        self.position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup = (
            self.heat_distribution_system_config.position_hot_water_storage_in_system
        )
        #: Whether the circuit pumps its own design flow; otherwise it reads the flow of its heat generator.
        self.pumps_its_design_flow: bool = (
            self.position_hot_water_storage_in_system in self.POSITIONS_PUMPING_THE_DESIGN_FLOW
        )
        self.refuse_a_pumping_flag_the_position_contradicts()
        self.refuse_a_design_flow_that_moves_no_water()
        #: The type of emitter the circuit feeds; its design point gives the loop's maximal supply temperature.
        self.emitter_type: HeatDistributionSystemType = concrete(self.heat_distribution_system_config.heating_system)
        #: The emitters' law, which caps the heat the circuit gives the building; its design point is the one the
        #: distribution loop declares as its design supply limit.
        self.emitter_law = EmitterLaw(
            emitter_design_load_in_watt=float(concrete(self.heat_distribution_system_config.emitter_design_load_in_watt)),
            emitter_design=EmitterDesign.at(
                self.emitter_type,
                float(concrete(self.heat_distribution_system_config.emitter_design_supply_temperature_in_celsius)),
                float(concrete(self.heat_distribution_system_config.emitter_design_return_temperature_in_celsius)),
            ),
        )
        #: The highest water temperature the emitters may see, in °C: their design supply plus the mixing margin.
        self.maximal_emitter_supply_temperature_in_celsius: float = (
            self.emitter_law.emitter_design.maximal_supply_temperature_in_celsius
            + self.SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN
        )
        #: The circuit's own pump, a constant pump at the design flow, where it pumps that flow itself; None where it
        #: reads the flow its heat generator pumps.
        self.pump: Optional[ConstantFlowPump] = (
            ConstantFlowPump(
                design_mass_flow_in_kg_per_second=self.heating_distribution_system_water_mass_flow_rate_in_kg_per_second
            )
            if self.pumps_its_design_flow
            else None
        )
        #: Whether the system declares its energy ports: only behind a buffer, where its outputs are this step's
        #: (see the class docstring).
        self.declares_energy_ports: bool = (
            self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL
        )
        #: The circuit as a fluid loop (complete Sankey spec §5.1), tagged on its four channels in every position;
        #: the energy balance books it only where the system declares its energy ports
        #: (:meth:`port_sets_in_the_energy_balance`). Its generator end supplies it; it may cool exactly where the
        #: configuration enables cooling (``cooling_enabled``), so one configuration line decides both what the circuit
        #: does and what its loop declares; whether it pumps the loop is ``pumps_the_distribution_loop``. Its design
        #: supply limit is the emitter law's design supply, which the balance report's loop statistics read in every
        #: position.
        self.distribution_loop = FluidLoop(
            "distribution",
            carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT,
            fluid=LoopFluid.WATER,
            supplies=False,
            may_cool=self.cooling_enabled,
            pumps=self.heat_distribution_system_config.pumps_the_distribution_loop,
            design_supply_temperature_in_celsius=self.emitter_law.emitter_design.maximal_supply_temperature_in_celsius,
            design_limit_source=(
                f"EmitterDesign.at({self.emitter_type.name}, "
                f"{self.emitter_law.emitter_design.maximal_supply_temperature_in_celsius!r}, "
                f"{self.emitter_law.emitter_design.maximal_return_temperature_in_celsius!r})"
            ),
        )

        self.build()

        self.state: HeatDistributionSystemState = HeatDistributionSystemState(
            water_output_temperature_in_celsius=21.0,
            water_input_temperature_in_celsius=21.0,
            effective_supply_temperature_in_celsius=21.0,
            thermal_power_delivered_in_watt=0,
        )
        self.previous_state: HeatDistributionSystemState = self.state.self_copy()

        # Inputs
        self.state_channel: cp.ComponentInput = self.add_input(
            self.component_name, self.State, lt.LoadTypes.ANY, lt.Units.ANY, True
        )

        self.theoretical_thermal_building_demand_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TheoreticalThermalBuildingDemand,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            True,
        )

        self.water_temperature_input_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WaterTemperatureInput,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
            fluid_loop=self.distribution_loop.temperature_in,
        )

        self.residence_temperature_input_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.ResidenceTemperatureIndoorAir,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            True,
        )

        # The flow arriving: the flow the circuit runs on where it does not pump, else its own flow returning, which it
        # reads for the loop's book only.
        self.water_mass_flow_rate_hp_in_kg_per_second_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.WaterMassFlowInput,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            not self.pumps_its_design_flow,
            fluid_loop=self.distribution_loop.flow_in,
        )

        # Outputs
        self.water_temperature_inlet_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureInlet,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The water temperature arriving from the buffer or generator, in °C: the hot end of the circuit, "
                "which may be charged above the emitters' design supply. Behind a buffer it is this step's; without "
                "a buffer it is the previous step's, as are all of the circuit's outputs, and in a step without flow "
                "it is the pipe water's temperature, relaxed toward the room."
            ),
        )
        self.effective_supply_temperature_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.EffectiveSupplyTemperatureInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The water temperature entering the emitters, in °C. Where the circuit has its own pump it is the "
                "inlet capped at the emitters' design supply plus the circuit's mixing margin: the circuit mixes a "
                "hotter inlet with its own return, so the emitters never see a hotter supply. Where it has no pump "
                "of its own it does not mix, and this is the inlet."
            ),
        )
        self.water_temperature_outlet_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureOutput,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.WaterTemperatureOutput} will follow.",
            fluid_loop=self.distribution_loop.temperature_out,
        )
        self.water_temperature_difference_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.WaterTemperatureDifference,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.KELVIN,
            output_description=f"here a description for {self.WaterTemperatureDifference} will follow.",
        )
        self.thermal_power_delivered_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.ThermalPowerDelivered,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "Heat the circuit delivers to the building, in W, the mean over the step: positive while it heats, "
                "negative while it cools. Behind a buffer it is the heat of this step's circuit, m c (T_sup - T_ret); "
                "without a buffer it lags one step."
            ),
        )
        # The signed heat above is the physics channel the building computes with and carries no port, since a port
        # books one direction only; its two directions, each >= 0, carry the ports: heating is space-heating heat
        # produced for the building, cooling (the controller's cooling mode, running water cooler than the room) is
        # heat taken from the building, booked as COOLING the system consumes.
        self.heat_delivered_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatDeliveredInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                f"Heat the circuit delivers to the building while it heats, in W, >= 0: {self.ThermalPowerDelivered} "
                "in a step in which it is positive, else 0."
            ),
            energy_port=(
                EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT)
                if self.declares_energy_ports
                else None
            ),
        )
        self.heat_drawn_for_cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatDrawnForCoolingInWatt,
            lt.LoadTypes.COOLING,
            lt.Units.WATT,
            output_description=(
                f"Heat the circuit takes out of the building while it cools, in W, >= 0: minus {self.ThermalPowerDelivered} "
                "in a step in which that is negative, else 0."
            ),
            energy_port=(
                EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.COOLING)
                if self.declares_energy_ports
                else None
            ),
        )
        self.water_mass_flow_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.WaterMassFlowHDS,
            lt.LoadTypes.WARM_WATER,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The mass flow drawn from the buffer or generator, in kg/s. Where the circuit has its own pump: its "
                "design flow while the inlet is at or below the emitters' maximal supply, less while it mixes a "
                "hotter inlet with its own return (times the part-load ratio behind a buffer), 0 while the valve "
                "stops the pump. Where it has none: the flow its heat generator pumps, read at WaterMassFlowInput "
                "and passed on. Without a buffer it is the previous step's, with the temperatures and the heat."
            ),
            fluid_loop=self.distribution_loop.flow_out,
        )

        self.emitter_shortfall_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.EmitterShortfallInWatt,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The heat the emitters fall short of the building's ideal heating demand while the circuit heats, in W, "
                ">= 0: the demand less what the emitters give at the circuit's full flow, its supply temperature and the "
                "room's start-of-step temperature (EN 442-2); 0 while the emitters can give the demand, while the valve "
                "is shut and while no water flows. It is not multiplied by the part-load ratio."
            ),
        )

        self.part_load_command = PartLoadCommand(
            self,
            requested_ratio_input_name=self.RequestedPartLoadRatio,
            actual_ratio_output_name=self.ActualPartLoadRatio,
            device_description="the heat distribution system's circuit",
        )

        self.add_default_connections(self.get_default_connections_from_heat_distribution_controller())
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_district_heating())
        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL:
            self.add_default_connections(self.get_default_connections_from_simple_hot_water_storage())

    def get_default_connections_from_heat_distribution_controller(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get heat distribution controller default connections."""

        connections = []
        heat_distribution_controller_classname = HeatDistributionController.get_classname()
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.State,
                heat_distribution_controller_classname,
                HeatDistributionController.State,
            )
        )
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.RequestedPartLoadRatio,
                heat_distribution_controller_classname,
                HeatDistributionController.RequestedPartLoadRatio,
            )
        )
        return connections

    def get_default_connections_from_building(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get building default connections."""

        connections = []
        building_classname = Building.get_classname()
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.TheoreticalThermalBuildingDemand,
                building_classname,
                Building.TheoreticalThermalBuildingDemand,
            )
        )

        # the room temperature at the start of the step: a clamp on the same pass's room temperature and the heat
        # delivered into the room can alternate from pass to pass
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.ResidenceTemperatureIndoorAir,
                building_classname,
                Building.TemperatureIndoorAirAtStartOfStepInCelsius,
            )
        )
        return connections

    def get_default_connections_from_simple_hot_water_storage(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get simple hot water storage default connections."""
        # use importlib for importing the other component in order to avoid circular-import errors
        component_module_name = "hisim.components.simple_water_storage"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "SimpleHotWaterStorage")
        connections = []
        hws_classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.WaterTemperatureInput,
                hws_classname,
                component_class.WaterTemperatureToHeatDistribution,
            )
        )
        # the circuit's own flow, passed back by the buffer: the distribution loop's fourth wire
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.WaterMassFlowInput,
                hws_classname,
                component_class.WaterMassFlowRateToHeatDistributionSystem,
            )
        )
        return connections

    def get_default_connections_from_district_heating(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get distrct heating default connections."""
        # use importlib for importing the other component in order to avoid circular-import errors
        # for district heating as heating source no
        component_module_name = "hisim.components.generic_district_heating"
        component_module = importlib.import_module(name=component_module_name)
        component_class = getattr(component_module, "DistrictHeating")

        connections = []
        classname = component_class.get_classname()
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.WaterTemperatureInput,
                classname,
                component_class.WaterOutputShTemperature,
            )
        )
        # the circuit's own flow, passed on by the substation, which heats it: the distribution loop's fourth wire
        connections.append(
            cp.ComponentConnection(
                HeatDistribution.WaterMassFlowInput,
                classname,
                component_class.WaterOutputShMassFlowRate,
            )
        )
        return connections

    def build(
        self,
    ) -> None:
        """Build function.

        The function sets important constants and parameters for the calculations.
        """
        self.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius: float = (
            PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=lt.LoadTypes.WATER
            ).specific_heat_capacity_in_joule_per_kg_per_kelvin
        )
        self.density_of_water_in_kg_per_m3: float = PhysicsConfig.get_properties_for_energy_carrier(
            energy_carrier=lt.LoadTypes.WATER
        ).density_in_kg_per_m3

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_save_state(self) -> None:
        """Save the current state."""
        self.previous_state = self.state.self_copy()
        # pass

    def i_restore_state(self) -> None:
        """Restore the previous state."""
        self.state = self.previous_state.self_copy()
        # pass

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Refuse a converged step in which a circuit without its own pump carried an inlet its emitters may not see."""
        self.refuse_an_unmixable_hot_inlet(timestep)

    def write_to_report(self) -> List[str]:
        """Write important variables to report."""
        return self.heat_distribution_system_config.get_string_dict()

    def refuse_an_unmixable_hot_inlet(self, timestep: int) -> None:
        """Refuse a step in which water flowed through a circuit without its own pump at an inlet above the emitters' cap.

        A mixing valve holds the emitters at their maximal supply by recirculating their return, which needs a pump on
        the emitter side. Where the heat generator pumps the circuit (``SERIES``,
        ``NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR``) the circuit therefore does not mix, and an inlet above the cap
        would reach the emitters. It is checked once per step, on the converged values, so a pass that has not yet
        converged is not refused. For example, a floor heating capped at 40 °C on a heat pump that pumps 0.27 kg/s at
        45 °C through it is refused; the same heat pump at 38 °C, or at 45 °C with no flow, is not. Owner decision of
        2026-12-13 (bead hisim-floor-heating-50c-supply-a325): fail loudly, no silent mixing.

        Args:
            timestep: The converged step, named in the message.

        Raises:
            ValueError: If the circuit has no pump of its own, water flowed and the inlet exceeded the cap, naming the
                position, the temperatures and what to change.
        """
        if (
            self.pump is None
            and self.state.mass_flow_drawn_in_kg_per_second > 0.0
            and self.state.water_input_temperature_in_celsius > self.maximal_emitter_supply_temperature_in_celsius
        ):
            raise ValueError(
                f"{self.component_name}: at position {self.position_hot_water_storage_in_system.value} the heat "
                "distribution system has no pump of its own, so it cannot mix its return into a hot supply, and in "
                f"timestep {timestep} its emitters would see {self.state.water_input_temperature_in_celsius:.2f} °C, "
                f"above their maximal supply of {self.maximal_emitter_supply_temperature_in_celsius:.2f} °C (design "
                f"supply plus {self.SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN:.1f} K). Give the circuit its own pump: put a "
                "buffer in front of it (PARALLEL) or let it pump its design flow (NO_STORAGE_MASS_FLOW_FIX, "
                "pumps_the_distribution_loop: true); or keep the generator's supply at or below the emitters' maximal "
                "supply."
            )

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate the heat distribution system.

        Where the system pumps its own design flow (a buffer in front of it, or a district-heating substation without
        a pump), the pump stops while the controller's valve is shut: the circuit then moves no water, carries no heat
        and returns its effective supply, the inlet capped at the emitters' maximal supply, as the water standing in the
        emitters (:meth:`pump_stopped_by_the_valve`). Before, it went on pumping the
        design flow with the valve shut and returned the inlet cooled by a hundredth of its difference to the room,
        so the buffer booked heat into a circuit that delivered none to the building.

        Behind a buffer (``PARALLEL``) the circuit publishes this step's heat and temperatures: the buffer sends its
        start-of-step temperature as the inlet, the circuit caps it at the emitters' maximal supply, returns that
        effective supply less what the building takes, and both ends book ``m_drawn c (T_in - T_ret)`` from the same
        values. Without a buffer the outputs, the drawn flow among them, still lag one step. Only a circuit with its
        own pump mixes; one without passes its generator's flow on at the inlet temperature
        (:meth:`refuse_an_unmixable_hot_inlet`). The heat is the building's ideal demand, capped by
        the emitters' law at the emitter circuit's flow, its effective supply and the room's start-of-step
        temperature (:meth:`exchange_with_the_building`), so the return stays between the effective supply and the
        room. A supply on the wrong side of the room, for example 16 °C while heating a room at 20 °C, returns
        unchanged and delivers no heat. Behind a buffer the
        circuit runs the requested ratio, the fraction of the step its controller commands (``RequestedPartLoadRatio``):
        it publishes that fraction of the drawn flow and of its heat, and reports the actual ratio, the fraction it ran
        (``ActualPartLoadRatio``).

        Raises:
            ValueError: If the controller commands cooling (``State`` -1) while the configuration does not enable it.
        """

        # Get inputs ------------------------------------------------------------------------------------------------------------
        state_controller = stsv.get_input_value(self.state_channel)
        if state_controller == -1 and not self.cooling_enabled:
            raise ValueError(
                f"{self.component_name}: the controller commands cooling (State -1) in timestep {timestep}, but "
                "cooling_enabled is false in this heat distribution system's configuration. Enable cooling in the heat "
                "distribution controller's configuration, which the system copies, or find why its controller cools."
            )
        theoretical_thermal_building_demand_in_watt = stsv.get_input_value(
            self.theoretical_thermal_building_demand_channel
        )
        residence_temperature_input_in_celsius = stsv.get_input_value(self.residence_temperature_input_channel)
        water_temperature_input_in_celsius = stsv.get_input_value(self.water_temperature_input_channel)
        # only a circuit with its own pump can recirculate its return through a mixing valve
        effective_supply_temperature_in_celsius = (
            self.emitter_supply_temperature_in_celsius(
                inlet_temperature_in_celsius=water_temperature_input_in_celsius,
                maximal_emitter_supply_temperature_in_celsius=self.maximal_emitter_supply_temperature_in_celsius,
            )
            if self.pump is not None
            else water_temperature_input_in_celsius
        )

        pump_stands = self.pump is not None and self.pump_stopped_by_the_valve(state_controller)
        if pump_stands:
            emitter_mass_flow_in_kg_per_second = 0.0
        elif self.pump is not None:
            # a constant pump: its flow is its design flow, whatever heat the circuit carries
            emitter_mass_flow_in_kg_per_second = self.pump.design_mass_flow_in_kg_per_second
        else:
            # a circuit that does not pump runs on the flow its heat generator pumps
            emitter_mass_flow_in_kg_per_second = stsv.get_input_value(
                self.water_mass_flow_rate_hp_in_kg_per_second_channel
            )

        emitter_shortfall_in_watt = 0.0
        if pump_stands:
            # the valve is shut and the pump stands: no water moves, no heat is exchanged, and the water standing in the
            # emitters behind the valve is at most at their effective supply
            water_temperature_output_in_celsius = effective_supply_temperature_in_celsius
            thermal_power_delivered_in_watt = 0.0
        elif emitter_mass_flow_in_kg_per_second == 0:
            # reached only by a circuit without its own pump whose generator pumps nothing: the pipe water relaxes
            (
                water_temperature_input_in_celsius,
                water_temperature_output_in_celsius,
                thermal_power_delivered_in_watt,
            ) = self.determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
                residence_temperature_in_celsius=residence_temperature_input_in_celsius,
            )
            effective_supply_temperature_in_celsius = water_temperature_input_in_celsius
        else:
            if state_controller in (1, -1):
                exchange = self.exchange_with_the_building(
                    emitter_law=self.emitter_law,
                    supply_temperature_in_celsius=effective_supply_temperature_in_celsius,
                    room_temperature_in_celsius=residence_temperature_input_in_celsius,
                    mass_flow_in_kg_per_second=emitter_mass_flow_in_kg_per_second,
                    ideal_demand_in_watt=theoretical_thermal_building_demand_in_watt,
                )
                water_temperature_output_in_celsius = exchange.return_temperature_in_celsius
                thermal_power_delivered_in_watt = exchange.thermal_power_delivered_in_watt
                emitter_shortfall_in_watt = exchange.shortfall_in_watt

            elif state_controller == 0:
                thermal_power_delivered_in_watt = 0.0
                # keep temperature almost as is, as no heating/cooling occurs,
                # but introduce small change of temperature to account for heat loss and gain
                # between heat distribution system and building
                water_temperature_output_in_celsius = water_temperature_input_in_celsius + 0.01 * (
                    residence_temperature_input_in_celsius - water_temperature_input_in_celsius
                )
            else:
                raise ValueError("unknown hds controller mode")

        mass_flow_drawn_in_kg_per_second = self.mass_flow_drawn_in_kg_per_second(
            inlet_temperature_in_celsius=water_temperature_input_in_celsius,
            effective_supply_temperature_in_celsius=effective_supply_temperature_in_celsius,
            return_temperature_in_celsius=water_temperature_output_in_celsius,
            emitter_mass_flow_in_kg_per_second=emitter_mass_flow_in_kg_per_second,
        )

        actual_ratio = 1.0 if mass_flow_drawn_in_kg_per_second > 0 else 0.0
        if (
            self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL
            and mass_flow_drawn_in_kg_per_second > 0
        ):
            # the circuit runs the requested ratio its controller commands: the averaged drawn flow and its heat
            actual_ratio = self.part_load_command.requested_ratio(stsv)
            mass_flow_drawn_in_kg_per_second *= actual_ratio
            thermal_power_delivered_in_watt *= actual_ratio
        self.part_load_command.publish_actual_ratio(stsv, actual_ratio)

        # Set outputs -----------------------------------------------------------------------------------------------------------
        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL:
            # behind a buffer the circuit's heat is this step's, booked on the buffer's start temperature
            published = HeatDistributionSystemState(
                water_output_temperature_in_celsius=water_temperature_output_in_celsius,
                water_input_temperature_in_celsius=water_temperature_input_in_celsius,
                effective_supply_temperature_in_celsius=effective_supply_temperature_in_celsius,
                thermal_power_delivered_in_watt=thermal_power_delivered_in_watt,
                emitter_shortfall_in_watt=emitter_shortfall_in_watt,
                mass_flow_drawn_in_kg_per_second=mass_flow_drawn_in_kg_per_second,
            )
        else:
            # without a buffer the outputs, the flow among them, still lag one step
            published = self.state
        stsv.set_output_value(self.water_temperature_inlet_channel, published.water_input_temperature_in_celsius)
        stsv.set_output_value(self.effective_supply_temperature_channel, published.effective_supply_temperature_in_celsius)
        stsv.set_output_value(self.water_temperature_outlet_channel, published.water_output_temperature_in_celsius)
        stsv.set_output_value(
            self.water_temperature_difference_channel,
            published.water_input_temperature_in_celsius - published.water_output_temperature_in_celsius,
        )
        stsv.set_output_value(self.thermal_power_delivered_channel, published.thermal_power_delivered_in_watt)
        stsv.set_output_value(self.heat_delivered_channel, max(0.0, published.thermal_power_delivered_in_watt))
        stsv.set_output_value(self.heat_drawn_for_cooling_channel, max(0.0, -published.thermal_power_delivered_in_watt))
        stsv.set_output_value(self.water_mass_flow_channel, published.mass_flow_drawn_in_kg_per_second)
        stsv.set_output_value(self.emitter_shortfall_channel, published.emitter_shortfall_in_watt)

        # write values to state
        self.state.water_output_temperature_in_celsius = water_temperature_output_in_celsius
        self.state.water_input_temperature_in_celsius = water_temperature_input_in_celsius
        self.state.effective_supply_temperature_in_celsius = effective_supply_temperature_in_celsius
        self.state.thermal_power_delivered_in_watt = thermal_power_delivered_in_watt
        self.state.emitter_shortfall_in_watt = emitter_shortfall_in_watt
        self.state.mass_flow_drawn_in_kg_per_second = mass_flow_drawn_in_kg_per_second

    def port_sets_in_the_energy_balance(self) -> Tuple[cp.FluidLoopPortSet, ...]:
        """Return the distribution loop where the system declares its energy ports, behind a buffer; else none.

        Without a buffer the system's outputs lag one step behind its loop, so its balance would not close (bead
        hisim-pnw7); the balance then draws it as undeclared, as before its loop was tagged in every position. The
        build's loop walk reads :meth:`port_sets`, which holds the loop in every position. Stage 3 of
        ``roadmap/fluid_loops_spec.md`` removes this exception.
        """
        return self.port_sets() if self.declares_energy_ports else ()

    def refuse_a_pumping_flag_the_position_contradicts(self) -> None:
        """Refuse a ``pumps_the_distribution_loop`` that disagrees with the position the circuit computes its flow from.

        Until stage 3 of ``roadmap/fluid_loops_spec.md`` the circuit takes its flow from
        ``position_hot_water_storage_in_system``: ``PARALLEL`` and ``NO_STORAGE_MASS_FLOW_FIX`` pump the design flow,
        the other positions read their generator's flow. The flag states the same fact for the build's loop walk, so
        the two must agree. For example, ``SERIES`` with the default ``pumps_the_distribution_loop: true`` is refused.

        Raises:
            ValueError: If the flag and the position disagree, naming both.
        """
        stated = self.heat_distribution_system_config.pumps_the_distribution_loop
        if stated != self.pumps_its_design_flow:
            behaviour = "pumps its design flow" if self.pumps_its_design_flow else "runs on the flow its heat generator pumps"
            raise ValueError(
                f"{self.component_name}: pumps_the_distribution_loop is {str(stated).lower()}, but at position "
                f"{self.position_hot_water_storage_in_system.value} the circuit {behaviour}; set "
                f"pumps_the_distribution_loop: {str(self.pumps_its_design_flow).lower()}."
            )

    @staticmethod
    def pump_stopped_by_the_valve(valve_state: float) -> bool:
        """Return whether the controller's valve state stops the circuit's own pump.

        The heat distribution controller publishes 1 for a valve open for heating, -1 for one open for cooling and
        0 for a shut valve (also outside the heating season). A pump that moves the design flow stands while the
        valve is shut. For example, 0 stops the pump and 1 and -1 keep it running.

        Args:
            valve_state: The controller's ``State`` output.

        Returns:
            True if the valve is shut.
        """
        return valve_state == 0

    def refuse_a_design_flow_that_moves_no_water(self) -> None:
        """Refuse a circuit that pumps its own design flow when that flow is not above 0 kg/s.

        Where the system pumps its own design flow (``PARALLEL`` or ``NO_STORAGE_MASS_FLOW_FIX``), that flow is the
        only water it moves, so a design flow of 0 kg/s would deliver no heat to the building at any valve state. For
        example, a design flow sized from a very small heating load and rounded to two decimals, 0.0049 kg/s, becomes
        0.0 kg/s and is refused here. Where the heat generator moves the water, the design flow is not used and is not
        checked.

        Raises:
            ValueError: If the system pumps its own design flow and the flow is not above 0 kg/s.
        """
        design_flow_in_kg_per_second = self.heating_distribution_system_water_mass_flow_rate_in_kg_per_second
        if self.pumps_its_design_flow and design_flow_in_kg_per_second <= 0:
            raise ValueError(
                f"{self.component_name}: water_mass_flow_rate_in_kg_per_second is {design_flow_in_kg_per_second} "
                f"kg/s, but at position {self.position_hot_water_storage_in_system.value} the heat distribution "
                "system pumps this design flow itself, so it must be above 0 kg/s; a circuit without flow delivers "
                "no heat to the building."
            )

    def determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
        self,
        residence_temperature_in_celsius: float,
    ) -> Any:
        """Calculate cooled or heated water temperature due to free convection after heat exchange between heat distribution system and building without mass flow."""

        # source1: https://www.mdpi.com/1996-1073/16/15/5850
        # source2: https://www.researchgate.net/publication/305659004_Modelling_and_Simulation_of_Underfloor_Heating_System_Supplied_from_Heat_Pump
        # source3: https://www.sciencedirect.com/science/article/pii/S0378778816312749?via%3Dihub
        # assumption1: https://www.heizsparer.de/heizung/heizkorper/fussbodenheizung/fussbodenheizung-planen-heizkreise-berechnen
        # assumption2: heat transfer direction just to the room --> other direction is adiabatic
        # assumption3: still air and no floor covering considered

        height_of_screed = 40 / 1000  # in m
        thermal_conductivity_screed = 1.4  # in W/(m^2K)
        heat_transfer_coefficient_screed_to_air = 5.8  # assumption3
        inner_pipe_diameter = 16 / 1000  # in m  # Task 44 IEA Annex 38
        outer_pipe_diameter = (16 + 2) / 1000  # in m  # Task 44 IEA Annex 38

        heat_resistance_coefficient_hds_pipe_to_air = (
            height_of_screed / thermal_conductivity_screed + 1 / heat_transfer_coefficient_screed_to_air
        )

        length_of_hds_pipe = 8.8 * self.absolute_conditioned_floor_area_in_m2  # in m -> assumption1
        inner_volume_of_hds = (np.pi / 4) * ((inner_pipe_diameter) ** 2) * length_of_hds_pipe  # in m^3

        outer_surface_of_hds_pipe = np.pi * outer_pipe_diameter * length_of_hds_pipe  # in m^2

        mass_of_water_in_hds = inner_volume_of_hds * self.density_of_water_in_kg_per_m3

        time_constant_hds = (
            mass_of_water_in_hds * self.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius
        ) * (heat_resistance_coefficient_hds_pipe_to_air / outer_surface_of_hds_pipe)

        water_temperature_input_in_celsius = residence_temperature_in_celsius + (
            (self.state.water_input_temperature_in_celsius - residence_temperature_in_celsius)
            * math.exp(-(self.my_simulation_parameters.seconds_per_timestep) / time_constant_hds)
        )
        water_temperature_output_in_celsius = residence_temperature_in_celsius + (
            (self.state.water_output_temperature_in_celsius - residence_temperature_in_celsius)
            * math.exp(-(self.my_simulation_parameters.seconds_per_timestep) / time_constant_hds)
        )

        thermal_power_delivered_effective_in_watt = self.state.thermal_power_delivered_in_watt * math.exp(
            -(self.my_simulation_parameters.seconds_per_timestep) / time_constant_hds
        )

        return (
            water_temperature_input_in_celsius,
            water_temperature_output_in_celsius,
            thermal_power_delivered_effective_in_watt,
        )

    @staticmethod
    def exchange_with_the_building(
        *,
        emitter_law: EmitterLaw,
        supply_temperature_in_celsius: float,
        room_temperature_in_celsius: float,
        mass_flow_in_kg_per_second: float,
        ideal_demand_in_watt: float,
    ) -> EmitterExchange:
        """Return the circuit's return temperature, its heat to the building and the emitters' shortfall, in °C and W.

        The ideal demand is the heat that would hold the room at its set point: positive for heating, negative for
        cooling. The circuit gives the building that demand, capped by the heat its emitters exchange at this flow by
        EN 442-2 (:meth:`EmitterLaw.heat_in_watt`): for heating with the supply's excess over the room, for cooling
        with the room's excess over the supply. Water on the wrong side of the room exchanges nothing (the dead zone).
        The return is ``T_sup - Q / (m c)``, so sender and receiver book the same ``m c (T_sup - T_ret)``. The
        shortfall is the heating demand the emitters could not give, 0 for a cooling demand. For example, 16,270 W
        radiators at 0.26 kg/s with a 43.3 °C supply in a 20 °C room give 6,298 W; a demand of 6,000 W is met in full
        and returns 37.8 °C, a demand of 7,000 W gets 6,298 W and leaves a shortfall of 702 W.

        Args:
            emitter_law: The emitters' law.
            supply_temperature_in_celsius: The water's temperature entering the emitters, in °C.
            room_temperature_in_celsius: The room's temperature, in °C.
            mass_flow_in_kg_per_second: The circuit's mass flow, in kg/s, above 0.
            ideal_demand_in_watt: The building's ideal demand, in W: positive for heating, negative for cooling.

        Returns:
            The return temperature, the heat to the building and the shortfall.
        """
        heat_capacity_flow_in_watt_per_kelvin = mass_flow_in_kg_per_second * Water.SPECIFIC_HEAT_J_PER_KG_K
        # the excess that drives the heat: water above the room for heating, the room above the water for cooling
        excess_temperature_in_kelvin = (
            supply_temperature_in_celsius - room_temperature_in_celsius
            if ideal_demand_in_watt >= 0.0
            else room_temperature_in_celsius - supply_temperature_in_celsius
        )
        emitter_heat_in_watt = EmitterLaw.heat_in_watt(
            excess_temperature_in_kelvin=excess_temperature_in_kelvin,
            heat_capacity_flow_in_watt_per_kelvin=heat_capacity_flow_in_watt_per_kelvin,
            coefficient_in_watt_per_kelvin_to_the_exponent=emitter_law.coefficient_in_watt_per_kelvin_to_the_exponent,
            exponent=emitter_law.emitter_design.exponent,
        )
        delivered_in_watt = math.copysign(min(abs(ideal_demand_in_watt), emitter_heat_in_watt), ideal_demand_in_watt)
        return EmitterExchange(
            return_temperature_in_celsius=supply_temperature_in_celsius
            - delivered_in_watt / heat_capacity_flow_in_watt_per_kelvin,
            thermal_power_delivered_in_watt=delivered_in_watt,
            shortfall_in_watt=max(0.0, ideal_demand_in_watt - emitter_heat_in_watt),
        )

    @staticmethod
    def emitter_supply_temperature_in_celsius(
        *, inlet_temperature_in_celsius: float, maximal_emitter_supply_temperature_in_celsius: float
    ) -> float:
        """Return the water temperature the emitters see after internal mixing, in °C.

        The circuit blends the hot inlet with water recirculated from the emitters' return, so the emitters never see
        more than their design supply plus the valve's margin. For example, a 50 °C inlet into a floor heating limited
        to 40 °C gives 40 °C; a 32 °C inlet gives 32 °C unchanged.

        Args:
            inlet_temperature_in_celsius: The water arriving from the buffer or generator, in °C.
            maximal_emitter_supply_temperature_in_celsius: The emitters' design supply plus the margin, in °C.

        Returns:
            The emitters' supply temperature, in °C.
        """
        return min(inlet_temperature_in_celsius, maximal_emitter_supply_temperature_in_celsius)

    @staticmethod
    def mass_flow_drawn_in_kg_per_second(
        *,
        inlet_temperature_in_celsius: float,
        effective_supply_temperature_in_celsius: float,
        return_temperature_in_celsius: float,
        emitter_mass_flow_in_kg_per_second: float,
    ) -> float:
        """Return the mass flow the emitter circuit draws from its hot end after internal mixing, in kg/s.

        The emitter circuit runs ``m_emitter`` at ``T_eff`` and returns ``T_ret``; only the drawn flow is taken from
        the buffer or generator at ``T_in``, and the rest recirculates. Both ends book the same heat by construction,
        ``m_drawn c (T_in - T_ret) = m_emitter c (T_eff - T_ret)``, so
        ``m_drawn = m_emitter (T_eff - T_ret) / (T_in - T_ret)``. For example, 50 °C in, 40 °C effective and 28 °C
        return give ``m_emitter * 12 / 22``, and zero heat at a capped supply draws nothing.

        Without mixing the whole emitter flow is drawn: the inlet is at or below the emitters' maximal supply, at or
        below the return (which would make the denominator zero or negative), or the return lies above the effective
        supply (the circuit cools). Those cases keep the circuit's behaviour before mixing existed.

        Args:
            inlet_temperature_in_celsius: The water arriving from the buffer or generator, in °C.
            effective_supply_temperature_in_celsius: The water entering the emitters, in °C.
            return_temperature_in_celsius: The water leaving the emitters, in °C.
            emitter_mass_flow_in_kg_per_second: The emitter circuit's flow, in kg/s, at least 0.

        Returns:
            The flow drawn from the hot end, in kg/s, between 0 and the emitter circuit's flow.
        """
        if (
            inlet_temperature_in_celsius <= effective_supply_temperature_in_celsius
            or inlet_temperature_in_celsius <= return_temperature_in_celsius
            or effective_supply_temperature_in_celsius < return_temperature_in_celsius
        ):
            return emitter_mass_flow_in_kg_per_second
        return emitter_mass_flow_in_kg_per_second * (
            effective_supply_temperature_in_celsius - return_temperature_in_celsius
        ) / (inlet_temperature_in_celsius - return_temperature_in_celsius)

    @staticmethod
    def get_cost_capex(
        config: HeatDistributionConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:
        """Returns investment cost, CO2 emissions and lifetime."""
        # consider costs of changing heat distribution system to floor heating
        if config.heating_system == HeatDistributionSystemType.FLOORHEATING:
            component_type = lt.ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING
        elif config.heating_system == HeatDistributionSystemType.RADIATOR:
            component_type = lt.ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR
        elif config.heating_system == HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR:
            component_type = lt.ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR
        else:
            raise ValueError(
                f"Unknown heating_system type {config.heating_system!r} in HeatDistributionConfig; "
                f"expected one of {list(HeatDistributionSystemType)}."
            )

        kpi_tag = KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM
        unit = lt.Units.SQUARE_METER
        size_of_energy_system = concrete(config.absolute_conditioned_floor_area_in_m2)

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

    def get_cost_opex(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        # pylint: disable=unused-argument
        """Calculate OPEX costs, consisting of maintenance costs for Heat Distribution System."""
        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=0,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=0,
            total_consumption_in_kwh=0,
            loadtype=lt.LoadTypes.ANY,
            kpi_tag=KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM,
        )

        return opex_cost_data_class

    def get_component_kpi_entries(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Return the heat distribution system's KPIs: its heat, its two temperature families and the emitter KPIs.

        The emitter family describes the water after the mixing valve: the mean, maximal and minimal flow temperature
        (``EffectiveSupplyTemperatureInCelsius``), return temperature and flow less return. The inlet family describes
        the hot end before the valve, what the buffer or generator delivers (``WaterTemperatureInlet``): the mean,
        maximal and minimal inlet temperature and inlet less return. The attribute comment above
        :attr:`MEAN_FLOW_TEMPERATURE_KPI` says why the emitter family keeps the old names. The emitter KPIs follow
        (:meth:`emitter_kpi_entries`).

        Args:
            all_outputs: Every output of the run, in the order of the result columns.
            postprocessing_results: The run's results, one column per output.

        Returns:
            The entries.
        """
        list_of_kpi_entries: List[KpiEntry] = []
        inlet_temperatures_in_celsius: pd.Series = pd.Series([])
        flow_temperatures_in_celsius: pd.Series = pd.Series([])
        return_temperatures_in_celsius: pd.Series = pd.Series([])
        emitter_shortfall_in_watt: pd.Series = pd.Series([])
        for index, output in enumerate(all_outputs):
            if output.component_name == self.component_name:
                if (
                    output.field_name == self.ThermalPowerDelivered
                    and output.load_type == lt.LoadTypes.HEATING
                    and output.unit == lt.Units.WATT
                ):
                    # take only output values for heating
                    thermal_output_power_values_in_watt = postprocessing_results.iloc[:, index].loc[
                        postprocessing_results.iloc[:, index] > 0.0
                    ]
                    # get energy from power
                    thermal_output_energy_in_kilowatt_hour = KpiHelperClass.compute_total_energy_from_power_timeseries(
                        power_timeseries_in_watt=thermal_output_power_values_in_watt,
                        time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                    )
                    list_of_kpi_entries.append(
                        KpiEntry(
                            name="Thermal output energy of heat distribution system",
                            unit="kWh",
                            value=thermal_output_energy_in_kilowatt_hour,
                            tag=KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM,
                            description=self.component_name,
                        )
                    )
                elif output.field_name == self.WaterTemperatureInlet:
                    inlet_temperatures_in_celsius = postprocessing_results.iloc[:, index]
                elif output.field_name == self.EffectiveSupplyTemperatureInCelsius:
                    flow_temperatures_in_celsius = postprocessing_results.iloc[:, index]
                elif output.field_name == self.WaterTemperatureOutput:
                    return_temperatures_in_celsius = postprocessing_results.iloc[:, index]
                elif output.field_name == self.EmitterShortfallInWatt:
                    emitter_shortfall_in_watt = postprocessing_results.iloc[:, index]

        # each row: the series, then the names of its mean, maximum and minimum, and their unit
        families: List[Tuple[pd.Series, Tuple[str, str, str], str]] = [
            (
                flow_temperatures_in_celsius,
                (self.MEAN_FLOW_TEMPERATURE_KPI, self.MAXIMAL_FLOW_TEMPERATURE_KPI, self.MINIMAL_FLOW_TEMPERATURE_KPI),
                "°C",
            ),
            (
                return_temperatures_in_celsius,
                (self.MEAN_RETURN_TEMPERATURE_KPI, self.MAXIMAL_RETURN_TEMPERATURE_KPI, self.MINIMAL_RETURN_TEMPERATURE_KPI),
                "°C",
            ),
            (
                flow_temperatures_in_celsius - return_temperatures_in_celsius,
                (
                    self.MEAN_FLOW_RETURN_DIFFERENCE_KPI,
                    self.MAXIMAL_FLOW_RETURN_DIFFERENCE_KPI,
                    self.MINIMAL_FLOW_RETURN_DIFFERENCE_KPI,
                ),
                "°C",
            ),
            (
                inlet_temperatures_in_celsius,
                (self.MEAN_INLET_TEMPERATURE_KPI, self.MAXIMAL_INLET_TEMPERATURE_KPI, self.MINIMAL_INLET_TEMPERATURE_KPI),
                "°C",
            ),
            (
                inlet_temperatures_in_celsius - return_temperatures_in_celsius,
                (
                    self.MEAN_INLET_RETURN_DIFFERENCE_KPI,
                    self.MAXIMAL_INLET_RETURN_DIFFERENCE_KPI,
                    self.MINIMAL_INLET_RETURN_DIFFERENCE_KPI,
                ),
                "K",
            ),
        ]
        for series, names, unit in families:
            values = KpiHelperClass.compute_mean_max_min_values(list_or_pandas_series=series)
            for name, value in zip(names, values):
                list_of_kpi_entries.append(
                    KpiEntry(
                        name=name,
                        unit=unit,
                        value=value,
                        tag=KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM,
                        description=self.component_name,
                    )
                )
        list_of_kpi_entries.extend(
            self.emitter_kpi_entries(
                all_outputs=all_outputs,
                postprocessing_results=postprocessing_results,
                supply_temperatures_in_celsius=inlet_temperatures_in_celsius,
                emitter_shortfall_in_watt=emitter_shortfall_in_watt,
            )
        )

        return list_of_kpi_entries

    def emitter_kpi_entries(
        self,
        *,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
        supply_temperatures_in_celsius: pd.Series,
        emitter_shortfall_in_watt: pd.Series,
    ) -> List[KpiEntry]:
        """Return the KPIs of how well the emitters and the supply met the building's need.

        Three entries: the hours of the heating season in which the circuit's supply was more than
        :attr:`SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN` below the heating curve's set supply
        (:meth:`hours_of_supply_below_the_curve`), a generator that did not reach the curve; and the hours and the
        energy in which the emitters at full flow gave less than the building's ideal heating demand
        (``EmitterShortfallInWatt``), emitters too small for their supply. The first is left out for a building
        without a heating curve. The first reads the inlet, before the mixing valve, not the emitters' capped supply:
        it judges whether the generator reached the curve (owner decision D1 of 2026-12-13). Emitters starved by the
        cap show in the shortfall, which is computed at the capped supply.

        Args:
            all_outputs: Every output of the run, in the order of the result columns.
            postprocessing_results: The run's results, one column per output.
            supply_temperatures_in_celsius: The circuit's inlet temperature per step, the hot end's, in °C.
            emitter_shortfall_in_watt: The emitters' shortfall per step, in W.

        Returns:
            The entries.
        """
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        entries: List[KpiEntry] = []
        building_label = self.component_id.building_label
        heating_season = HeatingCurveController.curve_column_of_building(
            all_outputs=all_outputs,
            postprocessing_results=postprocessing_results,
            field_name=HeatingCurveController.HeatingSeason,
            building_label=building_label,
        )
        if heating_season is not None:
            curve_supply_in_celsius = HeatingCurveController.curve_column_of_building(
                all_outputs=all_outputs,
                postprocessing_results=postprocessing_results,
                field_name=HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius,
                building_label=building_label,
            )
            entries.append(
                KpiEntry(
                    name=self.SUPPLY_BELOW_CURVE_HOURS_KPI,
                    unit="h",
                    value=self.hours_of_supply_below_the_curve(
                        supply_temperatures_in_celsius=supply_temperatures_in_celsius.to_numpy(),
                        curve_supply_temperatures_in_celsius=np.asarray(curve_supply_in_celsius),
                        is_heating_season=np.asarray(heating_season) > 0.5,
                        seconds_per_timestep=seconds_per_timestep,
                    ),
                    tag=KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM,
                    description=self.component_name,
                )
            )
        entries.append(
            KpiEntry(
                name=self.EMITTER_SHORTFALL_HOURS_KPI,
                unit="h",
                value=float((emitter_shortfall_in_watt > 0.0).sum() * seconds_per_timestep / 3600),
                tag=KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM,
                description=self.component_name,
            )
        )
        entries.append(
            KpiEntry(
                name=self.EMITTER_SHORTFALL_ENERGY_KPI,
                unit="kWh",
                value=KpiHelperClass.compute_total_energy_from_power_timeseries(
                    power_timeseries_in_watt=emitter_shortfall_in_watt,
                    time_resolution_in_seconds=seconds_per_timestep,
                ),
                tag=KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM,
                description=self.component_name,
            )
        )
        return entries

    @staticmethod
    def hours_of_supply_below_the_curve(
        *,
        supply_temperatures_in_celsius: np.ndarray,
        curve_supply_temperatures_in_celsius: np.ndarray,
        is_heating_season: np.ndarray,
        seconds_per_timestep: int,
    ) -> float:
        """Return the hours of the heating season in which a circuit's supply stayed well below the heating curve, in h.

        A step counts when it lies in the heating season and its supply is more than
        :attr:`SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN` below the curve's set supply: the generator did not reach the
        temperature the emitters need. For example, at 900 s steps a supply of 40 °C against a curve of 43 °C in four
        heating-season steps counts 1 h; 41.5 °C against 43 °C counts nothing, and so does any step outside the season.

        Args:
            supply_temperatures_in_celsius: The circuit's supply temperature per step, in °C.
            curve_supply_temperatures_in_celsius: The heating curve's set supply per step, in °C.
            is_heating_season: Whether each step lies in the heating season.
            seconds_per_timestep: The length of one step, in s.

        Returns:
            The hours, at least 0.
        """
        below_the_curve = supply_temperatures_in_celsius < (
            curve_supply_temperatures_in_celsius - HeatDistribution.SUPPLY_BELOW_CURVE_TOLERANCE_IN_KELVIN
        )
        return float(np.count_nonzero(below_the_curve & is_heating_season) * seconds_per_timestep / 3600)


@dataclass_json
@dataclass
class HeatDistributionControllerConfig(ConfigBase):
    """Configuration of the heat-distribution controller: the emitters of the water circuit and the load they serve.

    The controller switches the circuit's valve; what it contributes to the components around it at configuration
    time is the emitter type, the emitters' design point and rating, the water mass flow the circuit carries for them
    and whether the circuit may cool. The emitter and the cooling are the author's choices, the heating load and the
    room set temperature properties of the building, the design-supply class the generator's, and the design point
    and the rating sized from them, so :meth:`preset_building_derived` pins nothing.
    """

    MAIN_CLASS = "hisim.components.heat_distribution_system.HeatDistributionController"

    @staticmethod
    def emitter_design_load_for(
        *,
        heating_load_of_building_in_watt: float,
        set_heating_temperature_for_building_in_celsius: float,
        heating_system: HeatDistributionSystemType,
        emitter_design_supply_class: lt.DesignSupplyClass,
    ) -> float:
        """Return the rating at 20 °C of new emitters sized to their house, in W.

        An installer sizes new emitters to give the margin (:attr:`EmitterDesign.EMITTER_SIZING_MARGIN`) times the
        heating load at their design supply and return in the house's own room, the design point of their type and
        their generator's design-supply class (:meth:`EmitterDesign.for_type_and_class`). The rating is stated at the
        EN 442-2 room of 20 °C, so that heat is converted back to it (:meth:`EmitterDesign.rating_for_room_in_watt`):
        ``Q_n = 1.1 * L * (ΔT_lm,n(20 °C) / ΔT_lm,n(T_set)) ** n``. For example, floor heating 35/28 °C for a house
        of 6,030 W gives 6,633 W at 20 °C and 8,329 W at 22 °C, since a warmer room takes less heat from the same
        water (owner decision D3, amended 2026-12-08). Radiators at 55/45 °C under a heat pump in a 22 °C room need a
        larger rating at 20 °C than at 70/55 °C under a boiler, since their excess over the room is smaller.

        Args:
            heating_load_of_building_in_watt: The building's heating load on the design day, in W.
            set_heating_temperature_for_building_in_celsius: The room temperature the building is heated to, in °C.
            heating_system: The emitter type.
            emitter_design_supply_class: The design-supply class the emitters are designed for.

        Returns:
            The rating at the design point and 20 °C, in W.

        Raises:
            ValueError: If the room is not below the emitter's design return.
        """
        return EmitterDesign.for_type_and_class(heating_system, emitter_design_supply_class).rating_for_room_in_watt(
            rating_in_watt=heating_load_of_building_in_watt * EmitterDesign.EMITTER_SIZING_MARGIN,
            rated_room_temperature_in_celsius=set_heating_temperature_for_building_in_celsius,
            room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
        )

    #: Sizing law of the emitters' rating, :meth:`emitter_design_load_for` of this configuration's own heating load,
    #: room set temperature, emitter type and design-supply class: new emitters give the installer's margin times the
    #: load in the house's room at their design point, so a load written on the controller sizes the emitters.
    EMITTER_DESIGN_LOAD_LAW: ClassVar[SizingLaw] = law(
        lambda ctx, own: HeatDistributionControllerConfig.emitter_design_load_for(
            heating_load_of_building_in_watt=own.value_of("heating_load_of_building_in_watt"),
            set_heating_temperature_for_building_in_celsius=own.value_of("set_heating_temperature_for_building_in_celsius"),
            heating_system=own.value_of("heating_system"),
            emitter_design_supply_class=own.value_of("emitter_design_supply_class"),
        ),
        reads=(),
        fields=(
            "heating_load_of_building_in_watt",
            "set_heating_temperature_for_building_in_celsius",
            "heating_system",
            "emitter_design_supply_class",
        ),
        description=(
            f'{EmitterDesign.EMITTER_SIZING_MARGIN} * Self("heating_load_of_building_in_watt") * (ΔT_lm,n at '
            f'{EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS:g} °C / ΔT_lm,n at '
            'Self("set_heating_temperature_for_building_in_celsius")) ** n of Self("heating_system") at its design '
            'point under Self("emitter_design_supply_class")'
        ),
    )

    component_id: ComponentID
    #: Which emitter the water circuit feeds; an author choice, contributed onwards as a fact.
    heating_system: HeatDistributionSystemType = HeatDistributionSystemType.FLOORHEATING
    #: Which column of the design point table the emitters are designed for
    #: (:meth:`EmitterDesign.for_type_and_class`): left ``AUTO`` it is the design-supply class of the generator
    #: feeding the circuit, ``CONVENTIONAL`` for a boiler or district heating and ``LOW_TEMPERATURE`` for a heat pump,
    #: so radiators are 70/55 °C under a boiler and 55/45 °C under a heat pump (owner decisions D11 and D13 of
    #: 2026-12-10). A written class is taken as it is: emitters kept from an earlier generator keep its design point.
    emitter_design_supply_class: Sizable[lt.DesignSupplyClass] = sized_field(
        rule=Size.GENERATOR_DESIGN_SUPPLY_CLASS,
        value_type=lt.DesignSupplyClass,
        note="the design-supply class of the generator feeding the circuit; written for emitters kept from another one",
    )
    #: The building's heating load on the design day, in W, from which the emitters' rating is sized
    #: (:attr:`EMITTER_DESIGN_LOAD_LAW`); left ``AUTO`` it is the building's load. The heating curve and the generators
    #: do not read this field: they read the building's load themselves.
    heating_load_of_building_in_watt: Sizable[float] = sized_field(rule=Size.HEATING_LOAD_IN_WATT.rounded(2))
    #: The room temperature the building is heated to, in °C, the room the emitters are sized for
    #: (:attr:`EMITTER_DESIGN_LOAD_LAW`) and the design flow is sized in (:class:`HeatDistributionControllerInformation`);
    #: left ``AUTO`` it is the building's set temperature.
    set_heating_temperature_for_building_in_celsius: Sizable[float] = sized_field(
        rule=Size.SET_HEATING_TEMPERATURE_IN_CELSIUS
    )
    #: The emitters' rating at their design point, in W: the heat the radiators or the floor heating give a 20 °C room
    #: at their design supply and return temperatures (EN 442-2), those of their type and design-supply class. Left ``AUTO`` the emitters are new and
    #: sized to the house, to give :attr:`EmitterDesign.EMITTER_SIZING_MARGIN` times its heating load in its own room,
    #: as an installer sizes them (owner decisions D1 and D3 of 2026-11-03, amended 2026-11-07 and 2026-12-08). A
    #: written rating describes emitters that were sized for another load, such as radiators kept from before a
    #: renovation, and gets no margin on its size; the heating curve still applies the margin
    #: (:attr:`EmitterDesign.EMITTER_SIZING_MARGIN`).
    emitter_design_load_in_watt: Sizable[float] = sized_field(
        rule=EMITTER_DESIGN_LOAD_LAW,
        note=(
            "1.1 times heating_load_of_building_in_watt in the room at set_heating_temperature_for_building_in_celsius, "
            "stated at 20 °C: new emitters sized to the house with the installer's margin"
        ),
    )
    #: Whether the controller may open the valve for cooling on a negative theoretical demand of the building; an
    #: author choice, contributed onwards as a fact, so the distribution system refuses a cooling command when it is
    #: false. Off by default and in every preset (owner decision, 2026-10-27): cooling through the circuit needs a
    #: generator that can cool and emitters fit for it, and without them buffer water cooler than the room takes the
    #: room's heat into the buffer (in 2021 at 900 s, 18.3 kWh in the heat-pump and 25.0 kWh in the gas twin).
    cooling_enabled: bool = False

    @staticmethod
    def sizing_facts(config: "HeatDistributionControllerConfig", ctx: SizingContext) -> dict:
        """Return the facts the emitter circuit decides for the components around it: mass flow, emitters and cooling.

        The water mass flow is the one :class:`HeatDistributionControllerInformation` derives, the flow that carries
        the emitters' heat in the house's room at their design temperature difference. The design supply and return
        are the design point of the emitter type and the resolved design-supply class
        (:meth:`EmitterDesign.for_type_and_class`), so the heating curve and the distribution system rate the emitters
        at the same point without learning which generator feeds them. The emitter type, the emitters' rating and
        whether the circuit may cool are copied from the configuration.

        Args:
            config: This controller's configuration, fully resolved.
            ctx: The sizing context; unused, the configuration carries the rating itself.

        Returns:
            The six facts named in :attr:`SIZING_CONTRIBUTIONS`.
        """
        del ctx
        information = HeatDistributionControllerInformation(config=config)
        return {
            "water_mass_flow_rate_in_kg_per_second": information.water_mass_flow_rate_in_kg_per_second,
            "emitter_design_load_in_watt": information.emitter_design_load_in_watt,
            "heat_distribution_system_type": config.heating_system,
            "heat_distribution_cooling_enabled": config.cooling_enabled,
            "emitter_design_supply_temperature_in_celsius": information.emitter_design_supply_temperature_in_celsius,
            "emitter_design_return_temperature_in_celsius": information.emitter_design_return_temperature_in_celsius,
        }

    #: Sizing facts this config contributes: the water mass flow it derives via
    #: :class:`HeatDistributionControllerInformation`, the emitters' rating, the emitter type, whether the circuit
    #: may cool, and the emitters' design supply and return.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(
            facts=(
                "water_mass_flow_rate_in_kg_per_second",
                "emitter_design_load_in_watt",
                "heat_distribution_system_type",
                "heat_distribution_cooling_enabled",
                "emitter_design_supply_temperature_in_celsius",
                "emitter_design_return_temperature_in_celsius",
            ),
            compute=sizing_facts,
        ),
    )

    @preset
    @classmethod
    def preset_building_derived(cls, name: str) -> "HeatDistributionControllerConfig":
        """The one heat distribution controller, derived entirely from the building it serves.

        The heating load is a property of the building and the design-supply class the generator's, so the preset pins
        nothing but the author's choices: the emitter type, floor heating unless a one-line override in the file says
        radiators, and cooling, off.
        """
        return cls(component_id=ComponentID(name=name))


@unique
class HeatDistributionValveMode(str, Enum):
    """The mode of the heat-distribution valve: closed, open for heating, or open for cooling."""

    OFF = "off"
    HEATING = "heating"
    COOLING = "cooling"


class HeatDistributionControllerState(NamedTuple):
    """The whole memory of the heat-distribution controller: the mode of its valve and the state it publishes.

    :class:`HeatDistributionController` keeps nothing else between passes or steps
    (:class:`hisim.explicit_state_controller.ExplicitStateController`). For example, a valve opened for heating on a
    day outside the heating season holds ``valve_mode=HeatDistributionValveMode.HEATING`` and ``state=0``. Every
    unforced pass of a step decides from the state the step started with; a forced pass publishes the state of the last
    unforced pass again, and the next step starts from it.
    """

    #: The valve's mode: closed, open for heating or open for cooling.
    valve_mode: HeatDistributionValveMode
    #: The published ``State``: 1 heating, -1 cooling, 0 closed or open for heating outside the heating season.
    state: int


class HeatDistributionController(ExplicitStateController[HeatDistributionControllerState], cp.L1ControllerComponent):
    """L1 controller of the heat distribution: it opens the circuit's valve for heating or cooling, or closes it.

    The valve follows the building's theoretical demand (:meth:`next_valve_mode`): a closed valve opens for heating
    on a positive demand and, where the configuration enables cooling (``cooling_enabled``, off in every preset), for
    cooling on a negative one; an open valve closes when the demand is zero. A valve open for heating passes heat
    only in the heating season, which the heating curve
    (:class:`hisim.components.heating_curve.HeatingCurveController`) decides. The controller publishes ``State``:
    1 for heating, -1 for cooling, and 0 for a closed valve or for a valve open for heating outside the heating season.

    Behind a space-heating buffer, above the part-load threshold, the controller also sets the fraction of the step the
    circuit runs while it heats, its requested ratio (``RequestedPartLoadRatio``): the largest fraction that keeps the
    buffer's end temperature at or above the room's start-of-step temperature
    (:meth:`hisim.part_load.StartOfStepPartLoadRule.lowering_ratio`). Above the threshold the buffer is a start-of-step
    node: it is booked on its start temperature and does not see its own fall within the step, so a whole step of the
    building's demand could draw it far below the room. Without a buffer, at and below the threshold (where the buffer
    is an iterated mixed node that sees its own fall), and while it cools, the circuit runs the whole step.

    The controller keeps its whole memory in :class:`HeatDistributionControllerState` and leaves ``i_simulate``,
    ``i_save_state`` and ``i_restore_state`` to :class:`hisim.explicit_state_controller.ExplicitStateController`:
    :meth:`decide` sets the valve, :meth:`publish` writes ``State`` and the requested ratio. A forced pass holds the
    valve's state and still sets the requested ratio by the floor rule (:meth:`publish`).
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    TheoreticalThermalBuildingDemand = "TheoreticalThermalBuildingDemand"
    HeatingSeason = "HeatingSeason"
    #: The room's temperature at the start of the step, the floor the buffer may not end below.
    TemperatureIndoorAirAtStartOfStepInCelsius = "TemperatureIndoorAirAtStartOfStepInCelsius"
    #: The buffer's end-of-step temperature, and its end temperature without the distribution circuit.
    WaterTemperatureAtEndOfStepFromWaterStorageInCelsius = "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius"
    WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius"
    )
    #: The actual part-load ratio: the fraction of the step the circuit ran, as the heat distribution system reports it.
    ActualPartLoadRatio = "ActualPartLoadRatio"

    # Outputs
    State = "State"
    #: The requested part-load ratio: the fraction of the step the circuit is to run.
    RequestedPartLoadRatio = "RequestedPartLoadRatio"

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: HeatDistributionControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Construct the controller and declare its ports."""
        self.hsd_controller_config = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        # Inputs
        self.theoretical_thermal_building_demand_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TheoreticalThermalBuildingDemand,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            True,
        )
        self.heating_season_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HeatingSeason,
            lt.LoadTypes.ANY,
            lt.Units.BINARY,
            True,
        )
        self.room_temperature_at_start_of_step_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.TemperatureIndoorAirAtStartOfStepInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )
        self.part_load = StartOfStepPartLoadControl(
            self,
            end_temperature_input_name=self.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius,
            end_temperature_without_circuit_input_name=(
                self.WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius
            ),
            actual_ratio_input_name=self.ActualPartLoadRatio,
            requested_ratio_output_name=self.RequestedPartLoadRatio,
            device_description="the heat distribution system's circuit",
        )
        # Outputs
        self.state_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.State,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description=(
                "The valve: 1 open for heating, -1 open for cooling, 0 closed or open for heating outside the heating "
                "season."
            ),
            aggregation=lt.OutputAggregation.NONE,
        )

        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_heating_curve())
        self.add_default_connections(self.get_default_connections_from_simple_hot_water_storage())
        self.add_default_connections(self.get_default_connections_from_heat_distribution())

    def get_default_connections_from_building(
        self,
    ):
        """Get building default connections: the theoretical demand and the room's start-of-step temperature."""

        connections = []
        building_classname = Building.get_classname()
        connections.append(
            cp.ComponentConnection(
                HeatDistributionController.TheoreticalThermalBuildingDemand,
                building_classname,
                Building.TheoreticalThermalBuildingDemand,
            )
        )
        connections.append(
            cp.ComponentConnection(
                HeatDistributionController.TemperatureIndoorAirAtStartOfStepInCelsius,
                building_classname,
                Building.TemperatureIndoorAirAtStartOfStepInCelsius,
            )
        )
        return connections

    @staticmethod
    def get_default_connections_from_simple_hot_water_storage() -> List[cp.ComponentConnection]:
        """Return the connections of the buffer's end temperatures the circuit's fraction is set from.

        Returns:
            The two connections.
        """
        # imported here: the storage module imports this one
        storage_module = importlib.import_module("hisim.components.simple_water_storage")
        storage_class = getattr(storage_module, "SimpleHotWaterStorage")
        return [
            cp.ComponentConnection(
                HeatDistributionController.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius,
                storage_class.get_classname(),
                storage_class.WaterTemperatureAtEndOfStepInCelsius,
            ),
            cp.ComponentConnection(
                HeatDistributionController.WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius,
                storage_class.get_classname(),
                storage_class.WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius,
            ),
        ]

    @staticmethod
    def get_default_connections_from_heat_distribution() -> List[cp.ComponentConnection]:
        """Return the connection of the actual ratio, the fraction of the step the circuit reports it ran.

        Returns:
            The one connection.
        """
        return [
            cp.ComponentConnection(
                HeatDistributionController.ActualPartLoadRatio,
                HeatDistribution.get_classname(),
                HeatDistribution.ActualPartLoadRatio,
            )
        ]

    @staticmethod
    def get_default_connections_from_heating_curve() -> List[cp.ComponentConnection]:
        """Return the connection of the heating season from the heating curve.

        Returns:
            The one connection.
        """
        return [
            cp.ComponentConnection(
                HeatDistributionController.HeatingSeason,
                HeatingCurveController.get_classname(),
                HeatingCurveController.HeatingSeason,
            )
        ]

    def initial_state(self) -> HeatDistributionControllerState:
        """Return the state before the first step: a closed valve, publishing 0.

        Returns:
            The initial state.
        """
        return HeatDistributionControllerState(valve_mode=HeatDistributionValveMode.OFF, state=0)

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Doublecheck."""
        pass

    def write_to_report(self) -> List[str]:
        """Write important variables to report."""
        lines = []
        lines.append("Heat Distribution Controller")
        return lines

    def decide(
        self, *, timestep: int, stsv: cp.SingleTimeStepValues, state: HeatDistributionControllerState
    ) -> HeatDistributionControllerState:
        """Set the valve from the building's demand, starting from the step's start mode, and the state it publishes.

        The valve follows the demand alone (:meth:`next_valve_mode`); the heating season decides only the published
        state (:meth:`valve_state`): a valve open for heating outside the season publishes 0.

        Args:
            timestep: The step.
            stsv: The step's values, to read the inputs from.
            state: The state at the start of the step.

        Returns:
            The valve's new mode and the state it publishes.
        """
        theoretical_thermal_building_demand_in_watt = stsv.get_input_value(
            self.theoretical_thermal_building_demand_channel
        )
        is_heating_season = stsv.get_input_value(self.heating_season_channel) > 0.5
        valve_mode = self.next_valve_mode(
            state.valve_mode,
            theoretical_thermal_building_demand_in_watt,
            cooling_enabled=self.hsd_controller_config.cooling_enabled,
        )
        return HeatDistributionControllerState(
            valve_mode=valve_mode, state=self.valve_state(valve_mode, is_heating_season=is_heating_season)
        )

    def publish(self, *, stsv: cp.SingleTimeStepValues, state: HeatDistributionControllerState) -> None:
        """Write ``State`` and the requested ratio for the state's valve (:meth:`publish_fraction`).

        Heating: the largest fraction that keeps the buffer at or above the room's start-of-step temperature, from this
        pass's buffer temperatures, or the whole step without a store or at and below the part-load threshold. Cooling:
        the whole step. Shut: nothing.

        A forced pass publishes the state of the last unforced pass through this method too: the valve's state is held,
        and the fraction is still set by the floor rule from it. Why: the floor is a limit of the water, not a decision
        that could cycle, and with the other controllers frozen the rule settles in one pass. Holding the fraction the
        circuit last ran instead let a forced step drain the buffer far below the room.

        Args:
            stsv: The step's values.
            state: The state whose outputs are written.
        """
        stsv.set_output_value(self.state_channel, state.state)
        self.publish_fraction(stsv, state.state)

    def publish_fraction(self, stsv: cp.SingleTimeStepValues, state: int) -> None:
        """Publish the requested ratio, the fraction of the step the circuit is to run, for this pass's valve state.

        Heating (1): the largest fraction that keeps the buffer at or above the room's start-of-step temperature.
        Cooling (-1): the whole step, since a cooling circuit raises the buffer. Shut (0): nothing.

        Args:
            stsv: The step's values.
            state: The valve state: 1 heating, -1 cooling, 0 shut.
        """
        if state == -1:
            stsv.set_output_value(self.part_load.requested_ratio_channel, 1.0)
            return
        self.part_load.publish_lowering(
            stsv,
            device_runs=state == 1,
            floor_temperature_in_celsius=stsv.get_input_value(self.room_temperature_at_start_of_step_channel),
        )

    @staticmethod
    def next_valve_mode(
        mode: HeatDistributionValveMode, theoretical_thermal_building_demand_in_watt: float, *, cooling_enabled: bool
    ) -> HeatDistributionValveMode:
        """Return the valve's mode for this pass, from its mode, the building's theoretical demand and the cooling option.

        A closed valve opens for heating on a positive demand. On a negative demand it opens for cooling where cooling
        is enabled and stays closed where it is not. An open valve closes when the demand is exactly zero and
        otherwise stays in its mode. For example, a valve open for heating stays open on a demand of 300 W and closes
        on 0 W; a closed valve stays closed on -300 W unless cooling is enabled.

        Args:
            mode: The valve's mode before this pass.
            theoretical_thermal_building_demand_in_watt: The building's theoretical heating demand, in W; negative
                for a cooling demand.
            cooling_enabled: Whether the configuration lets the valve open for cooling.

        Returns:
            The valve's mode.

        Raises:
            ValueError: If the valve is open for cooling although cooling is not enabled.
        """
        match mode:
            case HeatDistributionValveMode.COOLING if not cooling_enabled:
                raise ValueError("The heat distribution valve is open for cooling, but cooling is not enabled.")
            case HeatDistributionValveMode.HEATING | HeatDistributionValveMode.COOLING:
                if theoretical_thermal_building_demand_in_watt == 0:
                    return HeatDistributionValveMode.OFF
                return mode
            case HeatDistributionValveMode.OFF:
                if theoretical_thermal_building_demand_in_watt > 0:
                    return HeatDistributionValveMode.HEATING
                if theoretical_thermal_building_demand_in_watt < 0 and cooling_enabled:
                    return HeatDistributionValveMode.COOLING
                return mode
            case _:
                assert_never(mode)

    @staticmethod
    def valve_state(mode: HeatDistributionValveMode, *, is_heating_season: bool) -> int:
        """Return the valve's published state: 1 for heating, -1 for cooling and 0 for no flow.

        A closed valve publishes 0, and so does a valve open for heating outside the heating season, which passes
        nothing.

        Args:
            mode: The valve's mode.
            is_heating_season: Whether the day is in the heating season.

        Returns:
            The state.
        """
        match mode:
            case HeatDistributionValveMode.HEATING:
                return 1 if is_heating_season else 0
            case HeatDistributionValveMode.COOLING:
                return -1
            case HeatDistributionValveMode.OFF:
                return 0
            case _:
                assert_never(mode)

    def get_cost_opex(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> cp.OpexCostDataClass:
        """Calculate OPEX costs, consisting of electricity costs and revenues."""
        opex_cost_data_class = cp.OpexCostDataClass.get_default_opex_cost_data_class()
        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(
        config: HeatDistributionControllerConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:  # pylint: disable=unused-argument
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


class HeatDistributionControllerInformation:
    """The emitter circuit's facts a setup passes to the components around it: the emitters and the mass flow."""

    def __init__(self, config: HeatDistributionControllerConfig) -> None:
        """Derive the emitters' type, design point and rating and the circuit's design mass flow from a resolved config.

        The design point is the one of the emitter type and the resolved design-supply class
        (:meth:`EmitterDesign.for_type_and_class`). The design flow carries the emitters' heat at their design supply
        and return in the house's own room (:meth:`EmitterDesign.rating_for_room_in_watt` of the rating at 20 °C), not
        the building's heating load, at the design point's temperature difference: oversized emitters have a larger
        flow than the house needs, and new emitters return at their design return in their room on the design day
        (owner decision of 2026-12-08). For example, floor heating sized to a 22 °C house of 6,030 W is rated 8,329 W
        at 20 °C and gives 6,633 W in its room, which 0.227 kg/s carries at the 7 K spread, as at 20 °C; radiators
        carry the same heat at 10 K under a heat pump and at 15 K under a boiler, so their flow is 1.5 times larger
        under the heat pump.

        Args:
            config: The heat-distribution controller's configuration, its emitter design load, design-supply class and
                room set temperature resolved.

        Raises:
            ValueError: If the room is not below the emitter's design return.
        """
        self.hds_controller_config: HeatDistributionControllerConfig = config
        self.heat_distribution_system_type: HeatDistributionSystemType = config.heating_system
        #: The emitters' rating at their design point, in W.
        self.emitter_design_load_in_watt: float = float(concrete(config.emitter_design_load_in_watt))
        emitter_design = EmitterDesign.for_type_and_class(config.heating_system, concrete(config.emitter_design_supply_class))
        #: The supply temperature of the emitters' design point, in °C.
        self.emitter_design_supply_temperature_in_celsius: float = emitter_design.maximal_supply_temperature_in_celsius
        #: The return temperature of the emitters' design point, in °C.
        self.emitter_design_return_temperature_in_celsius: float = emitter_design.maximal_return_temperature_in_celsius
        self.water_mass_flow_rate_in_kg_per_second: float = self.water_mass_flow_rate_for(
            heating_load_in_watt=emitter_design.rating_for_room_in_watt(
                rating_in_watt=self.emitter_design_load_in_watt,
                rated_room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
                room_temperature_in_celsius=float(concrete(config.set_heating_temperature_for_building_in_celsius)),
            ),
            emitter_design=emitter_design,
        )

    @staticmethod
    def water_mass_flow_rate_for(*, heating_load_in_watt: float, emitter_design: EmitterDesign) -> float:
        """Return the water mass flow that carries a heat at the emitter's design temperature lift, in kg/s.

        For example, 7000 W through a floor heating designed for 35/28 °C (7 K) needs 7000 / (4180 x 7) = 0.24 kg/s.

        Args:
            heating_load_in_watt: The heat to carry, in W: the emitters' heat in the house's room for the circuit's
                design flow.
            emitter_design: The design point of the emitter.

        Returns:
            The mass flow, in kg/s.
        """
        specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin = PhysicsConfig.get_properties_for_energy_carrier(
            energy_carrier=lt.LoadTypes.WATER
        ).specific_heat_capacity_in_joule_per_kg_per_kelvin
        return heating_load_in_watt / (
            specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin
            * (
                emitter_design.maximal_supply_temperature_in_celsius
                - emitter_design.maximal_return_temperature_in_celsius
            )
        )
