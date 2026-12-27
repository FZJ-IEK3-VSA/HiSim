"""The heat pump component: space heating and, optionally, domestic hot water from one machine.

The heat pump has two L1 controllers, one for domestic hot water
(:mod:`hisim.components.more_advanced_heat_pump.controller_dhw`) and one for space heating
(:mod:`hisim.components.more_advanced_heat_pump.controller_space_heating`); hot water has priority if both ask in one
time step. Water/water heat pumps are prepared for district heating as their source. The compressor's capacity,
heating COP and cooling EER come from closed-form laws (:mod:`hisim.components.more_advanced_heat_pump.carnot_cop`),
and an electric backup heating rod inside the machine adds the lift above the compressor's maximal outlet and, while the
space-heating controller releases it, the heat the compressor's capacity falls short of
(:mod:`hisim.components.more_advanced_heat_pump.backup_rod`).

This module holds :class:`MoreAdvancedHeatPumpHPLib`, its configuration :class:`MoreAdvancedHeatPumpHPLibConfig`, the
state it keeps between steps (:class:`MoreAdvancedHeatPumpHPLibState`) and the position of the hot-water storage in
the system (:class:`PositionHotWaterStorageInSystemSetup`).
"""

import math
from dataclasses import dataclass, field
from enum import Enum, unique
from functools import partial
from typing import Any, ClassVar, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from dataclasses_json import dataclass_json

from hisim import hydronics
from hisim.component import ComponentConnection, ComponentInput, ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod, RodAssistedHeating, RodHeatingCircuit
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CarnotEfficiencyCop, CompressorResult, HeatSourceType
from hisim.components.more_advanced_heat_pump.cycling import (
    CompressorControl,
    CompressorRunningTime,
    En14825Cycling,
    PartLoadRating,
    StartUpLossEnergyByMode,
    StartUpProfile,
)
from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost, DefrostAir, DefrostContribution, DefrostState, FrostConditions, operation_with_defrost
from hisim.components.more_advanced_heat_pump.heat_pump_operation import (
    HeatPumpEnergyTotals,
    HeatPumpModeTrack,
    HeatPumpOperation,
    HeatPumpRunTimers,
    HeatPumpStepConditions,
    HeatPumpSwitchCounters,
    SpaceHeatingPowerRange,
)
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopCalibration, StandardizedSeasonalCop
from hisim.config import (
    ComponentID,
    ConfigBase,
    ConfigurationRefusedError,
    DisplayConfig,
    FactContribution,
    Self,
    Sizable,
    Size,
    SizingContext,
    SizingLaw,
    concrete,
    law,
    preset,
    sized_field,
)
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.energy_port import EnergyPort, FluidLoop, LoopFluid, StatisticTag
from hisim.loadtypes import DesignSupplyClass, EnergyBalanceCarrier, EnergyRole, InandOutputType, LoadTypes, OutputAggregation, StatisticRole, Units
from hisim.part_load import PartLoadCommand
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pumps import ConstantFlowPump, PumpedWater, PumpOperatingPoint


@unique
class PositionHotWaterStorageInSystemSetup(str, Enum):
    """Set Postion of Hot Water Storage in system setup.

    Every member carries its own name as its value so that a serialized
    configuration spells the storage position out instead of encoding it as an
    integer. Only member identity is meaningful; no ordinal is used anywhere.

    PARALLEL:
    Hot Water Storage is parallel to heatpump and hds, massflow of heatpump and heat distribution system are independent of each other.
    Heatpump massflow is calculated in hp model, hds massflow is calculated in hds model.

    SERIES:
    Hot Water Storage in series to hp/hds, massflow of hds is an input and connected to hp, hot water storage is between output of hds and input of hp

    NO_STORAGE:
    No Hot Water Storage in system setup for space heating
    """

    PARALLEL = "PARALLEL"
    SERIES = "SERIES"
    NO_STORAGE = "NO_STORAGE"


@dataclass_json
@dataclass
class MoreAdvancedHeatPumpHPLibConfig(ConfigBase):
    """Configuration of the MoreAdvancedHeatPumpHPLib class.

    A heat pump serving space heating and, optionally, domestic hot water. The
    named default is :meth:`preset_air_water`, the pooled air/water unit. The
    two fields that depend on the house — the thermal output power and the
    heating reference temperature the capacity law is rated at — are sizable, so the
    preset leaves them ``AUTO`` and ``.resolve(ctx)`` copies the temperature from the
    weather's fact and sizes the power from the building's heating load, with a margin
    for defrosting on an air/water machine (:attr:`THERMAL_OUTPUT_POWER_LAW`). An
    author who knows the machine pins the fields instead::

        MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
            SizingContext(heating_load_in_watt=7780.75, heating_reference_temperature_in_celsius=-7.0)
        )

    Three more fields follow from the machine's own fields when left ``AUTO``: the compressor control from the source
    type (:meth:`compressor_control_of_group`), the minimum thermal output from the rated power and the compressor
    control (:meth:`minimum_thermal_output_power_in_watt_of`) and the nominal secondary flow from the rated power
    (:meth:`nominal_mass_flow_in_kg_per_second_of`). For the 7780.75 W design load at -7 °C / W52 above, the rated
    power is 8304.04 W (margin 1.0673), and the three are ``INVERTER``, 2076.01 W and 0.3973 kg/s.
    """

    MAIN_CLASS = "hisim.components.more_advanced_heat_pump.MoreAdvancedHeatPumpHPLib"

    #: The supply temperatures a heat pump is built for, contributed as the sizing fact
    #: ``generator_design_supply_class``: every heat pump, air-source, ground-source or hybrid, is ``LOW_TEMPERATURE``,
    #: so the radiators beside it are designed for 55/45 °C (owner decision D11 of 2026-12-10).
    DESIGN_SUPPLY_CLASS: ClassVar[DesignSupplyClass] = DesignSupplyClass.LOW_TEMPERATURE

    #: The minimum thermal output as a share of the rated thermal power, dimensionless, by compressor control. An
    #: inverter: 0.25, the low edge of the Bosch Compress 7000i AW range at A-7/W35 (installation manual 6721830633,
    #: 2021/02: AW 7 1.5 of 5.9 kW, AW 9 2.0 of 8.3 kW, AW 5 to AW 17 0.24 to 0.35); the Viessmann Vitocal 250-A
    #: (datasheet 2023-07, "Leistungsregelung") lies at 0.27 to 0.32 and the Vaillant aroTHERM plus VWL 75/6 at 0.43,
    #: nine of ten units between 0.24 and 0.43. Owner decision of 2026-11-26. An on/off machine: 1.0, it has no
    #: modulation range.
    MINIMUM_OUTPUT_SHARE_OF_RATED_POWER: ClassVar[Dict[CompressorControl, float]] = {
        CompressorControl.INVERTER: 0.25,
        CompressorControl.ON_OFF: 1.0,
    }

    #: The lift across the machine at its rated point, in K, which sizes the nominal secondary flow: the 5 K spread
    #: between the 30 °C inlet and the 35 °C outlet of the EN 14511 W35 rating condition ("Spreizung 5 K" in the
    #: Viessmann Vitocal 250-A datasheet, 2023-07).
    RATED_LIFT_IN_KELVIN: ClassVar[float] = 5.0

    @staticmethod
    def compressor_control_of_group(group_id: int) -> CompressorControl:
        """Return the compressor control a machine of a device group has by default.

        Air/water machines (group 1) are inverter units; brine/water (2), water/water (3) and the on/off groups
        (4 to 6) are on/off. For example, group 1 gives ``INVERTER`` and group 2 ``ON_OFF``.

        Args:
            group_id: The machine's device group, 1 to 6.

        Returns:
            The compressor control.

        Raises:
            ValueError: If the group is not 1 to 6.
        """
        return En14825Cycling.control_of_group(group_id)

    @staticmethod
    def minimum_thermal_output_power_in_watt_of(*, rated_thermal_power_in_watt: float, share_of_rated_power: float) -> float:
        """Return the lowest thermal power the compressor holds before it has to cycle, in W.

        The minimum output is a share of the rated thermal power, by compressor control
        (:attr:`MINIMUM_OUTPUT_SHARE_OF_RATED_POWER`): 0.25 for an inverter, 1.0 for an on/off machine. For example, a
        7780.75 W inverter machine holds down to 1945.19 W, an on/off one runs its whole 7780.75 W.

        Args:
            rated_thermal_power_in_watt: The machine's rated thermal power, in W.
            share_of_rated_power: The minimum output's share of the rated power, dimensionless, in (0, 1].

        Returns:
            The minimum thermal output, in W.

        Raises:
            ValueError: If the share is not in (0, 1] or the rated power is not finite and positive.
        """
        if not 0.0 < share_of_rated_power <= 1.0:
            raise ValueError(f"A minimum output's share of the rated power lies in (0, 1], got {share_of_rated_power!r}.")
        if not (math.isfinite(rated_thermal_power_in_watt) and rated_thermal_power_in_watt > 0.0):
            raise ValueError(f"A rated thermal power is a finite power above 0 W, got {rated_thermal_power_in_watt!r} W.")
        return share_of_rated_power * rated_thermal_power_in_watt

    @staticmethod
    def nominal_mass_flow_in_kg_per_second_of(rated_thermal_power_in_watt: float) -> float:
        """Return the secondary pump's nominal flow, the flow that carries the rated power over the rated lift, in kg/s.

        The flow is ``P_rated / (c * 5 K)`` (:attr:`RATED_LIFT_IN_KELVIN`), with water's specific heat. For example,
        7780.75 W gives 0.3723 kg/s.

        Args:
            rated_thermal_power_in_watt: The machine's rated thermal power, in W.

        Returns:
            The nominal flow, in kg/s.

        Raises:
            ValueError: If the rated power is not finite and positive.
        """
        if not (math.isfinite(rated_thermal_power_in_watt) and rated_thermal_power_in_watt > 0.0):
            raise ValueError(f"A rated thermal power is a finite power above 0 W, got {rated_thermal_power_in_watt!r} W.")
        return rated_thermal_power_in_watt / (hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * MoreAdvancedHeatPumpHPLibConfig.RATED_LIFT_IN_KELVIN)

    #: Sizing law of the rated thermal power: the building's heating load times
    #: :meth:`AirSourceDefrost.defrost_sizing_margin`, so the machine still covers the load while it defrosts.
    THERMAL_OUTPUT_POWER_LAW: ClassVar[SizingLaw] = law(
        lambda ctx, own: float(ctx.one("heating_load_in_watt")) * AirSourceDefrost.defrost_sizing_margin(
            group_id=own.value_of("group_id"),
            heating_reference_temperature_in_celsius=float(own.value_of("heating_reference_temperature_in_celsius")),
            flow_temperature_in_celsius=float(own.value_of("flow_temperature_in_celsius")),
        ),
        reads=(Size.HEATING_LOAD_IN_WATT,), fields=("group_id", "heating_reference_temperature_in_celsius", "flow_temperature_in_celsius"),
        description="building heating load times the defrost margin of an air/water machine at its rating point (1.0 for brine and water sources and from 5 °C on)",
    )

    #: Sizing law of the compressor control: :meth:`compressor_control_of_group` of the sibling ``group_id``.
    COMPRESSOR_CONTROL_LAW: ClassVar[SizingLaw] = law(
        lambda ctx, own: MoreAdvancedHeatPumpHPLibConfig.compressor_control_of_group(own.value_of("group_id")),
        reads=(),
        fields=("group_id",),
        description="INVERTER for group 1 (air/water) in group_id, ON_OFF for every other group",
    )

    #: Sizing law of the minimum thermal output: :meth:`minimum_thermal_output_power_in_watt_of` of the siblings.
    MINIMUM_THERMAL_OUTPUT_LAW: ClassVar[SizingLaw] = law(
        lambda ctx, own: MoreAdvancedHeatPumpHPLibConfig.minimum_thermal_output_power_in_watt_of(
            rated_thermal_power_in_watt=float(own.value_of("set_thermal_output_power_in_watt")),
            share_of_rated_power=MoreAdvancedHeatPumpHPLibConfig.MINIMUM_OUTPUT_SHARE_OF_RATED_POWER[
                CompressorControl(own.value_of("compressor_control"))
            ],
        ),
        reads=(),
        fields=("set_thermal_output_power_in_watt", "compressor_control"),
        description="set_thermal_output_power_in_watt times 0.25 for an INVERTER compressor_control, times 1.0 for an ON_OFF one",
    )

    #: Sizing law of the nominal secondary flow: :meth:`nominal_mass_flow_in_kg_per_second_of` of the rated power.
    NOMINAL_MASS_FLOW_LAW: ClassVar[SizingLaw] = law(
        lambda ctx, own: MoreAdvancedHeatPumpHPLibConfig.nominal_mass_flow_in_kg_per_second_of(float(own.value_of("set_thermal_output_power_in_watt"))),
        reads=(), fields=("set_thermal_output_power_in_watt",),
        description="set_thermal_output_power_in_watt / (4180 J/(kg K) * 5 K), the flow of the rated power at the rated lift",
    )

    component_id: ComponentID
    #: Legacy model name. ``"Generic"`` is the pooled machine; any manufacturer's name is refused by name,
    #: since the pooled laws replaced every named model's own curves.
    model: str = "Generic"
    #: Medium on the primary -- that is, the source -- side: air, brine or water. Together with
    #: ``group_id`` it says which kind of heat pump the parameters describe.
    fluid_primary_side: str = "air"
    #: Device group: 1, 2 and 3 regulated air/water, brine/water and water/water, 4, 5 and 6 the same sources on/off
    #: (hplib's database: group 4 is "Outdoor Air/Water"). Groups 1 and 4 frost and defrost.
    group_id: int = 1
    #: Outlet temperature the capacity law is rated at, on the secondary (sink) side, in °C.
    flow_temperature_in_celsius: float = field(default=52.0, metadata={"unit": Units.CELSIUS})
    #: The highest supply temperature the hot-water circuit delivers, °C; the compressor has its own outlet limit. A
    #: charge whose outlet would exceed it is throttled to it. 75 °C is the highest
    #: flow temperature air/water heat pumps on the market reach (propane (R290) units' datasheets state 70-75 °C),
    #: and it lies above the hot-water controller's switch-off point, its 60 °C upper set temperature plus the
    #: energy manager's 10 K surplus raise, so every charge can end.
    maximal_dhw_supply_temperature_in_celsius: float = field(default=75.0, metadata={"unit": Units.CELSIUS})
    #: Highest room set point treated as plausible, in °C: the space-heating supply must lie strictly above it so the
    #: compressor can lift the circuit above room temperature. 26 °C is the building's overheating threshold. A
    #: RenoVisor request may state a heating set point of 12 to 28 °C, so its two highest degrees lie above this bound.
    MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_LOWER_BOUND_IN_CELSIUS: ClassVar[float] = 26.0
    #: Highest physically plausible space-heating supply temperature, in °C: the configuration refuses values above it.
    MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_UPPER_BOUND_IN_CELSIUS: ClassVar[float] = 90.0
    #: The highest supply temperature the compressor gives the space-heating circuit, in °C. For a flow temperature
    #: above it the backup heating rod adds the lift up to its rated power, and what neither delivers is not delivered.
    #: The default 75 °C is the upper end of the 70 to 75 °C that datasheets of residential propane (R290) air/water
    #: units state; units with other refrigerants reach about 55 to 65 °C and need a lower value here. With a lower
    #: value the rod gives nearly all the heat of the hours above it, more than in a real house: the compressor heats
    #: the mixed buffer and not the radiators' colder return, so a buffer at the limit leaves it nothing to lift. It is
    #: independent of the hot-water limit (:attr:`maximal_dhw_supply_temperature_in_celsius`). Values up to 26 °C,
    #: the highest plausible room set point, and above 90 °C are refused.
    maximal_space_heating_supply_temperature_in_celsius: float = field(
        default=75.0,
        metadata={
            "unit": Units.CELSIUS,
            "exclusiveMinimum": MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_LOWER_BOUND_IN_CELSIUS,
            "maximum": MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_UPPER_BOUND_IN_CELSIUS,
        },
    )
    #: The unit's standardised SCOP as its datasheet states it (EN 14825, average climate) for the
    #: low- (W35) and medium-temperature (W55) application. Either, both or neither: a stated one
    #: calibrates the machine's COP to it (:class:`ScopCalibration`); unset keeps the Carnot-efficiency
    #: COP of the average Keymark unit of its source type (:class:`CarnotEfficiencyCop`).
    #: Air/water and brine/water only; above 1, at most 10, and W55 not above W35.
    standardized_scop_en14825_w35: Optional[float] = field(default=None, metadata={"unit": Units.ANY})
    standardized_scop_en14825_w55: Optional[float] = field(default=None, metadata={"unit": Units.ANY})
    #: Whether the machine is allowed to cycle, which is what makes the minimum running and
    #: idle times below take effect.
    cycling_mode: bool = True
    #: Shortest run once the machine switched on, in s, while :attr:`cycling_mode` is on. 0 means no
    #: minimum; a negative or non-finite time is refused when the heat pump is built. 600 s protects the
    #: compressor of an air/water inverter unit: it is the lowest minimum running time Daikin allows (Altherma 3 R F,
    #: installer reference guide, field setting [8-01], 5 to 95 min, "it is NOT allowed to set [8-01] to a value below
    #: 10 minutes"), Stiebel Eltron's "Mindestlaufzeit der Wärmepumpe von ca. 10 Minuten" (WPF 04-16 installation
    #: manual, https://assets.heizung-billiger.de/documents/sima_189.pdf) and the lower end of the 10 to 20 min the
    #: manufacturers recommend according to the Bundesverband Wärmepumpe (quoted by
    #: https://42watt.de/magazin/taktung-warmepumpe). It lies above what the compressor itself needs: 2 min for motor
    #: cooling and oil return (Danfoss) and about 6 min before a short run costs efficiency (EA Technology lab test,
    #: 2012, both quoted there). Owner decision of 2026-11-26.
    minimum_running_time_in_seconds: Optional[int] = 600
    #: Shortest pause once the machine switched off, in s, refused and read as the running time is. 600 s, the
    #: restart delay of an air/water inverter unit: longer than the 5 min minimum off time of Trane's residential units
    #: (https://www.trane.com/residential/en/resources/glossary/hvac-short-cycling/) and equal to the running time.
    #: Stiebel Eltron's 20 min default idle time (parameter STILLSTANDSZEIT, WPF 04-16 and WPW 10-22 Trend installation
    #: manuals) belongs to an on/off brine/water machine, not to this air/water default. Owner decision of 2026-11-26.
    minimum_idle_time_in_seconds: Optional[int] = 600
    #: How the compressor follows a load below its capacity: by its speed (``INVERTER``) or by switching on and off
    #: (``ON_OFF``). Sizable: left ``AUTO`` it follows the source type, inverter for air/water (group 1) and
    #: on/off for every other group (:meth:`compressor_control_of_group`).
    compressor_control: Sizable[CompressorControl] = sized_field(
        rule=COMPRESSOR_CONTROL_LAW,
        value_type=CompressorControl,
        note=(
            "air/water inverter, brine/water on/off: owner decision of 2026-10-21 (heat-pump model rework, decision 5); "
            "the residential air/water units of Bosch, Viessmann, Vaillant and Daikin are inverter units"
        ),
    )
    #: Lowest thermal power the compressor holds before it has to cycle, in W, a stated value or a share of the rated
    #: thermal power (:attr:`MINIMUM_OUTPUT_SHARE_OF_RATED_POWER`). Sizable: left ``AUTO`` it is 0.25 of
    #: ``set_thermal_output_power_in_watt`` for an inverter and the whole of it for an on/off machine.
    minimum_thermal_output_power_in_watt: Sizable[float] = sized_field(
        rule=MINIMUM_THERMAL_OUTPUT_LAW,
        unit=Units.WATT,
        note=(
            "0.25 of the rated power for an inverter: low edge of the Bosch Compress 7000i AW range at A-7/W35 "
            "(installation manual 6721830633, 2021/02), Viessmann Vitocal 250-A 0.27 to 0.32 (datasheet 2023-07), "
            "owner decision of 2026-11-26; 1.0 for an on/off machine, which has no modulation range"
        ),
    )
    #: Where the space-heating buffer vessel sits relative to the machine, which decides
    #: whether the secondary massflow is the machine's own or the distribution system's.
    position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup = (
        PositionHotWaterStorageInSystemSetup.PARALLEL
    )
    #: Whether the machine also heats domestic hot water, in which case it prioritises that
    #: demand over space heating.
    with_domestic_hot_water_preparation: bool = False
    #: Whether the brine circuit may cool the building passively, without running the
    #: compressor. Only meaningful for a brine/water machine.
    passive_cooling_with_brine: bool = False
    #: Electrical power the brine pump draws while it runs, for a machine with a primary circuit of its own: beside the
    #: running compressor, and alone in passive cooling.
    electrical_input_power_brine_pump_in_watt: Optional[float] = None
    #: The secondary pump's constant flow, in kg/s: the machine heats this flow in every arrangement and lifts it by
    #: as much as its outlet control needs. Sizable: left ``AUTO`` it carries the rated thermal power over the 5 K lift
    #: of the EN 14511 W35 rating (:meth:`nominal_mass_flow_in_kg_per_second_of`), 0.3723 kg/s for a machine rated 7780.75 W.
    massflow_nominal_secondary_side_in_kg_per_s: Sizable[float] = sized_field(
        rule=NOMINAL_MASS_FLOW_LAW,
        unit=Units.KG_PER_SEC,
        note=(
            "the rated power over water's specific heat times the 5 K spread of the EN 14511 W35 rating condition "
            "(30/35 °C; 'Spreizung 5 K', Viessmann Vitocal 250-A datasheet 2023-07); owner decision of 2026-11-26"
        ),
    )
    #: Specific heat capacity of the primary fluid, needed only where that fluid is not air.
    specific_heat_capacity_of_primary_fluid: Optional[float] = 0.0
    #: Outside temperature the machine is rated at, in °C. Sizable:
    #: left ``AUTO`` it is the building's own heating reference temperature, so the machine is
    #: rated at the same design condition the heating load was computed for.
    heating_reference_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS
    )
    #: Thermal output power the machine is sized to, in W.
    #: Sizable: left ``AUTO`` it is the building's heating load, larger by the defrost margin on an air/water machine
    #: (:attr:`THERMAL_OUTPUT_POWER_LAW`).
    set_thermal_output_power_in_watt: Sizable[float] = sized_field(
        rule=THERMAL_OUTPUT_POWER_LAW, unit=Units.WATT,
        note="AirSourceDefrost.integrated_capacity_factor, at the EN 14511-2 A2 humidity of 84 % and the ISO 2533 sea-level pressure of 101325 Pa",
    )
    #: Rated electrical power of the backup heating rod inside the machine (:class:`BackupHeatingRod`), in W; it
    #: heats at a COP of 1 where the compressor falls short. Sizable: left ``AUTO`` it is 9 kW, the element class of
    #: the residential indoor units, or the machine's rated thermal power where that is smaller. 0 is a machine
    #: without a rod.
    heating_rod_rated_electrical_power_in_watt: Sizable[float] = sized_field(
        rule=Self("set_thermal_output_power_in_watt").at_most(BackupHeatingRod.DEFAULT_LARGEST_RATED_ELECTRICAL_POWER_IN_WATT),
        unit=Units.WATT,
        note=(
            "9 kW element class of residential indoor units (Vaillant uniTOWER plus, Viessmann Vitocal 250-A, "
            "Daikin Altherma 3, Bosch Compress 7000i AW, Stiebel Eltron HPA-O/WPL 8.8 kW), at most the rated thermal "
            "power; spec roadmap/heat_pump_model_rework_spec.md decision 8"
        ),
    )

    def __post_init__(self) -> None:
        """Refuse a maximal space-heating supply temperature outside the physically plausible range.

        Raises:
            ValueError: If ``maximal_space_heating_supply_temperature_in_celsius`` is not finite, at or below the
                26 °C lower bound, or above 90 °C.
        """
        self.require_valid_maximal_space_heating_supply_temperature_in_celsius(
            self.maximal_space_heating_supply_temperature_in_celsius
        )

    @staticmethod
    def require_valid_maximal_space_heating_supply_temperature_in_celsius(
        maximal_space_heating_supply_temperature_in_celsius: float,
    ) -> float:
        """Return a finite maximal space-heating supply temperature in (26, 90] °C, refusing anything else.

        For example, 75.0 is accepted; 26.0, values below it, values above 90 °C, NaN and infinity are refused. Below
        the bound the compressor could not lift the circuit above a plausible room temperature, and above the upper
        bound the capacity and COP laws would extrapolate to temperatures no vapour-compression heat pump reaches.

        Args:
            maximal_space_heating_supply_temperature_in_celsius: The configured maximal space-heating supply
                temperature, in °C.

        Returns:
            The value, in °C, unchanged.

        Raises:
            ValueError: If the value is not finite, at or below the 26 °C lower bound, or above 90 °C.
        """
        lower_bound = MoreAdvancedHeatPumpHPLibConfig.MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_LOWER_BOUND_IN_CELSIUS
        upper_bound = MoreAdvancedHeatPumpHPLibConfig.MAXIMAL_SPACE_HEATING_SUPPLY_TEMPERATURE_UPPER_BOUND_IN_CELSIUS
        if not (
            math.isfinite(maximal_space_heating_supply_temperature_in_celsius)
            and lower_bound < maximal_space_heating_supply_temperature_in_celsius <= upper_bound
        ):
            raise ValueError(
                "The heat pump's maximal_space_heating_supply_temperature_in_celsius must be a finite temperature "
                f"above {lower_bound:g} °C and at most {upper_bound:g} °C, got "
                f"{maximal_space_heating_supply_temperature_in_celsius!r} °C."
            )
        return maximal_space_heating_supply_temperature_in_celsius

    @staticmethod
    def sizing_facts(config: "MoreAdvancedHeatPumpHPLibConfig", ctx: SizingContext) -> dict:
        """Contributes the machine's resolved thermal power and its design-supply class for the components around it.

        Runs after the heat pump itself resolved, so the value is the final concrete number
        whether it came from the law, from a preset constant or from an override. The buffer
        vessel beside the machine reads it to pick its volume, the same way it reads a
        boiler's power band. The design-supply class, :attr:`DESIGN_SUPPLY_CLASS`, is what the
        heat-distribution controller designs its emitters for.

        Args:
            config: this heat pump configuration, fully resolved.
            ctx: the sizing context; unused, the value is this config's own.

        Returns:
            dict: the two facts of the first contribution of :attr:`SIZING_CONTRIBUTIONS`.

        Raises:
            ValueError: If the power is not finite or is below 1 W
                (:meth:`MoreAdvancedHeatPumpHPLib.refuse_an_impossible_thermal_power`), so no buffer is sized from it.
        """
        del ctx
        return {
            "maximal_thermal_power_in_watt": MoreAdvancedHeatPumpHPLib.refuse_an_impossible_thermal_power(config),
            "generator_design_supply_class": MoreAdvancedHeatPumpHPLibConfig.DESIGN_SUPPLY_CLASS,
        }

    @staticmethod
    def minimum_time_facts(config: "MoreAdvancedHeatPumpHPLibConfig", ctx: SizingContext) -> dict:
        """Contribute the machine's minimum running and idle times for its space-heating controller, in s.

        The times are the machine's device protection (:attr:`minimum_running_time_in_seconds`,
        :attr:`minimum_idle_time_in_seconds`). A machine that does not cycle (``cycling_mode`` false) keeps no minimum
        and contributes 0 s for both. For example, the preset machine contributes 600 s and 600 s. The space-heating
        controller floors the run and the pause of the cycles it estimates above the part-load threshold at them.

        Args:
            config: This heat pump configuration, fully resolved.
            ctx: The sizing context; unused, the values are this config's own.

        Returns:
            The two facts named in :attr:`SIZING_CONTRIBUTIONS`, each in s or None where the cycling machine states
            none, which the heat pump refuses in its first step.
        """
        del ctx
        return {
            "minimum_running_time_in_seconds": config.minimum_running_time_in_seconds if config.cycling_mode else 0.0,
            "minimum_idle_time_in_seconds": config.minimum_idle_time_in_seconds if config.cycling_mode else 0.0,
        }

    @staticmethod
    def minimum_time_provenance(config: "MoreAdvancedHeatPumpHPLibConfig") -> Dict[str, Tuple[str, ...]]:
        """Names the fields of :meth:`minimum_time_facts`: a machine that does not cycle reads neither of its two times."""
        facts = ("minimum_running_time_in_seconds", "minimum_idle_time_in_seconds")
        return {fact: ("cycling_mode", fact) if config.cycling_mode else ("cycling_mode",) for fact in facts}

    #: Sizing facts this config contributes: its resolved thermal output power, under the name
    #: the heating-generator family shares, so a buffer vessel sizes from a heat pump exactly
    #: as it sizes from a boiler. With two generators in one scenario each is addressable as
    #: "<its name>.maximal_thermal_power_in_watt" and a consumer must say which one it means.
    #: Beside it the minimum running and idle times, which its space-heating controller reads, and its design-supply
    #: class, which the heat-distribution controller designs the emitters for.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution.with_provenance(
            {"maximal_thermal_power_in_watt": ("set_thermal_output_power_in_watt",), "generator_design_supply_class": ()}, compute=sizing_facts
        ),
        FactContribution(
            facts=("minimum_running_time_in_seconds", "minimum_idle_time_in_seconds"),
            compute=minimum_time_facts,
            provenance=minimum_time_provenance,
        ),
    )

    @preset
    @classmethod
    def preset_air_water(cls, name: str) -> "MoreAdvancedHeatPumpHPLibConfig":
        """The fleet's air/water heat pump, scaled to the building it heats.

        The field defaults are that machine: the pooled air/water unit
        (``model="Generic"``, ``group_id=1``), cycling with ten minutes of minimum running and
        idle time each, flowing at 52 °C into a buffer vessel parallel to it, and heating space
        only. What the preset does not fix is how large the machine is and what design condition
        it is rated at: ``set_thermal_output_power_in_watt`` and
        ``heating_reference_temperature_in_celsius`` stay ``AUTO`` so that the reference
        temperature is copied from the weather and the thermal power is sized from the building's
        heating load with the defrost margin, and
        ``heating_rod_rated_electrical_power_in_watt`` stays ``AUTO`` so that the backup rod is
        9 kW or the machine's thermal power, the smaller.
        The fields that follow from the machine's own stay ``AUTO`` as well: an inverter compressor
        (group 1), modulating down to a quarter of the rated power, at a nominal secondary flow
        that carries the rated power over a 5 K lift.

        The capacity law and its fit are in :class:`RelativeCapacityLaw` and ``scripts/fit_heat_pump_laws.py``.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            MoreAdvancedHeatPumpHPLibConfig: The preset configuration, power and reference
            temperature unsized.
        """
        return cls(component_id=ComponentID(name=name))


class MoreAdvancedHeatPumpHPLib(PhysicsComponent):
    """Simulate the heat pump.

    Outputs are heat pump efficiency (cop) as well as electrical (p_el) and
    thermal power (p_th), massflow (m_dot) and output temperature (t_out) for DHW and space heating.
    Model will switch between both states, but priority is on dhw.
    Relevant simulation parameters are loaded within the init for a
    specific or generic heat pump type.

    The machine is a compressor (:class:`CarnotCopHeatPump`: the sourced capacity law, the Carnot-efficiency COP) and a
    backup heating rod inside it (:class:`BackupHeatingRod`). The rod runs where the outlet the circuit needs
    without the energy manager's raise lies above the compressor's maximal outlet, and adds the lift beyond it at a COP
    of 1, up to its rated power (``heating_rod_rated_electrical_power_in_watt``), into the same circuit
    (:meth:`rod_assisted_heating`). In space heating it also adds what the compressor's capacity falls short of that
    outlet while the space-heating controller releases it (``BackupRodReleased``). Both L1 controllers send the raised
    outlet and the outlet they would hold without the raise on separate ports; the physics component never reads the
    energy manager's modifier. A raise above the compressor's limit is capped there, with the rod off for the raised part. The rod's electricity is the output
    ``ElectricalInputPowerHeatingRod`` with its own energy port and is part of ``ElectricalInputPowerTotalHeatpump``;
    ``ElectricalInputPowerSH`` and ``ElectricalInputPowerDHW`` are the compressor's.

    In space heating the machine controls its own outlet (:meth:`space_heating`): its secondary pump runs the nominal
    flow ``m`` (``massflow_nominal_secondary_side_in_kg_per_s``), and the compressor modulates its power so that the
    outlet reaches the set point its space-heating controller sends (``SetHeatingTemperatureSH``, the controller's
    target), ``P = max(m c (T_set - T_ret), P_min)``, down to its minimum output ``P_min``
    (``minimum_thermal_output_power_in_watt``) and up to its capacity at that outlet. Below the minimum output the
    buffer rises past the set point until the controller's hysteresis stops the machine, so it cycles only there. A
    machine that has just started delivers less while its refrigerant cycle warms up (:meth:`nominal_flow_operating_point`).

    A space-heating charge its space-heating controller commands runs the requested part-load ratio the controller
    sends (``RequestedPartLoadRatioSh``): 1, the whole step, at and below the part-load threshold, and above it the
    fraction of the step that ends the space-heating buffer at the controller's target. Below 1 the heat pump publishes
    the averaged flow at the outlet of its power and books ``P_th = m c (T_out - T_ret)`` from that flow; the
    compressor delivers it for as much of the step as it needs at an outlet no higher than its maximal one, and the rod
    only the heat the unraised outlet needs beyond that limit, or beyond the compressor's capacity while it is released
    (:meth:`BackupHeatingRod.heating`); the brine pump
    draws its rated power while the compressor runs (:class:`CompressorRunningTime`). A space-heating step the
    heat pump keeps running against its controller (its minimum running time) runs the whole step. It reports the actual
    ratio it ran with (``ActualPartLoadRatioSh``): the requested ratio, 1 for a step it keeps running on its own, 0 in
    any other mode.

    A cooling charge (``State_SH`` -1) runs the same requested part-load ratio: the space-heating controller's
    lowering rule ends the buffer at its cooling target, so a coarse step cools only for that share of it. The machine
    publishes the averaged flow at its guarded outlet and books the heat that flow carries, the compressor's
    electricity at hplib's EER and the brine pump's electricity for that share. The machine cools no water below the
    condensation floor the controller sends (``CoolingSupplyTemperatureFloorInCelsius``), and a return already below
    it gets no lift, so a cooling step cannot heat; where hplib would supply colder water the machine delivers less
    cooling at the floor temperature. A cooling step at ratio 0 runs nothing and is idle, as a space-heating step at
    ratio 0 is (:meth:`published_mode`). Passive brine cooling runs the same ratio and the same floor. Above the
    part-load threshold a hot-water charge that leaves part of the step free is followed by the requested cooling in the
    rest of it. Such a step is published as hot water (``OnOffStateHeatpump`` 2, no ``TimeOnCooling``), and its cooling
    is read from ``ActualPartLoadRatioSh``, ``ThermalPowerDrawnForCooling`` and ``ElectricalInputPowerForCooling``.

    A hot-water charge its hot-water controller commands runs the requested part-load ratio that controller sends
    (``RequestedPartLoadRatioDhw``) the same way, through the same law (:meth:`rod_assisted_heating`): 1 at and below
    the part-load threshold, and above it the fraction of the step that ends the cylinder at the controller's charge
    end. Below 1 the heat pump publishes the averaged flow ``r m`` at the full-load (capped) outlet, books the heat that
    flow carries and the compressor's electricity for it, ``r`` times the full-load electricity at that operating
    point. Above the threshold the COP of a step that warms the cylinder is not the one of that single outlet but follows
    the cylinder from its start to its end temperature (:meth:`ScopCalibration.cop_while_the_tank_warms`).
    It reports the actual ratio (``ActualPartLoadRatioDhw``): the requested ratio, 1 for a hot-water step it
    keeps running on its own (its minimum running time), 0 in any other mode (:meth:`hot_water_actual_ratio`).

    The heat pump keeps two tracks of its mode and run timers. The control track is the mode its controllers command
    after its minimum running and idle times, and the timers of that mode; only the control track decides what the
    machine does (:meth:`on_off_after_minimum_times`, the start-up ramp). The published track counts what the machine
    ran (:meth:`published_mode`): a space-heating step at an actual ratio of 0 runs nothing and is an off step there, so
    ``OnOffStateHeatpump`` is 0, ``TimeOff`` grows and ``TimeOnHeating`` restarts. The control track stays in space
    heating through such a step, so a ratio-0 step neither starts the minimum idle time nor ends the minimum running
    time. At and below the part-load threshold the ratio is 1 whenever the heat pump heats, and both tracks are the same.

    A start of the compressor costs heat and electricity (:class:`StartUpProfile`). The heat rises over some minutes,
    while the compressor draws its commanded power from the first second, and at least its hold power for the first 60 s.
    The electricity beyond that of the heat is the start-up loss. It is part of the electricity of the step's mode
    (``ElectricalInputPowerSH``, ``ElectricalInputPowerDHW`` or ``ElectricalInputPowerForCooling``), so the energy
    manager, the meter, the SPF and the per-mode KPIs all see it, and it leaves as the same power on
    ``StartUpLossPowerInWatt``, so the device's energy balance closes without the electricity becoming heat in a
    circuit. ``ElectricalInputPowerStartUpLoss`` repeats it for information, without a port. It never lifts the
    compressor above its full load in the mode (:meth:`full_load_electrical_power_of_mode_in_watt`), and a stop ends it:
    nothing is carried into the next run. The rating applies EN 14825's Cdh below the machine's minimum output; the
    simulation applies no degradation coefficient at all, because its cycles are explicit. A mode entry without the
    compressor, passive cooling through the brine, costs nothing.

    How far a start has come follows from the control track's timers: the time the machine has heated, or cooled, before
    the step, 0 where the step counts as a start (:meth:`starts_from_standstill`). A step that runs for a part of its time
    counts there as a whole step, as it does in ``TimeOnHeating``. Heating and cooling have a timer each,
    so a machine that turns its cycle round starts up again, although ``CounterOnOff`` counts starts from off only.
    A step longer than the part-load threshold that charges hot water and then cools is one run: the hot water carries
    its start-up, and neither its cooling nor a heating step after it starts up again.

    Starts and running time: at and below the part-load threshold the heat pump counts a start whenever it runs after
    an off step (``CounterOnOff``, ``CounterSwitchToSH``), and a step it heats in is a step of running time. Above the
    threshold a step is longer than a cycle: a space-heating step whose delivered mean power lies at or above the
    minimum output is continuous running, and one below it cycles on the buffer's hysteresis band. Its space-heating
    controller estimates those starts and commands them (``CompressorStartsInStep``); the heat pump adds them to both
    counters (:meth:`switch_counters`) and does not count space heating resumed after a ratio-0 step as a start of its
    own. A hot-water charge that follows a cycling step finds the compressor standing still with the probability of that
    step's idle share, 1 less its running share (:class:`CompressorRunningTime`): the heat pump adds up these shares and
    counts a start in ``CounterOnOff`` whenever they reach a whole number. For example, eight charges after steps with an
    idle share of 0.25 add two starts. Space heating within two hours after hot water gives no share
    (:attr:`LONGEST_PAUSE_OF_A_HOT_WATER_CHARGE_IN_SECONDS`): the heat pump takes it for the pause of a charge, which
    goes on as soon as space heating asks for no more heat, so the compressor runs through. The starts KPIs read
    ``CounterOnOff`` (:meth:`heat_pump_starts`, :meth:`space_heating_starts`), and the heating-time KPI counts such a
    step at its running share (:meth:`CompressorRunningTime.heating_time_in_hours`). The heat pump publishes its
    minimum thermal output (``ThermalPowerAtMinimumLoadSpaceHeatingInWatt``) for its controller's estimate.

    Every step the heat pump also publishes what its compressor would draw for space heating at full load and at its
    minimum thermal power, at the space-heating buffer's start-of-step temperature
    (:meth:`space_heating_power_range_in_watt`): signals for its space-heating controller and the energy manager's PV
    mode, which do not move within a step. The backup heating rod is not part of them.
    """

    cost_relevance = CostRelevance.PRICED

    #: The names of the backup heating rod's two KPIs, space heating and hot water together
    #: (:meth:`get_component_kpi_entries`); RenoVisor's result reads them.
    HEATING_ROD_ELECTRICITY_KPI: ClassVar[str] = "Electrical input energy of the backup heating rod"
    HEATING_ROD_SHARE_OF_HEAT_KPI: ClassVar[str] = "Share of the heat pump's heat from the backup heating rod"
    #: The name of the KPI of the compressor starts' extra electricity over the run (:class:`StartUpProfile`),
    #: in kWh (:meth:`get_component_kpi_entries`); the electricity totals, the per-mode electricity and the SPF
    #: include it.
    START_UP_LOSS_ENERGY_KPI: ClassVar[str] = "Start-up loss energy of the heat pump"

    #: The names of the defrost KPIs (:meth:`get_component_kpi_entries`). A fine-step run counts defrost events, a
    #: coarse-step run the hours its averaged reverse cycle ran.
    DEFROST_HEAT_KPI: ClassVar[str] = "Defrost heat drawn from the water circuit"
    DEFROST_SHARE_OF_HEAT_KPI: ClassVar[str] = "Share of the heat pump's heat drawn for defrost"
    NUMBER_OF_DEFROSTS_KPI: ClassVar[str] = "Number of defrosts"
    DEFROST_TIME_KPI: ClassVar[str] = "Defrost operating time"

    # Inputs
    OnOffSwitchSH = "OnOffSwitchSH"  # 1 = on space heating,  0 = 0ff , -1 = cooling
    OnOffSwitchDHW = "OnOffSwitchDHW"  # 2 = on DHW , 0 = 0ff
    #: The source temperature on the primary side, in °C: the hourly outdoor air for an air source, the brine or water
    #: loop's temperature otherwise.
    TemperatureInputPrimary = "TemperatureInputPrimary"  # °C
    TemperatureInputSecondarySH = "TemperatureInputSecondarySH"  # °C
    TemperatureInputSecondaryDHW = "TemperatureInputSecondaryDHW"  # °C
    #: The space-heating loop's flow returning to the machine, in kg/s: its own flow, passed back by the buffer.
    ReturningMassFlowSH = "ReturningMassFlowSH"
    #: The hot-water loop's flow returning to the machine, in kg/s: its own flow, passed back by the tank.
    ReturningMassFlowDHW = "ReturningMassFlowDHW"
    #: The hot-water supply temperature the hot-water controller aims at: the hot-water supply never exceeds it.
    SupplyTemperatureSetForDHWInCelsius = "SupplyTemperatureSetForDHWInCelsius"
    #: The hot-water supply temperature the same controller would aim at without the energy manager's raise, in °C.
    SupplyTemperatureSetWithoutRaiseInCelsius = "SupplyTemperatureSetWithoutRaiseInCelsius"
    #: The outdoor air temperature the ambient-side laws read, in °C: the hourly outdoor air, as the defrost reads.
    TemperatureAmbient = "TemperatureAmbient"  # °C
    #: The instantaneous outside air temperature the air-source machine's defrost reads, in °C.
    TemperatureOutsideInCelsius = "TemperatureOutsideInCelsius"
    #: The outdoor relative humidity the air-source machine's defrost reads, in %.
    RelativeHumidityOutsideInPercent = "RelativeHumidityOutsideInPercent"
    #: The station pressure the humidity ratio of the outdoor air is computed at, in Pa.
    PressureOutsideInPascal = "PressureOutsideInPascal"
    #: The space-heating set point, in °C: the outlet the machine holds while it heats the building, its space-heating
    #: controller's target.
    SetHeatingTemperatureSH = "SetHeatingTemperatureSH"
    #: The lowest temperature the machine may supply while cooling, in °C: its L1 controller's condensation floor.
    CoolingSupplyTemperatureFloorInCelsius = "CoolingSupplyTemperatureFloorInCelsius"
    #: Binary L1 signal (0 or 1) releasing the backup rod on a sustained capacity shortfall below unraised switch-on.
    BackupRodReleased = "BackupRodReleased"
    #: The space-heating set point the same controller would hold without the energy manager's raise, in °C.
    SetHeatingTemperatureWithoutRaiseInCelsius = "SetHeatingTemperatureWithoutRaiseInCelsius"
    #: The requested part-load ratio: the fraction of the step the space-heating controller commands a space-heating
    #: charge to run.
    RequestedPartLoadRatioSh = "RequestedPartLoadRatioSh"
    #: The space-heating buffer's temperature at the start of the step, a committed value no pass of the step moves.
    #: The heat pump publishes its space-heating electricity at full and at minimum load at it.
    SpaceHeatingStorageTemperatureAtStartOfStepInCelsius = "SpaceHeatingStorageTemperatureAtStartOfStepInCelsius"
    #: The hot-water tank's charge-control temperature at the start and at the end of the step, in °C. Steps long enough for
    #: part load need both: the machine's COP then follows the water that its coil warms. In a layered tank this is not the
    #: temperature at the sensor, which stays put for most of a charge and then jumps.
    DHWStorageTemperatureAtStartOfStepInCelsius = "DHWStorageTemperatureAtStartOfStepInCelsius"
    DHWStorageTemperatureAtEndOfStepInCelsius = "DHWStorageTemperatureAtEndOfStepInCelsius"
    #: The compressor starts the space-heating controller estimates for this step above the part-load threshold, which
    #: the heat pump adds to its start counters.
    CompressorStartsInStep = "CompressorStartsInStep"
    #: The requested part-load ratio of a hot-water charge: the fraction of the step the hot-water controller commands
    #: it to run.
    RequestedPartLoadRatioDhw = "RequestedPartLoadRatioDhw"

    # Outputs
    #: The actual part-load ratio: the fraction of the step the space-heating charge ran, reported back to the
    #: space-heating controller.
    ActualPartLoadRatioSh = "ActualPartLoadRatioSh"
    #: The actual part-load ratio of the hot-water charge: the fraction of the step it ran, reported back to the
    #: hot-water controller.
    ActualPartLoadRatioDhw = "ActualPartLoadRatioDhw"
    #: The compressor's space-heating electricity at full load, from the step's start temperatures, in W.
    ElectricalPowerAtFullLoadSpaceHeatingInWatt = "ElectricalPowerAtFullLoadSpaceHeatingInWatt"
    #: The compressor's space-heating electricity at its minimum thermal power, from the step's start temperatures,
    #: in W.
    ElectricalPowerAtMinimumLoadSpaceHeatingInWatt = "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt"
    #: The compressor's minimum thermal output, in W: the power below which the machine cycles.
    ThermalPowerAtMinimumLoadSpaceHeatingInWatt = "ThermalPowerAtMinimumLoadSpaceHeatingInWatt"
    #: The highest hot-water supply the heat pump reaches for a raised set temperature in this step, in °C: its
    #: compressor's maximal outlet, at most ``maximal_dhw_supply_temperature_in_celsius``.
    MaximalOutletTemperatureForDHWInCelsius = "MaximalOutletTemperatureForDHWInCelsius"
    #: The configured maximal space-heating supply temperature, in °C: a constant signal for the space-heating
    #: controller, which caps a raised buffer target and switch-off point there.
    MaximalSpaceHeatingSupplyTemperatureInCelsius = "MaximalSpaceHeatingSupplyTemperatureInCelsius"

    ThermalOutputPowerSH = "ThermalOutputPowerSH"  # W
    ThermalOutputPowerDHW = "ThermalOutputPowerDHW"  # W
    ThermalOutputPowerTotal = "ThermalOutputPowerTotalHeatpump"  # W
    ElectricalInputPowerSH = "ElectricalInputPowerSH"  # W
    ElectricalInputPowerForCooling = "ElectricalInputPowerForCooling"  # W
    ElectricalInputPowerDHW = "ElectricalInputPowerDHW"  # W
    ElectricalInputPowerTotal = "ElectricalInputPowerTotalHeatpump"  # W
    #: The brine or well pump's electricity, the part of the total that is neither SH, DHW nor cooling (W).
    ElectricalInputPowerBrinePump = "ElectricalInputPowerBrinePump"
    #: The cooling part of ElectricalInputPowerBrinePump, in W, >= 0; unported, it marks the cooling share for the Sankey.
    ElectricalPowerBrinePumpForCoolingInWatt = "ElectricalPowerBrinePumpForCoolingInWatt"
    #: The backup heating rod's electricity, in space heating or hot water, part of the total (W).
    ElectricalInputPowerHeatingRod = "ElectricalInputPowerHeatingRod"
    #: The extra electricity the compressor's starts draw in this step, part of the total (W).
    ElectricalInputPowerStartUpLoss = "ElectricalInputPowerStartUpLoss"
    #: That same electricity as heat lost to the outdoors, because it never becomes heat in a circuit (W).
    StartUpLossPowerInWatt = "StartUpLossPowerInWatt"
    #: The cooling part of StartUpLossPowerInWatt, in W, >= 0; unported, it marks the cooling share for the Sankey.
    StartUpLossPowerForCoolingInWatt = "StartUpLossPowerForCoolingInWatt"
    COP = "COP"  # -
    EER = "EER"  # -
    HeatPumpOnOffState = "OnOffStateHeatpump"
    TemperatureInputSH = "TemperatureInputSH"  # °C
    TemperatureInputDHW = "TemperatureInputDHW"  # °C
    TemperatureOutputSH = "TemperatureOutputSH"  # °C
    TemperatureOutputDHW = "TemperatureOutputDHW"  # °C
    MassFlowOutputSH = "MassFlowOutputSH"  # kg/s
    MassFlowOutputDHW = "MassFlowOutputDHW"  # kg/s
    TimeOnHeating = "TimeOnHeating"  # s
    TimeOnCooling = "TimeOnCooling"  # s
    TimeOff = "TimeOff"  # s
    ThermalEnergyTotal = "ThermalEnergyTotal"  # Wh
    ThermalEnergySH = "ThermalEnergySH"  # Wh
    ThermalEnergyDHW = "ThermalEnergyDHW"  # Wh
    ElectricalEnergyTotal = "ElectricalEnergyTotal"  # Wh
    ElectricalEnergySH = "ElectricalEnergySH"  # Wh
    ElectricalEnergyDHW = "ElectricalEnergyDHW"  # Wh
    #: The heat taken from the source minus the electricity, signed (W); the balance books its three parts below.
    ThermalPowerFromEnvironment = "ThermalPowerInputFromEnvironment"  # W
    #: The heat taken from the source while heating, >= 0 (W).
    HeatFromAmbientInWatt = "HeatFromAmbientInWatt"
    #: The heat rejected to the source while cooling, the drawn heat plus the electricity, >= 0 (W).
    HeatToAmbientInWatt = "HeatToAmbientInWatt"
    #: The electricity beyond the heat delivered while heating at a COP below 1, >= 0 (W).
    ElectricityLostInWatt = "ElectricityLostInWatt"
    #: The space-heating part of ThermalOutputPowerSH, its positive part: heat delivered to the circuit (W).
    ThermalPowerDeliveredForSpaceHeating = "ThermalPowerDeliveredForSpaceHeating"
    #: The cooling part of ThermalOutputPowerSH, its negative part turned positive: heat drawn from the circuit (W).
    ThermalPowerDrawnForCooling = "ThermalPowerDrawnForCooling"
    CumulativeThermalEnergyTotal = "CumulativeThermalEnergyTotal"  # Wh
    CumulativeThermalEnergySH = "CumulativeThermalEnergySH"  # Wh
    CumulativeThermalEnergyDHW = "CumulativeThermalEnergyDHW"  # Wh
    CumulativeElectricalEnergyTotal = "CumulativeElectricalEnergyTotal"  # Wh
    CumulativeElectricalEnergySH = "CumulativeElectricalEnergySH"  # Wh
    CumulativeElectricalEnergyDHW = "CumulativeElectricalEnergyDHW"  # Wh
    MassflowPrimarySide = "MassflowPrimarySide"  # kg/s --- used for Water/water HP
    BrineTemperaturePrimaryIn = "BrineTemperaturePrimaryIn"  # °C
    BrineTemperaturePrimaryOut = "BrineTemperaturePrimaryOut"  # °C
    CounterSwitchToSH = "CounterSwitchToSH"  # Counter of switching to SH != onOff Switch!
    CounterSwitchToDHW = "CounterSwitchToDHW"  # Counter of switching to DHW != onOff Switch!
    CounterOnOff = "CounterOnOff"  # Counter of starting the hp
    DeltaTHeatpumpSecondarySide = (
        "DeltaTHeatpumpSecondarySide"  # Temperature difference between input and output of HP secondary side
    )
    DeltaTHeatpumpPrimarySide = "DeltaTHeatpumpPrimarySide"
    #: Heat the reverse cycle takes out of the water circuit for defrosting, in W, 0 or more. A signal: the circuit's
    #: water carries the heat through the loop's ports, so this output declares no energy port of its own.
    DefrostHeatFromCircuitInWatt = "DefrostHeatFromCircuitInWatt"
    #: Number of reverse-cycle defrost events started so far, dimensionless, at fine steps; 0 at coarse steps.
    DefrostEvents = "DefrostEvents"
    #: Time the machine has spent defrosting so far, in s: the events' time at fine steps, the defrost time fraction's
    #: time at coarse steps.
    DefrostTimeInSeconds = "DefrostTimeInSeconds"
    #: Heat the reverse cycle rejects outdoors to melt the ice, in W, 0 or more.
    DefrostHeatToAmbientInWatt = "DefrostHeatToAmbientInWatt"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: MoreAdvancedHeatPumpHPLibConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ):
        """Loads the parameters of the specified heat pump.

        Raises:
            ValueError: If the set thermal output power is not a finite power of at least 1 W
                (:meth:`refuse_an_impossible_thermal_power`), if the nominal secondary mass flow is not a finite flow
                above 0 kg/s, or if the minimum thermal output is negative or not finite.
        """

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        MoreAdvancedHeatPumpHPLibConfig.require_valid_maximal_space_heating_supply_temperature_in_celsius(
            config.maximal_space_heating_supply_temperature_in_celsius
        )
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        #: The last space-heating power range computed, with the source, ambient and start-of-step store temperatures
        #: in °C it was computed at. A memo of a pure computation: the temperatures stay the same through the passes
        #: of a step, so the range is computed once per step (:meth:`space_heating_power_range_in_watt`).
        self.space_heating_power_range_memo: Optional[Tuple[Tuple[float, float, float], SpaceHeatingPowerRange]] = None

        self.group_id = config.group_id
        self.compressor_control = PartLoadRating.of_config(config).compressor_control

        self.cycling_mode = config.cycling_mode

        self.with_domestic_hot_water_preparation = config.with_domestic_hot_water_preparation

        self.passive_cooling_with_brine = config.passive_cooling_with_brine

        # An unset brine pump power means the machine has no brine pump of its own, so it draws nothing.
        self.electrical_input_power_brine_pump_in_watt: float = config.electrical_input_power_brine_pump_in_watt or 0.0

        self.position_hot_water_storage_in_system = config.position_hot_water_storage_in_system

        self.m_dot_ref = float(concrete(config.massflow_nominal_secondary_side_in_kg_per_s))

        # Every arrangement heats the nominal flow, so a flow of 0 would leave the machine without a circuit and a
        # negative one would only fail at the first step (NegativeMassFlowError); both are refused here, where the
        # field that is wrong can still be named.
        if not (math.isfinite(self.m_dot_ref) and self.m_dot_ref > 0.0):
            raise ValueError(
                "The heat pump's massflow_nominal_secondary_side_in_kg_per_s must be a finite mass flow above 0 kg/s, "
                f"got {self.m_dot_ref!r} kg/s: the water pump circulates this flow through the secondary side."
            )
        #: The secondary side's pump: a constant pump at the nominal flow, in every arrangement.
        self.secondary_pump = ConstantFlowPump(design_mass_flow_in_kg_per_second=self.m_dot_ref)

        self.fluid_primary_side = config.fluid_primary_side

        self.specific_heat_capacity_of_primary_fluid = config.specific_heat_capacity_of_primary_fluid

        # A negative or non-finite minimum time would silently mean no minimum (or never switching), so it is
        # refused here, where the field that is wrong can still be named.
        for field_name, seconds in (
            ("minimum_running_time_in_seconds", config.minimum_running_time_in_seconds),
            ("minimum_idle_time_in_seconds", config.minimum_idle_time_in_seconds),
        ):
            if seconds is not None and not (math.isfinite(seconds) and seconds >= 0):
                raise ValueError(
                    f"The heat pump's {field_name} must be a finite time of at least 0 s, got {seconds!r} s: 0 means "
                    "no minimum, and a negative time would silently mean no minimum as well."
                )
        self.minimum_running_time_in_seconds = config.minimum_running_time_in_seconds
        self.minimum_idle_time_in_seconds = config.minimum_idle_time_in_seconds

        self.minimum_thermal_output_power_in_watt = float(concrete(config.minimum_thermal_output_power_in_watt))
        if not (math.isfinite(self.minimum_thermal_output_power_in_watt) and self.minimum_thermal_output_power_in_watt >= 0.0):
            raise ValueError(
                "The heat pump's minimum_thermal_output_power_in_watt must be a finite power of at least 0 W, got "
                f"{self.minimum_thermal_output_power_in_watt!r} W: it is the lowest power the compressor holds."
            )
        # Component has states
        self.state = MoreAdvancedHeatPumpHPLibState(
            time_on_heating=0,
            time_off=0,
            time_on_cooling=0,
            on_off_previous=0,
            published_time_on_heating=0,
            published_time_on_cooling=0,
            published_time_off=0,
            published_on_off_previous=0,
            cumulative_thermal_energy_tot_in_watt_hour=0,
            cumulative_thermal_energy_space_heating_in_watt_hour=0,
            cumulative_thermal_energy_dhw_in_watt_hour=0,
            cumulative_electrical_energy_tot_in_watt_hour=0,
            cumulative_electrical_energy_space_heating_in_watt_hour=0,
            cumulative_electrical_energy_dhw_in_watt_hour=0,
            counter_switch_space_heating=0,
            counter_switch_dhw=0,
            counter_onoff=0,
            delta_t_secondary_side=5.0,
            delta_t_primary_side=0,
        )
        self.previous_state = self.state.self_copy()

        # The compressor's laws: the capacity law relative to this machine's rating point, the Carnot-efficiency COP
        # and the Carnot-efficiency EER. A configuration that names a manufacturer's model is refused by name: the
        # pooled laws replaced every model's own curves, so only its datasheet SCOPs still describe that machine.
        self.heatpump = self.compressor_of(
            model=config.model,
            group_id=self.group_id,
            heating_reference_temperature_in_celsius=float(concrete(config.heating_reference_temperature_in_celsius)),
            flow_temperature_in_celsius=float(config.flow_temperature_in_celsius),
            rated_thermal_power_in_watt=float(self.refuse_an_impossible_thermal_power(config)),
            nominal_mass_flow_in_kg_per_second=self.m_dot_ref,
        )
        #: Whether this machine has an outdoor evaporator that frosts. Brine and water sources never defrost.
        self.defrosts: bool = self.heatpump.source_type is HeatSourceType.AIR
        #: The frost and defrost laws of a machine of this rated power, built once and called in every step of an
        #: air-source machine.
        self.defrost_model = AirSourceDefrost.for_rated_thermal_power(self.heatpump.rated_thermal_power_in_watt)
        #: The outdoor air of the last step whose frost conditions were computed, and those conditions: every pass of
        #: a step reads the same weather, so the psychrometrics run once per step.
        self.frost_conditions_memo_key: Tuple[float, float, float] = (math.nan, math.nan, math.nan)
        self.frost_conditions_memo: FrostConditions = FrostConditions(0.0, 0.0, 0.0)
        self.scop_calibration = self.calibration_of(config, self.heatpump)
        #: The backup heating rod inside the machine, which covers the compressor's shortfall at a COP of 1.
        self.backup_heating_rod = BackupHeatingRod(
            rated_electrical_power_in_watt=float(concrete(config.heating_rod_rated_electrical_power_in_watt))
        )

        # protect erros for Water/Water Heatpumps
        if self.group_id in (1, 4):
            if self.fluid_primary_side.lower() != "air":
                raise KeyError("HP modell does not fit to heat source in config!")
            if self.passive_cooling_with_brine:
                raise KeyError("HP modell with air as heat source does not support passive cooling with brine!")
            if self.electrical_input_power_brine_pump_in_watt != 0.0:
                raise KeyError("HP modell with air as heat source does not support electrical input power for brine pump!")

        if self.group_id in (2, 5):
            if self.fluid_primary_side.lower() != "brine":
                raise KeyError("HP modell does not fit to heat source in config!")
            if self.specific_heat_capacity_of_primary_fluid == 0:
                raise KeyError(
                    "HP modell with brine/water as heat source need config parameter specific_heat_capacity_of_primary_fluid! "
                    "--> connection with information class of heat source"
                )
            if self.electrical_input_power_brine_pump_in_watt == 0.0:
                raise KeyError(
                    "HP modell with brine/water as heat source need config parameter electrical_input_power_brine_pump_in_watt!"
                )

        if self.group_id in (3, 6):
            if self.fluid_primary_side.lower() != "water":
                raise KeyError("HP modell does not fit to heat source in config!")

            if self.electrical_input_power_brine_pump_in_watt == 0.0 :
                raise KeyError(
                    "HP modell with brine/water as heat source need config parameter electrical_input_power_brine_pump_in_watt!"
                )

        # Define component inputs
        self.on_off_switch_space_heating: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.OnOffSwitchSH,
            load_type=LoadTypes.ANY,
            unit=Units.ANY,
            mandatory=False,
        )

        self.space_heating_part_load_command = PartLoadCommand(
            self,
            requested_ratio_input_name=self.RequestedPartLoadRatioSh,
            actual_ratio_output_name=self.ActualPartLoadRatioSh,
            device_description="the heat pump's space-heating charge",
            mandatory=False,
        )

        # What the compressor can draw for space heating in this step, signals for its controller and the energy
        # manager. No energy port: they say what the machine would draw, not what it draws.
        self.space_heating_storage_start_temperature_channel: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            mandatory=False,
        )
        self.electrical_power_at_full_load_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricalPowerAtFullLoadSpaceHeatingInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "The space-heating electricity the heat pump's compressor would draw at full load in this step, in W, "
                "zero or positive: the compressor's share of a whole space-heating step at the machine's operating point at "
                "the nominal lift, at the step's source and ambient temperatures and the space-heating buffer's "
                "start-of-step temperature, so no pass of the step moves it. The backup heating rod is not part of it. "
                "A signal for the space-heating controller and the energy manager, not a draw."
            ),
        )
        self.maximal_space_heating_supply_temperature_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.MaximalSpaceHeatingSupplyTemperatureInCelsius,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            output_description=(
                "The configured maximal space-heating supply temperature, in °C: the compressor stops there and the "
                "backup rod covers a real unraised shortfall above it (below it only while BackupRodReleased is 1). "
                "A constant signal for the space-heating "
                "controller, which caps a raised buffer target and switch-off point there."
            ),
        )
        self.electrical_power_at_minimum_load_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricalPowerAtMinimumLoadSpaceHeatingInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "The space-heating electricity the heat pump's compressor would draw at its minimum thermal power "
                "(minimum_thermal_output_power_in_watt) in this step, in W, zero or positive: that power over the "
                "compressor's full-load COP, at the temperatures of ElectricalPowerAtFullLoadSpaceHeatingInWatt. The "
                "backup heating rod is not part of it. A signal for the energy manager, not a draw."
            ),
        )
        self.thermal_power_at_minimum_load_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalPowerAtMinimumLoadSpaceHeatingInWatt,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                "The compressor's minimum thermal output (minimum_thermal_output_power_in_watt), in W, zero or "
                "positive: below it the machine cycles. A signal for the space-heating controller's cycle estimate, not "
                "a heat flow."
            ),
        )
        # The starts the space-heating controller estimates above the part-load threshold, a command it adds to its
        # counters. Optional: a heat pump without that controller wired counts only its own starts.
        self.compressor_starts_channel: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.CompressorStartsInStep,
            load_type=LoadTypes.ANY,
            unit=Units.ANY,
            mandatory=False,
        )

        self.t_in_primary: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.TemperatureInputPrimary,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            mandatory=True,
        )

        # The machine's water loops (complete Sankey spec §5.1): the space heat, and in cooling mode the heat drawn
        # back, is what the space-heating loop carries, the hot-water heat what the hot-water loop carries. The
        # flow is authoritative, so the machine pumps and supplies both (D2 of the hydronic coupling spec). It cools
        # through its space-heating loop whenever its controller asks for cooling (-1); it never cools the tank.
        self.space_heating_loop = FluidLoop(
            "space_heating",
            carrier=EnergyBalanceCarrier.SPACE_HEATING_HEAT,
            fluid=LoopFluid.WATER,
            supplies=True,
            may_cool=True,
            pumps=True,
        )
        self.hot_water_loop = FluidLoop(
            "dhw",
            carrier=EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT,
            fluid=LoopFluid.WATER,
            supplies=True,
            may_cool=False,
            pumps=True,
        )
        self.t_in_secondary_space_heating: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.TemperatureInputSecondarySH,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            mandatory=False,
            fluid_loop=self.space_heating_loop.temperature_in,
        )
        # The flows returning to the machine: it pumps both loops, so it reads them for the loop's book only.
        self.mass_flow_input_space_heating: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.ReturningMassFlowSH,
            load_type=LoadTypes.WARM_WATER,
            unit=Units.KG_PER_SEC,
            mandatory=False,
            fluid_loop=self.space_heating_loop.flow_in,
        )

        self.t_amb: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.TemperatureAmbient,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            mandatory=True,
        )
        # The weather publishes its instantaneous air temperature, relative humidity and station pressure for every
        # data source; together they give the humidity ratio the air-source defrost model needs. Brine and water
        # sources never defrost, so these inputs are optional for them.
        self.temperature_outside_channel: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.TemperatureOutsideInCelsius,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            mandatory=self.defrosts,
        )
        self.relative_humidity_outside_channel: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.RelativeHumidityOutsideInPercent,
            load_type=LoadTypes.HUMIDITY,
            unit=Units.PERCENT,
            mandatory=self.defrosts,
        )
        self.pressure_outside_channel: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.PressureOutsideInPascal,
            load_type=LoadTypes.PRESSURE,
            unit=Units.PASCAL,
            mandatory=self.defrosts,
        )

        if self.with_domestic_hot_water_preparation:
            self.on_off_switch_dhw: ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.OnOffSwitchDHW,
                load_type=LoadTypes.ANY,
                unit=Units.ANY,
                mandatory=True,
            )

            self.t_in_secondary_dhw: ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.TemperatureInputSecondaryDHW,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                mandatory=True,
                fluid_loop=self.hot_water_loop.temperature_in,
            )
            self.mass_flow_input_dhw: ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.ReturningMassFlowDHW,
                load_type=LoadTypes.WARM_WATER,
                unit=Units.KG_PER_SEC,
                mandatory=False,
                fluid_loop=self.hot_water_loop.flow_in,
            )
            # Mandatory in long steps, where the COP follows the tank: unwired, it would silently be taken at one temperature.
            self.t_in_secondary_dhw_start_channel: ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.DHWStorageTemperatureAtStartOfStepInCelsius,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                mandatory=self.my_simulation_parameters.runs_part_load(),
            )
            self.t_in_secondary_dhw_end_channel: ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.DHWStorageTemperatureAtEndOfStepInCelsius,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                mandatory=self.my_simulation_parameters.runs_part_load(),
            )

            self.supply_temperature_set_for_dhw_in_celsius_channel: ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.SupplyTemperatureSetForDHWInCelsius,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                mandatory=True,
            )

            # The same controller publishes what it would ask for without the raise, which bounds the backup rod.
            # Mandatory, like the raised set temperature: unwired, it would read 0 °C and silently switch the rod off.
            self.supply_temperature_set_without_raise_in_celsius_channel: ComponentInput = self.add_input(
                object_name=self.component_name,
                field_name=self.SupplyTemperatureSetWithoutRaiseInCelsius,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                mandatory=True,
            )

            self.hot_water_part_load_command = PartLoadCommand(
                self,
                requested_ratio_input_name=self.RequestedPartLoadRatioDhw,
                actual_ratio_output_name=self.ActualPartLoadRatioDhw,
                device_description="the heat pump's hot-water charge",
            )

        # The outlet its space-heating controller tells the machine to hold, in every arrangement.
        self.set_temperature_hp_space_heating: ComponentInput = self.add_input(
            self.component_name, self.SetHeatingTemperatureSH, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        # The dew-point floor is an L1 signal: the heating curve owns the condensation limit, the space-heating
        # controller forwards it, and physics only clamps its cooling outlet at the value it is sent. Mandatory, so a
        # heat pump without it is refused instead of cooling below the floor.
        self.cooling_supply_temperature_floor_channel: ComponentInput = self.add_input(
            self.component_name, self.CoolingSupplyTemperatureFloorInCelsius, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        # The L1 signal releasing the backup rod on a sustained shortfall below the unraised switch-on point. Mandatory:
        # unwired, it would read 0 and the rod would silently never cover a capacity shortfall.
        self.backup_rod_released_channel: ComponentInput = self.add_input(
            self.component_name, self.BackupRodReleased, LoadTypes.ANY, Units.BINARY, True
        )

        # The same controller's set point without the energy manager's raise, which bounds the backup rod. Mandatory,
        # like the raised set point: unwired, it would read 0 °C and silently switch the rod off.
        self.set_temperature_without_raise_hp_space_heating: ComponentInput = self.add_input(
            self.component_name, self.SetHeatingTemperatureWithoutRaiseInCelsius, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )

        # Define component outputs
        self.p_th_space_heating: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.ThermalOutputPowerSH, load_type=LoadTypes.HEATING, unit=Units.WATT,
            output_description="Thermal output power for space heating in W",
        )

        self.p_el_space_heating: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.ElectricalInputPowerSH, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description="Electricity of the compressor for space heating in W, with the loss of its starts (StartUpProfile).",
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY),
        )

        self.p_el_cooling: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.ElectricalInputPowerForCooling, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description="Electricity of the compressor for active cooling in W, with the loss of its starts (StartUpProfile).",
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, cooling_only=True),
        )
        self.p_el_brine_pump: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.ElectricalInputPowerBrinePump, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description=(
                "Electricity of the brine or well pump of a ground- or water-source heat pump in W, part of "
                "ElectricalInputPowerTotalHeatpump; zero for an air-source heat pump."
            ),
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, cooling_share_output=self.ElectricalPowerBrinePumpForCoolingInWatt),
        )
        self.p_el_brine_pump_for_cooling: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.ElectricalPowerBrinePumpForCoolingInWatt, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description=(
                f"The cooling part of {self.ElectricalInputPowerBrinePump}, in W, >= 0: the brine pump's electricity "
                "while it cools, else 0. Unported: the shared brine-pump port already books it in the balance "
                "and the meter, and this output only gives the cooling-subsystem Sankey its cooling electricity."
            ),
        )

        self.p_el_heating_rod: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.ElectricalInputPowerHeatingRod, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description=(
                "Electricity of the backup heating rod inside the heat pump in W, also its heat (COP 1): it adds the "
                "heat the compressor cannot deliver, in space heating or hot water; part of "
                "ElectricalInputPowerTotalHeatpump, not of ElectricalInputPowerSH or ElectricalInputPowerDHW."
            ),
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY),
        )

        self.p_el_start_up_loss: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.ElectricalInputPowerStartUpLoss, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description="Electricity of the compressor's starts that becomes no heat, in W; the totals include it. The loss port is StartUpLossPowerInWatt.",
        )

        self.start_up_loss: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.StartUpLossPowerInWatt, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description=(
                "Electricity of the compressor's starts that leaves the machine as heat lost to the outdoors in W, "
                ">= 0: exactly ElectricalInputPowerStartUpLoss, which the per-mode electricity already carries in. The "
                "energy balance books it as a loss beside the loss of a step whose COP falls below 1, "
                "ElectricityLostInWatt."
            ),
            energy_port=EnergyPort(EnergyRole.LOSS, EnergyBalanceCarrier.ELECTRICITY, cooling_share_output=self.StartUpLossPowerForCoolingInWatt),
        )
        self.start_up_loss_for_cooling: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.StartUpLossPowerForCoolingInWatt, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
            output_description=(
                f"The cooling part of {self.StartUpLossPowerInWatt}, in W, >= 0: the start-up loss electricity booked "
                "on ElectricalInputPowerForCooling in the step, else 0. Unported: StartUpLossPowerInWatt already books "
                "it as a loss in the balance, and this output only gives the cooling-subsystem Sankey its cooling loss."
            ),
        )

        self.cop: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.COP, load_type=LoadTypes.ANY, unit=Units.ANY,
            output_description=(
                "COP of heating: the heat delivered over the electricity of the compressor and the backup heating rod; "
                "0 while not heating. A steady-state COP: it excludes the start-up loss that ElectricalInputPowerSH "
                "and ElectricalInputPowerDHW carry (ElectricalInputPowerStartUpLoss)."
            ),
        )
        self.eer: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.EER, load_type=LoadTypes.ANY, unit=Units.ANY, output_description="EER"
        )

        self.heatpump_state: ComponentOutput = self.add_output(
            object_name=self.component_name, field_name=self.HeatPumpOnOffState, load_type=LoadTypes.ANY, unit=Units.ANY,
            output_description="Mode of the step: 1 space heating, 2 hot water (a long step may also cool), -1 cooling, 0 off", aggregation=OutputAggregation.NONE,
        )

        self.t_in_space_heating: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.TemperatureInputSH,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            output_description="Temperature Input SH in °C",
        )

        self.t_out_space_heating: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.TemperatureOutputSH,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.CELSIUS,
            output_description="Temperature Output SH in °C",
            fluid_loop=self.space_heating_loop.temperature_out,
        )

        self.m_dot_space_heating: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.MassFlowOutputSH,
            load_type=LoadTypes.WARM_WATER,
            unit=Units.KG_PER_SEC,
            output_description="Mass flow output",
            fluid_loop=self.space_heating_loop.flow_out,
        )

        self.time_on_heating: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.TimeOnHeating,
            load_type=LoadTypes.TIME,
            unit=Units.SECONDS,
            output_description="Time turned on for heating",
            aggregation=OutputAggregation.NONE,
        )

        self.time_on_cooling: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.TimeOnCooling,
            load_type=LoadTypes.TIME,
            unit=Units.SECONDS,
            output_description="Time turned on for cooling in steps without hot water",
            aggregation=OutputAggregation.NONE,
        )

        self.time_off: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.TimeOff,
            load_type=LoadTypes.TIME,
            unit=Units.SECONDS,
            output_description="Time turned off",
            aggregation=OutputAggregation.NONE,
        )

        self.thermal_power_from_environment: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalPowerFromEnvironment,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                "Heat taken from the source minus the electricity that becomes heat in W, signed: negative while "
                "cooling and at a coefficient of performance below 1, and the net of both in a long step that charges "
                "hot water and cools. The start-up loss electricity is not part of "
                "it, because it becomes no heat. The energy balance books its parts "
                f"{self.HeatFromAmbientInWatt}, {self.HeatToAmbientInWatt} and {self.ElectricityLostInWatt}. The heat a "
                f"reverse-cycle defrost draws from the water and rejects outdoors is booked on {self.DefrostHeatToAmbientInWatt} "
                "and added back here, so this is the exchange of the heating share alone."
            ),
        )
        # The source is the machine's source while it heats and its sink while it cools; the energy balance links the
        # one to the "ambient heat source" boundary node and the other to "ambient heat sink" (owner decision Q-M of
        # roadmap/complete_energy_sankeys_spec.md, the cooling-rejection-node bead).
        self.heat_from_ambient: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HeatFromAmbientInWatt,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                f"Heat the machine takes from its source in W, >= 0: {self.ThermalPowerFromEnvironment} where it is "
                "positive in a step that does not cool, the hot-water charge's part of it in a step that also cools, else 0."
            ),
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        self.heat_to_ambient: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HeatToAmbientInWatt,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                f"Heat the machine rejects to its source while it cools in W, >= 0: {self.ThermalPowerDrawnForCooling} "
                "plus the electricity of cooling, else 0."
            ),
            energy_port=EnergyPort(EnergyRole.PRODUCTION, EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        self.electricity_lost: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricityLostInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "Electricity beyond the heat delivered while heating in W, >= 0, at a coefficient of performance "
                "below 1, else 0. Booked to 'heat loss to "
                "outdoors'. A start's loss has its own port, StartUpLossPowerInWatt."
            ),
            energy_port=EnergyPort(EnergyRole.LOSS, EnergyBalanceCarrier.ELECTRICITY),
        )
        self.defrost_heat_to_ambient: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DefrostHeatToAmbientInWatt,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                "Heat the reverse cycle rejects outdoors to melt the ice on the evaporator in W, >= 0: the heat it drew "
                "from the water circuit plus the compressor's electricity in a defrost step. Booked as an ambient-heat "
                "loss to 'heat loss to outdoors', not as the ambient heat sink of a cooling step."
            ),
            energy_port=EnergyPort(EnergyRole.LOSS, EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        self.thermal_power_delivered_for_space_heating: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalPowerDeliveredForSpaceHeating,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description="Heat delivered to the space-heating circuit in W: ThermalOutputPowerSH when positive.",
        )
        self.thermal_power_drawn_for_cooling: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalPowerDrawnForCooling,
            load_type=LoadTypes.COOLING,
            unit=Units.WATT,
            output_description=(
                "Heat drawn from the space-heating circuit to cool the building in W, 0 or more, also in a long step that "
                "charges hot water first (OnOffStateHeatpump 2). It leaves, with the electricity, to the environment. "
                "The heat a reverse-cycle defrost draws is not cooling: it is "
                "DefrostHeatFromCircuitInWatt."
            ),
        )

        self.thermal_energy_hp_space_heating_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalEnergySH,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.ThermalEnergySH} will follow.",
        )

        self.electrical_energy_hp_space_heating_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricalEnergySH,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.ElectricalEnergySH} will follow.",
        )

        self.cumulative_hp_thermal_energy_space_heating_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.CumulativeThermalEnergySH,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.CumulativeThermalEnergySH} will follow.",
            aggregation=OutputAggregation.LAST,
        )

        self.cumulative_hp_electrical_energy_space_heating_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.CumulativeElectricalEnergySH,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.CumulativeElectricalEnergySH} will follow.",
            aggregation=OutputAggregation.LAST,
        )

        self.counter_on_off_channel: ComponentOutput = self.add_output(
            self.component_name, self.CounterOnOff, LoadTypes.ANY, Units.ANY,
            output_description=f"{self.CounterOnOff} is a counter of starting procedures hp.",
            aggregation=OutputAggregation.LAST, statistic=StatisticTag(StatisticRole.START_COUNTER),
        )

        self.p_el_tot: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricalInputPowerTotal,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[
                InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED,
            ],
            output_description="Electricity input power for total HP in Watt",
        )

        self.p_th_tot: ComponentOutput = self.add_output(
            self.component_name, self.ThermalOutputPowerTotal, LoadTypes.HEATING, Units.WATT,
            output_description="Thermal output power for total HP in Watt",
            statistic=StatisticTag(StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=float(concrete(self.config.set_thermal_output_power_in_watt))),
        )

        self.thermal_energy_hp_tot_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ThermalEnergyTotal,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.ThermalEnergyTotal} will follow.",
        )

        self.electrical_energy_hp_tot_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricalEnergyTotal,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.ElectricalEnergyTotal} will follow.",
        )

        self.cumulative_hp_thermal_energy_tot_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.CumulativeThermalEnergyTotal,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.CumulativeThermalEnergyTotal} will follow.",
            aggregation=OutputAggregation.LAST,
        )

        self.cumulative_hp_electrical_energy_tot_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.CumulativeElectricalEnergyTotal,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            output_description=f"here a description for {self.CumulativeElectricalEnergyTotal} will follow.",
            aggregation=OutputAggregation.LAST,
        )

        self.delta_t_hp_secondary_side_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DeltaTHeatpumpSecondarySide,
            load_type=LoadTypes.TEMPERATURE,
            unit=Units.KELVIN,
            output_description=f"{self.DeltaTHeatpumpSecondarySide}.",
        )
        self.defrost_heat_from_circuit_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DefrostHeatFromCircuitInWatt,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                "Heat the reverse cycle draws from the water circuit to melt the ice on the evaporator, in W, 0 or "
                "more; 0 for a brine or water source. A signal for the defrost KPIs: the circuit's water carries this "
                "heat as a negative flow on the space-heating loop."
            ),
        )
        self.defrost_events_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DefrostEvents,
            load_type=LoadTypes.ANY,
            unit=Units.ANY,
            output_description=(
                "Number of reverse-cycle defrost events started since the run began, dimensionless; 0 in a coarse-step "
                "run, which averages defrosting into a time fraction instead."
            ),
            aggregation=OutputAggregation.LAST,
        )
        self.defrost_time_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DefrostTimeInSeconds,
            load_type=LoadTypes.TIME,
            unit=Units.SECONDS,
            output_description=(
                "Time the machine has spent defrosting since the run began, in s: the events' duration at fine steps, "
                "the defrost time fraction of the run at coarse steps."
            ),
            aggregation=OutputAggregation.LAST,
        )

        if self.with_domestic_hot_water_preparation:
            self.p_th_dhw: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.ThermalOutputPowerDHW,
                load_type=LoadTypes.HEATING,
                unit=Units.WATT,
                output_description=("Thermal output power dhw Storage in Watt"),
            )

            self.p_el_dhw: ComponentOutput = self.add_output(
                object_name=self.component_name, field_name=self.ElectricalInputPowerDHW, load_type=LoadTypes.ELECTRICITY, unit=Units.WATT,
                output_description="Electricity of the compressor for hot water in W, with the loss of its starts (StartUpProfile).",
                energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY),
            )

            self.t_in_dhw: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.TemperatureInputDHW,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                output_description="Temperature Input DHW in °C",
            )

            self.maximal_outlet_temperature_for_dhw_channel: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.MaximalOutletTemperatureForDHWInCelsius,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                output_description=(
                    "The highest hot-water supply temperature the heat pump reaches for a raised set temperature in "
                    "this step, in °C: the compressor's 75 °C hot-water outlet ceiling, at most "
                    "maximal_dhw_supply_temperature_in_celsius (75 °C by default). The backup heating rod lifts only "
                    "the supply the hot-water controller asks for without the energy manager's raise, never a raise, "
                    "above it. A signal for the hot-water controller, which ends a raised charge where the tank can "
                    "get to; it is constant within a run, so no pass of the step moves it."
                ),
            )

            self.t_out_dhw: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.TemperatureOutputDHW,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                output_description="Temperature Output DHW Water in °C",
                fluid_loop=self.hot_water_loop.temperature_out,
            )

            self.m_dot_dhw: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.MassFlowOutputDHW,
                load_type=LoadTypes.WARM_WATER,
                unit=Units.KG_PER_SEC,
                output_description="Mass flow output",
                fluid_loop=self.hot_water_loop.flow_out,
            )

            self.thermal_energy_hp_dhw_channel: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.ThermalEnergyDHW,
                load_type=LoadTypes.HEATING,
                unit=Units.WATT_HOUR,
                output_description=f"here a description for {self.ThermalEnergyDHW} will follow.",
            )

            self.electrical_energy_hp_dhw_channel: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.ElectricalEnergyDHW,
                load_type=LoadTypes.ELECTRICITY,
                unit=Units.WATT_HOUR,
                output_description=f"here a description for {self.ElectricalEnergyDHW} will follow.",
            )

            self.cumulative_hp_thermal_energy_dhw_channel: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.CumulativeThermalEnergyDHW,
                load_type=LoadTypes.HEATING,
                unit=Units.WATT_HOUR,
                output_description=f"here a description for {self.CumulativeThermalEnergyDHW} will follow.",
                aggregation=OutputAggregation.LAST,
            )

            self.cumulative_hp_electrical_energy_dhw_channel: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.CumulativeElectricalEnergyDHW,
                load_type=LoadTypes.ELECTRICITY,
                unit=Units.WATT_HOUR,
                output_description=f"here a description for {self.CumulativeElectricalEnergyDHW} will follow.",
                aggregation=OutputAggregation.LAST,
            )

            self.counter_switch_space_heating_channel: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.CounterSwitchToSH,
                load_type=LoadTypes.ANY,
                unit=Units.ANY,
                output_description=f"{self.CounterSwitchToSH} is a counter of switching the mode to SH, NOT counting starting of on_off.",
                aggregation=OutputAggregation.LAST,
            )

            self.counter_switch_dhw_channel: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.CounterSwitchToDHW,
                load_type=LoadTypes.ANY,
                unit=Units.ANY,
                output_description=f"{self.CounterSwitchToDHW} is a counter of switching the mode to DHW, NOT counting starting of on_off.",
                aggregation=OutputAggregation.LAST,
            )

        if self.group_id in (2, 3, 5, 6):
            self.m_dot_water_primary: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.MassflowPrimarySide,
                load_type=LoadTypes.WATER,
                unit=Units.KG_PER_SEC,
                output_description="Massflow of primary Side",
            )
            self.temp_brine_primary_side_in: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.BrineTemperaturePrimaryIn,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                output_description="Temperature of Water from District Heating Net In HX",
            )
            self.temp_brine_primary_side_out: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.BrineTemperaturePrimaryOut,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                output_description="Temperature of Water to District Heating Net Out HX",
            )
            self.temperature_difference_primary_side: ComponentOutput = self.add_output(
                object_name=self.component_name,
                field_name=self.DeltaTHeatpumpPrimarySide,
                load_type=LoadTypes.TEMPERATURE,
                unit=Units.CELSIUS,
                output_description="Temperature difference of brine at primary side",
            )

        self.add_default_connections(self.get_default_connections_from_heat_pump_controller_space_heating())
        self.add_default_connections(self.get_default_connections_from_weather())

        if self.position_hot_water_storage_in_system == PositionHotWaterStorageInSystemSetup.PARALLEL:
            self.add_default_connections(self.get_default_connections_from_simple_hot_water_storage())
            self.add_default_connections(self.get_default_connections_from_simple_hot_water_storage("StratifiedHotWaterStorage"))

        if self.with_domestic_hot_water_preparation:
            self.add_default_connections(self.get_default_connections_from_heat_pump_controller_dhw())
            self.add_default_connections(self.get_default_connections_from_simple_dhw_storage())
            self.add_default_connections(self.get_default_connections_from_stratified_dhw_storage())

    def get_default_connections_from_heat_pump_controller_space_heating(self):
        """Get default connections."""
        hpc = "MoreAdvancedHeatPumpHPLibControllerSpaceHeating"
        return [
            ComponentConnection(MoreAdvancedHeatPumpHPLib.OnOffSwitchSH, hpc, "State_SH"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh, hpc, "RequestedPartLoadRatioSh"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH, hpc, "TargetTemperatureShInCelsius"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius, hpc, "TargetTemperatureWithoutRaiseInCelsius"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.CompressorStartsInStep, hpc, "CompressorStartsInStep"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.CoolingSupplyTemperatureFloorInCelsius, hpc, "CoolingSupplyTemperatureFloorInCelsius"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.BackupRodReleased, hpc, "BackupRodReleased"),
        ]

    def get_default_connections_from_heat_pump_controller_dhw(self):
        """Get default connections."""
        hpc = "MoreAdvancedHeatPumpHPLibControllerDHW"
        return [
            ComponentConnection(MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW, hpc, "StateDHW"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius, hpc, "SupplyTemperatureSetForDHWInCelsius"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius, hpc, "SupplyTemperatureSetWithoutRaiseInCelsius"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw, hpc, "RequestedPartLoadRatioDhw"),
        ]

    def get_default_connections_from_weather(self):
        """Get default connections."""
        return [
            ComponentConnection(MoreAdvancedHeatPumpHPLib.TemperatureAmbient, "Weather", "TemperatureOutside"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius, "Weather", "TemperatureOutside"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent, "Weather", "RelativeHumidity"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.PressureOutsideInPascal, "Weather", "Pressure"),
        ]

    def get_default_connections_from_simple_hot_water_storage(self, storage_classname: str = "SimpleHotWaterStorage"):
        """Get space-heating buffer default connections."""
        return [
            ComponentConnection(self.TemperatureInputSecondarySH, storage_classname, "WaterTemperatureToHeatGenerator"),
            # the machine's own flow, passed back by the buffer: the space-heating loop's fourth wire
            ComponentConnection(self.ReturningMassFlowSH, storage_classname, "WaterMassFlowRateToHeatGenerator"),
            # the buffer's committed start temperature, at which the machine publishes its space-heating power range
            ComponentConnection(self.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius, storage_classname, "WaterTemperatureAtStartOfStepInCelsius"),
        ]

    def get_default_connections_from_simple_dhw_storage(self, dhw_classname: str = "SimpleDHWStorage"):
        """Get DHW water storage default connections."""
        return [
            ComponentConnection(MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW, dhw_classname, "StepMeanWaterTemperatureToHeatGeneratorInCelsius"),
            # the machine's own hot-water flow, passed back by the tank's primary coil: the loop's fourth wire
            ComponentConnection(MoreAdvancedHeatPumpHPLib.ReturningMassFlowDHW, dhw_classname, "WaterMassFlowRateToHeatGenerator"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.DHWStorageTemperatureAtStartOfStepInCelsius, dhw_classname, "ChargeControlTemperatureAtStartOfStepInCelsius"),
            ComponentConnection(MoreAdvancedHeatPumpHPLib.DHWStorageTemperatureAtEndOfStepInCelsius, dhw_classname, "ChargeControlTemperatureAtEndOfStepInCelsius"),
        ]

    def get_default_connections_from_stratified_dhw_storage(self):
        """Get stratified DHW water storage default connections."""
        return self.get_default_connections_from_simple_dhw_storage("StratifiedDHWStorage")

    #: The smallest rated thermal power a configuration may state, in W. The buffer beside the machine is sized
    #: from the power, and a rated power below 1 W would give it a vanishing volume.
    MINIMAL_SET_THERMAL_OUTPUT_POWER_IN_WATT: ClassVar[float] = 1.0

    #: The only value the legacy ``model`` field may state. A named manufacturer model is refused by name: the
    #: pooled capacity and COP laws replaced every named model's own curves, so a machine of that name is described
    #: by the datasheet SCOPs its configuration states instead.
    GENERIC_MODEL: ClassVar[str] = "Generic"

    @staticmethod
    def compressor_of(
        *,
        model: str,
        group_id: int,
        heating_reference_temperature_in_celsius: float,
        flow_temperature_in_celsius: float,
        rated_thermal_power_in_watt: float,
        nominal_mass_flow_in_kg_per_second: Optional[float] = None,
    ) -> CarnotCopHeatPump:
        """Return the machine that rates a heat pump of this configuration at its design point.

        The capacity law is relative to the rating point, so the machine takes both temperatures of that point and
        the rated power. The lift is the rated 5 K, the EN 14511 W35 spread. A named manufacturer model is refused:
        the pooled laws replaced every model's curves, and only its datasheet SCOPs still describe such a machine.

        Args:
            model: The legacy model name; only :attr:`GENERIC_MODEL` is accepted.
            group_id: The device group, 1 to 6.
            heating_reference_temperature_in_celsius: The source temperature of the rating point, in °C.
            flow_temperature_in_celsius: The outlet temperature of the rating point, in °C.
            rated_thermal_power_in_watt: The machine's rated thermal power at the rating point, in W.
            nominal_mass_flow_in_kg_per_second: A stated constant pump flow, in kg/s, or None to size it from the
                rated power over the rated lift.

        Returns:
            The machine with HiSim's own capacity, COP and EER laws.

        Raises:
            ValueError: If the configuration names a manufacturer's model instead of the pooled unit.
        """
        if model != MoreAdvancedHeatPumpHPLib.GENERIC_MODEL:
            raise ValueError(
                f"The heat pump model {model!r} is no longer supported: the pooled capacity and COP laws replaced "
                "every named model's curves. State its datasheet SCOPs (standardized_scop_en14825_w35 and "
                "standardized_scop_en14825_w55) to describe that machine."
            )
        return CarnotCopHeatPump(
            group_id=group_id,
            rated_thermal_power_in_watt=rated_thermal_power_in_watt,
            rating_source_temperature_in_celsius=heating_reference_temperature_in_celsius,
            rating_outlet_temperature_in_celsius=flow_temperature_in_celsius,
            delta_t_in_kelvin=MoreAdvancedHeatPumpHPLib.NOMINAL_LIFT_IN_KELVIN,
            stated_nominal_mass_flow_in_kg_per_second=nominal_mass_flow_in_kg_per_second,
        )

    @staticmethod
    def refuse_an_impossible_thermal_power(config: MoreAdvancedHeatPumpHPLibConfig) -> float:
        """Return the machine's set thermal output power in W, refusing one that is not finite or below 1 W.

        The power is the machine's rated capacity at its design point, and the buffer vessel beside it is sized from it.
        Its sizing law starts from the building's heating load, but a power stated in a configuration replaces the law,
        so nothing else checks it. For example, 8000.0 is returned unchanged; 0, 0.5, -8000 and NaN are refused,
        since the machine's capacity law is proportional to this power and the buffer would get a volume of 0 l, a
        negative volume or NaN. The smallest power accepted is
        :attr:`MINIMAL_SET_THERMAL_OUTPUT_POWER_IN_WATT`. The heat pump calls this when it is built, and its
        sizing facts call it before the buffer is sized from the power.

        There is no upper bound. The capacity law scales linearly with the rated power, so the size of the
        certificate population is not a limit of the model: a heat pump for a building with several units may
        lie above it.

        Args:
            config: The heat pump's configuration, with its power resolved.

        Returns:
            float: The set thermal output power in W, unchanged.

        Raises:
            ValueError: If the power is not finite or is below 1 W.
        """
        thermal_power_in_watt = float(concrete(config.set_thermal_output_power_in_watt))
        minimal_power_in_watt = MoreAdvancedHeatPumpHPLib.MINIMAL_SET_THERMAL_OUTPUT_POWER_IN_WATT
        if not (math.isfinite(thermal_power_in_watt) and thermal_power_in_watt >= minimal_power_in_watt):
            raise ValueError(
                f"{config.component_id.name}: the heat pump's set_thermal_output_power_in_watt must be a finite "
                f"power of at least {minimal_power_in_watt:g} W, got {thermal_power_in_watt!r} W: the capacity law "
                "scales it, and the buffer beside the machine is sized from it."
            )
        return thermal_power_in_watt

    #: The largest standardised SCOP a configuration may state.
    MAXIMUM_STANDARDIZED_SCOP: ClassVar[float] = 10.0

    @classmethod
    def calibration_of(cls, config: MoreAdvancedHeatPumpHPLibConfig, heatpump: Any) -> ScopCalibration:
        """Return the SCOP calibration a configuration asks for, refusing an impossible one.

        Raises:
            ConfigurationRefusedError: When the W55 rating exceeds the W35 one: each value may be
                valid, their combination is not.
            ValueError: When a stated SCOP is not above 1 or above :attr:`MAXIMUM_STANDARDIZED_SCOP`,
                when the machine is neither air/water nor brine/water, the two groups EN 14825's
                rating here covers, or when the machine's Carnot-efficiency COP cannot be calibrated to
                the stated pair (:meth:`ScopCalibration.of`).
        """
        w35, w55 = config.standardized_scop_en14825_w35, config.standardized_scop_en14825_w55
        given = {"standardized_scop_en14825_w35": w35, "standardized_scop_en14825_w55": w55}
        stated: Dict[str, float] = {name: value for name, value in given.items() if value is not None}
        if not stated:
            return ScopCalibration({})
        for name, value in stated.items():
            if not 1.0 < value <= cls.MAXIMUM_STANDARDIZED_SCOP:
                raise ValueError(
                    f"{config.component_id.name}: {name} is {value}; a standardised SCOP is above 1 and at "
                    f"most {cls.MAXIMUM_STANDARDIZED_SCOP}."
                )
        if w35 is not None and w55 is not None and w55 > w35:
            raise ConfigurationRefusedError(
                f"{config.component_id.name}: the W55 SCOP {w55} is above the W35 SCOP {w35}; a unit rated for "
                "55 °C water cannot outperform its 35 °C rating."
            )
        if heatpump.group_id not in StandardizedSeasonalCop.RATED_GROUPS:
            raise ValueError(
                f"{config.component_id.name}: a standardised SCOP calibrates air/water (group 1) and brine/water "
                f"(group 2) machines only, and this one is group {heatpump.group_id}."
            )
        machine = f"the {StandardizedSeasonalCop.RATED_GROUPS[int(heatpump.group_id)]} Carnot-efficiency COP"
        try:
            return ScopCalibration.of(heatpump, w35, w55, machine=machine, part_load=PartLoadRating.of_config(config))
        except ValueError as error:
            raise ValueError(f"{config.component_id.name}: {error}") from error

    def write_to_report(self):
        """Write configuration to the report, with the SCOP calibration factors when there are any."""
        lines = self.config.get_string_dict()
        for application, factor in self.scop_calibration.factors.items():
            lines.append(f"SCOP calibration factor {application.value}: {factor:.4f}")
        return lines

    def i_save_state(self) -> None:
        """Keep a copy of the state at the start of a time step, to restore before every pass of that step.

        The state holds both tracks of the mode and run timers, the control track and the published one
        (:class:`MoreAdvancedHeatPumpHPLibState`), together with the running totals and counters, so every pass of a
        step starts from the same timers on both tracks and only the converged pass advances them.
        """
        self.previous_state = self.state.self_copy()

    def i_restore_state(self) -> None:
        """Restore the state saved at the start of the time step, both tracks of the mode and run timers."""
        self.state = self.previous_state.self_copy()

    def i_prepare_simulation(self) -> None:
        """Prepare simulation."""
        pass

    def rod_assisted_heating(
        self,
        conditions: "HeatPumpStepConditions",
        results: "CompressorResult",
        circuit: RodHeatingCircuit,
        *,
        compressor_maximal_outlet_temperature_in_celsius: float,
        frost_capacity_and_cop_factor: float = 1.0,
        capacity_shortfall_released: bool = False,
    ) -> "RodAssistedHeating":
        """Return a heating circuit's step shared between the compressor and the backup heating rod.

        The compressor's thermal capacity is the machine's thermal power at the step's temperatures (``results``), its
        maximal outlet the caller's configured space-heating supply limit or hot-water compressor cap, and its COP
        the machine's at the raised outlet, or, where that lies above the maximal outlet, the calibrated
        Carnot-efficiency COP at the maximal outlet, where the compressor stops (:meth:`compressor_cop_at_outlet`).
        :meth:`BackupHeatingRod.heating` shares the request between the two and keeps the rod's shortfall to the
        circuit's unraised outlet. For example, with a 60 °C space-heating limit, a return of 58 °C asking for 65 °C
        gets 2 K from the compressor and 5 K from the rod; a raised 70 °C outlet with the same unraised 65 °C outlet
        gets the same rod heat. When ``capacity_shortfall_released`` is true, the rod also covers any capacity
        shortfall below the unraised request up to its rated power.

        Args:
            conditions: The step's temperatures, with the source temperature used for the compressor's COP.
            results: The machine's answer for the step, its thermal capacity and its COP, evaluated at the circuit's
                target outlet.
            circuit: The flow, the return, the ratio and the raised and unraised outlets of the heating circuit.
            compressor_maximal_outlet_temperature_in_celsius: The compressor's maximal outlet for the mode, in °C: the
                configured space-heating supply limit or the hot-water compressor cap.
            frost_capacity_and_cop_factor: The share of defrost-free capacity and COP the frosted evaporator still has,
                dimensionless, from 0 to 1; 1 for a clean coil, a brine or water source, or a test without one.
            capacity_shortfall_released: Whether the L1 space-heating controller released the backup rod on a sustained
                shortfall below the unraised switch-on point.

        Returns:
            The step's heat, electricity, flow and outlet.
        """
        compressor_cop = results.cop * frost_capacity_and_cop_factor
        if circuit.required_outlet_temperature_in_celsius > compressor_maximal_outlet_temperature_in_celsius:
            compressor_cop = (
                self.compressor_cop_at_outlet(
                    source_temperature_in_celsius=conditions.source_temperature_in_celsius,
                    outlet_temperature_in_celsius=compressor_maximal_outlet_temperature_in_celsius,
                )
                * frost_capacity_and_cop_factor
            )
        return self.backup_heating_rod.heating(
            circuit,
            compressor_thermal_capacity_in_watt=results.thermal_power_in_watt * frost_capacity_and_cop_factor,
            compressor_maximal_outlet_temperature_in_celsius=compressor_maximal_outlet_temperature_in_celsius,
            compressor_cop=compressor_cop,
            capacity_shortfall_released=capacity_shortfall_released,
        )

    def maximal_outlet_temperature_for_dhw_in_celsius(self) -> float:
        """Return the highest hot-water supply the heat pump reaches for a raised set temperature, in °C.

        It is the compressor's 75 °C hot-water outlet ceiling
        (:attr:`CarnotCopHeatPump.MAXIMAL_HOT_WATER_OUTLET_TEMPERATURE_IN_CELSIUS`), at most the configured maximal
        hot-water supply. The space-heating limit is separate and does not move it. For example, the default hot-water
        supply gives 75 °C at every outside temperature.

        Why the heat pump publishes it: the backup heating rod lifts the hot-water supply only to the set temperature
        without the energy manager's raise, so a raised charge cannot bring the tank above this limit. The hot-water
        controller reads it to end such a charge where the tank can get to, instead of holding the machine for the
        rest of the raise.

        Returns:
            The highest hot-water supply of a raised charge, in °C.
        """
        compressor_maximal_outlet_in_celsius: float = (
            CarnotCopHeatPump.MAXIMAL_HOT_WATER_OUTLET_TEMPERATURE_IN_CELSIUS
        )
        maximal_supply_in_celsius: float = self.config.maximal_dhw_supply_temperature_in_celsius
        return min(compressor_maximal_outlet_in_celsius, maximal_supply_in_celsius)

    def compressor_cop_at_outlet(self, *, source_temperature_in_celsius: float, outlet_temperature_in_celsius: float) -> float:
        """Return the compressor's calibrated COP of heating at a source and an outlet temperature, dimensionless.

        The Carnot-efficiency law of the machine's source type (:class:`CarnotEfficiencyCop`) times the stated SCOP's
        calibration factor at that outlet (:meth:`ScopCalibration.factor`), the COP the machine's own answer has at
        that outlet. For example, the uncalibrated air/water machine at 0 °C outside and a 69.0 °C outlet has
        ``0.451 * 342.15 / (69.0 + 4.45) = 2.10``.

        Args:
            source_temperature_in_celsius: The source temperature, in °C.
            outlet_temperature_in_celsius: The compressor's outlet temperature, in °C.

        Returns:
            The COP.
        """
        return CarnotEfficiencyCop.cop(
            self.heatpump.source_type, source_temperature_in_celsius, outlet_temperature_in_celsius
        ) * self.scop_calibration.factor(outlet_temperature_in_celsius)

    @staticmethod
    def cooling_outlet_temperature_in_celsius(
        *,
        return_temperature_in_celsius: float,
        unguarded_outlet_temperature_in_celsius: float,
        minimal_cooling_supply_temperature_in_celsius: float,
    ) -> float:
        """Return a cooling circuit's outlet temperature, in °C, guarded against condensation and against heating.

        The outlet is the machine's unguarded answer raised to the dew-point floor its L1 controller sends, then
        capped at the circuit's return: a return colder than the floor leaves no lift at all, and the circuit supplies
        its own return without cooling. For example, a 25 °C return, an unguarded outlet of 20 °C and a 19 °C floor
        give 20 °C; with an unguarded outlet of 10 °C they give 19 °C. An 18 °C return with the same floor gives
        18 °C, so a cooling branch cannot heat a circuit that is already cold.

        Args:
            return_temperature_in_celsius: The water returning to the machine, in °C.
            unguarded_outlet_temperature_in_celsius: The outlet hplib or the passive brine branch would supply
                without the floor, in °C.
            minimal_cooling_supply_temperature_in_celsius: The lowest supply the controller allows, in °C.

        Returns:
            The guarded outlet, in °C, between the return and the floor where the floor lies below it.
        """
        return min(
            return_temperature_in_celsius,
            max(unguarded_outlet_temperature_in_celsius, minimal_cooling_supply_temperature_in_celsius),
        )

    @staticmethod
    def active_cooling_electrical_power_in_watt(*, thermal_power_in_watt: float, eer: float) -> float:
        """Return the electricity an actively cooling heat pump draws for the heat its circuit removes, in W.

        The energy efficiency ratio (EER) is the heat removed per unit of electricity, so the electricity is the
        heat removed over the EER. A cooling circuit's thermal power is negative (its supply is colder than its
        return), so the heat removed is ``-thermal_power_in_watt``. For example, a circuit that removes 3000 W
        (thermal power -3000 W) at an EER of 4 draws 750 W.

        Args:
            thermal_power_in_watt: The cooling circuit's thermal power, in W, 0 or negative.
            eer: The energy efficiency ratio of the step, dimensionless, above 0.

        Returns:
            The electrical power, in W, 0 or more.

        Raises:
            ValueError: If ``eer`` is 0 or less, which would book no or negative electricity for the cooling.
        """
        if not eer > 0.0:
            raise ValueError(
                f"An actively cooling heat pump needs an energy efficiency ratio above 0 to book its electricity, "
                f"got {eer} for a thermal power of {thermal_power_in_watt} W."
            )
        return -thermal_power_in_watt / eer

    #: The rated lift between return and outlet, in K: the 5 K spread of the EN 14511 W35 rating. It sizes the
    #: nominal flow and the compressor's answer; the outlet control varies the actual lift around it.
    NOMINAL_LIFT_IN_KELVIN: ClassVar[float] = MoreAdvancedHeatPumpHPLibConfig.RATED_LIFT_IN_KELVIN

    def full_load_electrical_power_of_mode_in_watt(
        self, *, on_off: float, conditions: "HeatPumpStepConditions", space_heating_full_load_electrical_power_in_watt: float
    ) -> float:
        """Return the compressor's full-load electricity in the mode, at the step's temperatures, in W.

        Bounds what a start adds to the compressor's electricity and gives its hold power (:class:`StartUpProfile`).
        Space heating (1) takes the step's ``ElectricalPowerAtFullLoadSpaceHeatingInWatt``, which the heat pump
        publishes from the buffer's start-of-step temperature (:meth:`space_heating_power_range_in_watt`); hot water (2)
        the same quantity at the hot-water circuit's return (:meth:`full_load_heating`); active cooling (-1) the
        compressor's electricity of a whole step after the start-up (:meth:`active_cooling` at ratio 1). For example, the
        household twin's 7.8 kW air/water machine draws about 1,240 W at full space-heating load on a mild April day. A
        step that heats to a hotter outlet than the buffer's own can draw more than this without any start; a start
        then adds nothing.

        Args:
            on_off: The mode: 1 space heating, 2 hot water, -1 active cooling.
            conditions: The step's temperatures.
            space_heating_full_load_electrical_power_in_watt: The step's ``ElectricalPowerAtFullLoadSpaceHeatingInWatt``.

        Returns:
            The compressor's full-load electricity in that mode, in W.

        Raises:
            ValueError: If the mode runs no compressor: off (0), or cooling of a machine that cools passively.
        """
        if on_off == 1:
            return space_heating_full_load_electrical_power_in_watt
        if on_off == 2:
            return self.full_load_heating(
                conditions,
                return_temperature_in_celsius=conditions.hot_water_return_temperature_in_celsius,
                compressor_maximal_outlet_temperature_in_celsius=self.maximal_outlet_temperature_for_dhw_in_celsius(),
            ).compressor_electrical_power_in_watt
        if on_off == -1 and not self.passive_cooling_with_brine:
            return self.active_cooling(conditions, part_load_ratio=1.0, started_up_share=1.0).electrical_power_cooling_in_watt
        raise ValueError(f"The heat pump's compressor runs in no mode {on_off!r} start, so it has no full load there.")

    @staticmethod
    def aimed_thermal_power_in_watt(*, pump: ConstantFlowPump, lift_in_kelvin: float, minimal_thermal_power_in_watt: float) -> float:
        """Return the steady thermal power the heat pump aims at: the nominal flow over the lift, at least its minimum, in W.

        For example, 0.3723 kg/s over a 2 K lift aims at 3112 W, and over a 1 K lift at a minimum of 1945 W.

        Args:
            pump: The heat pump's constant secondary-side pump, at the nominal flow.
            lift_in_kelvin: The lift the heat pump aims at, in K, 0 or more.
            minimal_thermal_power_in_watt: The lowest thermal power the machine holds, in W.

        Returns:
            The power, without the reduction of a start-up.

        Raises:
            ValueError: If the lift is negative or not a number.
        """
        if not lift_in_kelvin >= 0.0:
            raise ValueError(f"The heat pump aims at a lift of 0 K or more, got {lift_in_kelvin!r} K.")
        heat_capacity_flow_in_watt_per_kelvin = pump.design_mass_flow_in_kg_per_second * PumpedWater.SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN
        return max(heat_capacity_flow_in_watt_per_kelvin * lift_in_kelvin, minimal_thermal_power_in_watt)

    @staticmethod
    def nominal_flow_operating_point(
        *,
        pump: ConstantFlowPump,
        return_temperature_in_celsius: float,
        lift_in_kelvin: float,
        minimal_thermal_power_in_watt: float,
        started_up_share: float,
    ) -> PumpOperatingPoint:
        """Return the flow and the outlet temperature the heat pump aims at over its nominal flow in one step.

        The constant pump runs the nominal flow ``m``, and the heat pump aims at the power that flow carries over the
        lift, ``m c lift``, at least its minimal thermal power (:meth:`aimed_thermal_power_in_watt`), times the share its
        start-up lets through (:meth:`StartUpProfile.thermal_ramp_share`). The outlet is the return plus that power over
        ``m c`` (:meth:`ConstantFlowPump.operating_point`). For example, 0.3723 kg/s over a 2 K lift aims at 3112 W, above a
        1945 W minimum; the first 60 s step of a run delivers 21.3 % of it.

        Args:
            pump: The heat pump's constant secondary-side pump, at the nominal flow.
            return_temperature_in_celsius: The circuit's return temperature, in °C.
            lift_in_kelvin: The lift the heat pump aims at, in K, 0 or more.
            minimal_thermal_power_in_watt: The lowest thermal power the machine holds, in W.
            started_up_share: The share of its steady heat the machine delivers in the step, from 0 to 1.

        Returns:
            The nominal flow and the outlet temperature.

        Raises:
            ValueError: If the lift is negative or the share lies outside 0 to 1.
        """
        if not 0.0 <= started_up_share <= 1.0:
            raise ValueError(f"The started-up share of a step lies from 0 to 1, got {started_up_share!r}.")
        aimed_power_in_watt = MoreAdvancedHeatPumpHPLib.aimed_thermal_power_in_watt(
            pump=pump, lift_in_kelvin=lift_in_kelvin, minimal_thermal_power_in_watt=minimal_thermal_power_in_watt
        )
        return pump.operating_point(heat_power_in_watt=aimed_power_in_watt * started_up_share, return_temperature_in_celsius=return_temperature_in_celsius)

    @staticmethod
    def on_off_after_minimum_times(
        *,
        on_off: float,
        on_off_previous: float,
        timers: "HeatPumpRunTimers",
        minimum_running_time_in_seconds: float,
        minimum_idle_time_in_seconds: float,
    ) -> float:
        """Return the operating signal after the heat pump's minimum running and idle times, in cycling mode.

        A machine that heated (1 space heating, 2 hot water) for less than its minimum running time keeps heating
        in the same mode when it is asked to stop; one that cooled (-1) for less than it keeps cooling; one that
        was off (0) for less than its minimum idle time stays off. For example, a machine asked to stop after five
        minutes of space heating with a minimum running time of ten minutes keeps heating.

        Args:
            on_off: The signal the controllers ask for: 1 space heating, 2 hot water, -1 cooling, 0 off.
            on_off_previous: The signal of the step before.
            timers: How long the machine has been heating, cooling and off.
            minimum_running_time_in_seconds: The minimum running time, in s.
            minimum_idle_time_in_seconds: The minimum idle time, in s.

        Returns:
            The signal the machine runs on.
        """
        if on_off_previous == 1 and timers.time_on_heating_in_seconds < minimum_running_time_in_seconds:
            if on_off == 0:
                return 1
        elif on_off_previous == 2 and timers.time_on_heating_in_seconds < minimum_running_time_in_seconds:
            if on_off == 0:
                return 2
        elif on_off_previous == -1 and timers.time_on_cooling_in_seconds < minimum_running_time_in_seconds:
            return -1
        elif on_off_previous == 0 and timers.time_off_in_seconds < minimum_idle_time_in_seconds:
            return 0
        return on_off

    @staticmethod
    def advanced_run_timers(
        *, on_off: float, timers: "HeatPumpRunTimers", seconds_per_timestep: int
    ) -> "HeatPumpRunTimers":
        """Return the heating, cooling and off timers after a step in a mode.

        The timer of the mode the machine runs in grows by the step, the two others restart at 0; space heating and
        hot water share the heating timer. For example, a machine that heated for 600 s and heats on through a 60 s
        step has heated for 660 s and has been off and cooling for 0 s.

        Args:
            on_off: The signal the machine runs on: 1 or 2 heating, -1 cooling, 0 off.
            timers: The timers before the step.
            seconds_per_timestep: The step length, in s.

        Returns:
            The timers after the step.

        Raises:
            ValueError: If ``on_off`` is no known signal.
        """
        if on_off in (1, 2):
            return HeatPumpRunTimers(
                time_on_heating_in_seconds=timers.time_on_heating_in_seconds + seconds_per_timestep,
                time_on_cooling_in_seconds=0,
                time_off_in_seconds=0,
            )
        if on_off == -1:
            return HeatPumpRunTimers(
                time_on_heating_in_seconds=0,
                time_on_cooling_in_seconds=timers.time_on_cooling_in_seconds + seconds_per_timestep,
                time_off_in_seconds=0,
            )
        if on_off == 0:
            return HeatPumpRunTimers(
                time_on_heating_in_seconds=0,
                time_on_cooling_in_seconds=0,
                time_off_in_seconds=timers.time_off_in_seconds + seconds_per_timestep,
            )
        raise ValueError("Unknown mode for Advanced HPLib On_Off.")

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Run the heat pump in the mode its controllers ask for and publish its circuits, powers and counters.

        Reads the controllers' signals and the circuits' return temperatures, applies the minimum running and idle
        times in cycling mode on the control track, turns the requested space-heating ratio into the actual one it runs
        (:meth:`space_heating_actual_ratio`), and the requested hot-water ratio likewise (:meth:`hot_water_actual_ratio`),
        computes the step in the control mode at those ratios (:meth:`operation_in_mode`), advances both tracks of its run timers, the control
        track in the control mode and the published track in the mode it ran (:meth:`published_mode`), and publishes the
        step with the actual ratio (:meth:`publish_operation`). For example, at 900 s a space-heating step at a ratio of
        0 after 600 s of heating leaves the control track heating for 1500 s and the published track off for 900 s.

        Raises:
            ValueError: If the cycling mode lacks its minimum times or the signal is no known mode.
        """
        conditions = self.step_conditions(stsv)
        if self.with_domestic_hot_water_preparation:
            stsv.set_output_value(
                self.maximal_outlet_temperature_for_dhw_channel, self.maximal_outlet_temperature_for_dhw_in_celsius()
            )
        stsv.set_output_value(
            self.maximal_space_heating_supply_temperature_channel,
            self.config.maximal_space_heating_supply_temperature_in_celsius,
        )
        power_range = self.space_heating_power_range_in_watt(stsv, conditions)
        stsv.set_output_value(self.electrical_power_at_full_load_channel, power_range.full_load_electrical_power_in_watt)
        stsv.set_output_value(
            self.electrical_power_at_minimum_load_channel, power_range.minimum_load_electrical_power_in_watt
        )
        stsv.set_output_value(self.thermal_power_at_minimum_load_channel, self.minimum_thermal_output_power_in_watt)
        timers = HeatPumpRunTimers(
            time_on_heating_in_seconds=self.state.time_on_heating,
            time_on_cooling_in_seconds=self.state.time_on_cooling,
            time_off_in_seconds=self.state.time_off,
        )
        on_off_space_heating: float = stsv.get_input_value(self.on_off_switch_space_heating)
        on_off_dhw: float = (
            stsv.get_input_value(self.on_off_switch_dhw) if self.with_domestic_hot_water_preparation else 0
        )
        on_off = on_off_dhw if on_off_dhw != 0 else on_off_space_heating

        # cycling means periodic turning on and off of the heat pump
        if self.cycling_mode is True:
            if self.minimum_running_time_in_seconds is None or self.minimum_idle_time_in_seconds is None:
                raise ValueError(
                    """When the cycling mode is true, the minimum running time and minimum idle time of the heat pump
                    must be given an integer value."""
                )
            on_off = self.on_off_after_minimum_times(
                on_off=on_off,
                on_off_previous=self.state.on_off_previous,
                timers=timers,
                minimum_running_time_in_seconds=self.minimum_running_time_in_seconds,
                minimum_idle_time_in_seconds=self.minimum_idle_time_in_seconds,
            )
        elif self.cycling_mode is not False:
            raise ValueError("Cycling mode of the advanced HPLib unknown.")

        hot_water_ratio = self.hot_water_actual_ratio(stsv, on_off=on_off, on_off_dhw=on_off_dhw)
        actual_ratio = self.space_heating_actual_ratio(
            stsv, on_off=on_off, on_off_space_heating=on_off_space_heating, hot_water_ratio=hot_water_ratio
        )
        frost, defrost_start_state, frost_capacity_and_cop_factor = self.defrost_at_step_start(conditions)
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        published_on_off = self.published_mode(on_off=on_off, actual_ratio=actual_ratio)
        starts = self.starts_from_standstill(on_off=published_on_off, control_on_off=on_off, state=self.state)
        run_timers = HeatPumpRunTimers(0, 0, 0) if starts else timers
        operation_after = partial(
            self.operation_in_mode, on_off, conditions,
            space_heating_part_load_ratio=actual_ratio, hot_water_part_load_ratio=hot_water_ratio,
            frost_capacity_and_cop_factor=frost_capacity_and_cop_factor,
        )
        operation = operation_without_defrost = operation_after(run_timers)
        # what the compressor draws while its heat still rises: the electricity of the same step after the start-up
        starts_up = run_timers.running_time_in_seconds(cooling=on_off == -1) < StartUpProfile.START_UP_WINDOW_IN_SECONDS
        steady_operation = operation_after(self.LONG_AFTER_A_START) if starts_up and published_on_off != 0 else operation
        defrost_state, defrost = self.defrost_in_step(
            frost, defrost_start_state, running_share=operation.compressor_running_share, evaporator_heat_in_watt=operation.heat_from_ambient_in_watt
        )
        operation = operation_with_defrost(
            operation=operation, contribution=defrost, nominal_mass_flow_in_kg_per_second=self.m_dot_ref,
            space_heating_return_temperature_in_celsius=conditions.space_heating_return_temperature_in_celsius,
            hot_water_return_temperature_in_celsius=conditions.hot_water_return_temperature_in_celsius,
        )
        self.space_heating_part_load_command.publish_actual_ratio(stsv, actual_ratio)
        if self.with_domestic_hot_water_preparation:
            self.hot_water_part_load_command.publish_actual_ratio(stsv, hot_water_ratio)
        published_timers = HeatPumpRunTimers(
            time_on_heating_in_seconds=self.state.published_time_on_heating,
            time_on_cooling_in_seconds=self.state.published_time_on_cooling,
            time_off_in_seconds=self.state.published_time_off,
        )
        self.publish_operation(
            stsv, conditions, operation,
            control=HeatPumpModeTrack(on_off=on_off, timers=self.advanced_run_timers(on_off=on_off, timers=timers, seconds_per_timestep=seconds_per_timestep)),
            published=HeatPumpModeTrack(
                on_off=published_on_off, timers=self.advanced_run_timers(on_off=published_on_off, timers=published_timers, seconds_per_timestep=seconds_per_timestep)
            ),
            commanded_starts=int(stsv.get_input_value(self.compressor_starts_channel)),
            space_heating_full_load_electrical_power_in_watt=power_range.full_load_electrical_power_in_watt,
            defrost=defrost, defrost_state=defrost_state, run_timers=run_timers,
            operation_without_defrost=operation_without_defrost, steady_operation=steady_operation,
        )

    def defrost_at_step_start(
        self, conditions: "HeatPumpStepConditions"
    ) -> Tuple[Optional[FrostConditions], DefrostState, float]:
        """Return the step's frost conditions, the ice state it starts from and the capacity and COP factor of its coil.

        A brine or water source has no frost conditions, keeps its clean coil and runs at a factor of 1. An air source
        reads the outdoor air of the step (the instantaneous outdoor temperature, relative humidity and station
        pressure). At steps up to the part-load threshold the coil carries an ice mass: at and above 5 °C outdoor the
        air clears it (:meth:`AirSourceDefrost.passively_melted`), and the factor follows the ice the step starts with.
        Above the threshold the step cannot follow the ice, so its heating share runs at the average factor of a
        build-up where frost grows (:meth:`AirSourceDefrost.average_frost_factor`). For example, an 8 kW machine with
        1 kg of ice at 2 °C outdoor runs at 0.99 at 60 s; with the same ice at 6 °C its coil is cleared and it runs at 1.

        Args:
            conditions: The step's temperatures, relative humidity and station pressure.

        Returns:
            The frost conditions (None for a brine or water source), the ice state at the start of the step and the
            capacity and COP factor of the step's heating share.
        """
        if not self.defrosts:
            return None, self.state.defrost, 1.0
        frost = self.frost_conditions_in_step(conditions)
        if self.my_simulation_parameters.runs_part_load():
            return frost, self.state.defrost, self.defrost_model.average_frost_factor(frost.humidity_ratio_difference_in_kg_per_kg)
        start_state = self.defrost_model.passively_melted(self.state.defrost, frost.outdoor_temperature_in_celsius)
        return frost, start_state, self.defrost_model.capacity_and_cop_factor(start_state.ice_mass_in_kilogram)

    def frost_conditions_in_step(self, conditions: "HeatPumpStepConditions") -> FrostConditions:
        """Return the humidity-ratio difference and the coil temperature of the step's outdoor air.

        The outdoor air is the instantaneous outdoor temperature (``TemperatureOutsideInCelsius``, the same hourly
        temperature the air source's COP reads), the relative humidity and the station pressure. Every pass of a step
        reads the same weather, so the result of the last outdoor air state is kept and returned again for the same
        temperature, humidity and pressure.

        Args:
            conditions: The step's outdoor temperature, relative humidity and station pressure.

        Returns:
            The step's frost conditions.
        """
        key = (
            conditions.temperature_outside_in_celsius,
            conditions.relative_humidity_in_percent,
            conditions.pressure_in_pascal,
        )
        if key != self.frost_conditions_memo_key:
            self.frost_conditions_memo = self.defrost_model.frost_conditions(DefrostAir(*key))
            self.frost_conditions_memo_key = key
        return self.frost_conditions_memo

    def defrost_in_step(
        self, frost: Optional[FrostConditions], start_state: DefrostState, *, running_share: float, evaporator_heat_in_watt: float
    ) -> Tuple[DefrostState, DefrostContribution]:
        """Return the ice state after the step and the defrost share of an air-source machine's step.

        A brine or water source never defrosts. An off machine neither grows ice nor advances an event: its ice and a
        pending reverse cycle wait for the next step in which it heats while the outdoor air stays below 5 °C, and
        clear once the outdoor air reaches 5 °C. At steps up to the part-load threshold (600 s
        by default) the ice-mass model resolves discrete events; above it the EnergyPlus time fraction averages them
        over the time the machine runs. Ice grows with the heat the evaporator takes from the air in the step, the
        heating operation's heat less its electricity, so a machine modulated down collects less frost (owner decision
        of 2026-12-15). The certified SCOP rating never calls this method.

        Args:
            frost: The step's frost conditions, None for a brine or water source.
            start_state: The ice and the running event the step starts with (:meth:`defrost_at_step_start`).
            running_share: The fraction of the step the compressor runs to heat, from 0 to 1.
            evaporator_heat_in_watt: The heat the step's defrost-free operation takes from the outdoor air, averaged
                over the step, in W (:attr:`HeatPumpOperation.heat_from_ambient_in_watt`).

        Returns:
            The ice state at the end of the step and the step's defrost contribution.
        """
        if frost is None:
            return start_state, DefrostContribution.none()
        if running_share <= 0.0:
            if not self.my_simulation_parameters.runs_part_load():
                return (
                    self.defrost_model.passively_melted(
                        start_state, frost.outdoor_temperature_in_celsius, running=False
                    ),
                    DefrostContribution.none(),
                )
            return start_state, DefrostContribution.none()
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        if self.my_simulation_parameters.runs_part_load():
            return start_state, self.defrost_model.coarse_step(
                frost=frost,
                evaporator_heat_in_watt=evaporator_heat_in_watt,
                running_share=running_share,
                duration_in_seconds=seconds_per_timestep,
            )
        return self.defrost_model.fine_step(
            state=start_state, frost=frost, evaporator_heat_in_watt=evaporator_heat_in_watt, duration_in_seconds=seconds_per_timestep
        )

    def space_heating_power_range_in_watt(
        self, stsv: SingleTimeStepValues, conditions: "HeatPumpStepConditions"
    ) -> SpaceHeatingPowerRange:
        """Return the compressor's space-heating electricity at full and at minimum load at the step's start temperatures, in W.

        The full load is a whole space-heating step at the machine's operating point at the nominal lift (5 K), at the step's
        source and ambient temperatures and with the space-heating buffer's start-of-step temperature as the return,
        shared between the compressor and the backup rod as the heat pump shares a full-load step
        (:meth:`rod_assisted_heating`); the range takes the compressor's share only: its heat over its Carnot-efficiency
        COP. The minimum load is the configured minimum thermal power at the same COP
        (:meth:`minimum_load_electrical_power_in_watt`). Without a buffer wired to
        ``SpaceHeatingStorageTemperatureAtStartOfStepInCelsius`` the return the heat pump reads in this pass stands in
        for the start temperature.

        Why the compressor only: the controller turns the energy manager's power target into a part-load ratio with
        the full load, and the compressor's electricity is what scales with that ratio; the rod runs only where the
        compressor falls short and draws its own electricity on its own port (``ElectricalInputPowerHeatingRod``),
        which the energy manager's heat-pump channels do not count either. Why the start temperatures: the energy
        manager decides on these values and the space-heating controller turns its power target into a ratio with
        them. Taken at the temperatures of each pass, they would move with the heat pump's own run within the step,
        and the decisions with them. Since none of the three temperatures moves within a step, the range is computed
        once per step and the later passes take the memo (:attr:`space_heating_power_range_memo`).

        Args:
            stsv: The step's values, to read the buffer's start temperature from.
            conditions: The temperatures the heat pump reads in this step.

        Returns:
            The compressor's full-load and minimum-load space-heating electricity, in W.
        """
        if self.space_heating_storage_start_temperature_channel.source_output is not None:
            start_temperature_in_celsius = stsv.get_input_value(self.space_heating_storage_start_temperature_channel)
        else:
            start_temperature_in_celsius = conditions.space_heating_return_temperature_in_celsius
        key = (conditions.source_temperature_in_celsius, conditions.ambient_temperature_in_celsius, start_temperature_in_celsius)
        memo = self.space_heating_power_range_memo
        if memo is not None and memo[0] == key:
            return memo[1]
        full_load = self.full_load_heating(
            conditions,
            return_temperature_in_celsius=start_temperature_in_celsius,
            compressor_maximal_outlet_temperature_in_celsius=(
                self.config.maximal_space_heating_supply_temperature_in_celsius
            ),
        )
        power_range = SpaceHeatingPowerRange(
            full_load_electrical_power_in_watt=full_load.compressor_electrical_power_in_watt,
            minimum_load_electrical_power_in_watt=self.minimum_load_electrical_power_in_watt(
                full_load_electrical_power_in_watt=full_load.compressor_electrical_power_in_watt,
                full_load_thermal_power_in_watt=full_load.compressor_thermal_power_in_watt,
                minimum_thermal_power_in_watt=self.minimum_thermal_output_power_in_watt,
            ),
        )
        self.space_heating_power_range_memo = (key, power_range)
        return power_range

    def full_load_heating(
        self,
        conditions: "HeatPumpStepConditions",
        *,
        return_temperature_in_celsius: float,
        compressor_maximal_outlet_temperature_in_celsius: float,
    ) -> "RodAssistedHeating":
        """Return a whole heating step at the compressor's nominal-lift operating point for one circuit's return.

        The compressor is evaluated at the step's source temperature and an outlet :attr:`NOMINAL_LIFT_IN_KELVIN`
        above the reference return (:meth:`compressor_result`), and the step at part-load ratio 1 is shared between
        the compressor and the rod (:meth:`rod_assisted_heating`). The space-heating power range takes it at the
        buffer's start-of-step temperature with the configured space-heating supply limit, and a hot-water start's
        loss takes it at the tank's return with the hot-water compressor cap.

        The reference return is the circuit's return, at most one nominal lift below the compressor's maximal outlet.
        So the full load of a buffer close to that outlet, or above it, is the full load at the outlet itself. For
        example, with a 75 °C limit returns of 70 °C, 74 °C and 76 °C all give the full load at a 75 °C outlet. Why:
        the energy manager turns a power target into a share of this value, so it must neither fall to 0 W nor jump
        while the buffer warms up to the limit. The rod therefore never runs in this step.

        Args:
            conditions: The step's temperatures.
            return_temperature_in_celsius: The circuit's return temperature, in °C.
            compressor_maximal_outlet_temperature_in_celsius: The compressor's maximal outlet for the mode, in °C.

        Returns:
            The full-load step's heat and electricity of the compressor.
        """
        reference_return_in_celsius = min(
            return_temperature_in_celsius,
            compressor_maximal_outlet_temperature_in_celsius - self.NOMINAL_LIFT_IN_KELVIN,
        )
        results = self.compressor_result(
            conditions,
            outlet_temperature_in_celsius=reference_return_in_celsius + self.NOMINAL_LIFT_IN_KELVIN,
            mode=1,
        )
        # Flow that carries the compressor's full-load capacity over the rated 5 K lift, so the full-load
        # operating point reflects the compressor's actual capacity rather than capping at m_dot_ref * c * 5 K.
        full_capacity_flow_in_kg_per_second = results.thermal_power_in_watt / (
            hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * self.NOMINAL_LIFT_IN_KELVIN
        )
        return self.rod_assisted_heating(
            conditions,
            results,
            RodHeatingCircuit(
                part_load_ratio=1.0,
                mass_flow_in_kg_per_second=full_capacity_flow_in_kg_per_second,
                return_temperature_in_celsius=reference_return_in_celsius,
                required_outlet_temperature_in_celsius=results.outlet_temperature_in_celsius,
                required_outlet_temperature_without_raise_in_celsius=results.outlet_temperature_in_celsius,
            ),
            compressor_maximal_outlet_temperature_in_celsius=compressor_maximal_outlet_temperature_in_celsius,
        )

    @staticmethod
    def minimum_load_electrical_power_in_watt(
        *, full_load_electrical_power_in_watt: float, full_load_thermal_power_in_watt: float, minimum_thermal_power_in_watt: float
    ) -> float:
        """Return the electricity a compressor draws at its minimum thermal power, at its full-load COP, in W.

        The minimum load is the minimum thermal power over the full-load COP: the full-load electricity times the share
        of the minimum in the full-load heat, at most 1. For example, 6,000 W of heat for 1,500 W of electricity and a
        minimum of 1,800 W give 450 W; a minimum of 8,000 W, above the full load, gives the full 1,500 W. A machine
        that gives no heat at full load has no smaller load either, and its full-load electricity is returned.

        Args:
            full_load_electrical_power_in_watt: The compressor's electricity at full load, in W, zero or positive.
            full_load_thermal_power_in_watt: The compressor's heat at full load, in W.
            minimum_thermal_power_in_watt: The configured minimum thermal power, in W, zero or positive.

        Returns:
            The electricity at the minimum load, in W, between 0 and the full-load electricity.

        Raises:
            ValueError: If the full-load electricity or the minimum thermal power is negative.
        """
        if full_load_electrical_power_in_watt < 0.0 or minimum_thermal_power_in_watt < 0.0:
            raise ValueError(
                "The heat pump's full-load electricity and minimum thermal power must not be negative, got "
                f"{full_load_electrical_power_in_watt} W and {minimum_thermal_power_in_watt} W."
            )
        if full_load_thermal_power_in_watt <= 0.0:
            return full_load_electrical_power_in_watt
        share_of_full_load = min(1.0, minimum_thermal_power_in_watt / full_load_thermal_power_in_watt)
        return share_of_full_load * full_load_electrical_power_in_watt

    def space_heating_actual_ratio(
        self, stsv: SingleTimeStepValues, *, on_off: float, on_off_space_heating: float, hot_water_ratio: float
    ) -> float:
        """Return the actual ratio, the fraction of the step the space-heating or cooling charge runs.

        A space-heating or a cooling step the controller commands runs the requested ratio; a step the heat pump keeps
        running against its controller (its minimum running time) runs the whole step, 1. Above the part-load threshold,
        when a partial hot-water charge (``on_off == 2``, ``hot_water_ratio < 1``) leaves part of the step free and the
        space-heating controller requests cooling (``on_off_space_heating == -1``), cooling runs up to the remaining
        share ``1 - hot_water_ratio`` sequentially inside the same coarse step. Any other mode runs 0. For example, a
        request of 0.8 beside a hot-water charge of 0.4 cools for 0.6 of the step.

        Args:
            stsv: The step's values, to read the requested ratio from.
            on_off: The mode the heat pump runs after its minimum times: 1 space heating, 2 hot water, -1 cooling, 0 off.
            on_off_space_heating: The space-heating controller's signal, 1 for heating, -1 for cooling.
            hot_water_ratio: The fraction of the step the hot-water charge runs (:meth:`hot_water_actual_ratio`).

        Returns:
            The actual ratio, from 0 to 1.

        Raises:
            ValueError: If the controller sent a ratio outside [0, 1].
        """
        if on_off == 1:
            return self.space_heating_part_load_command.requested_ratio(stsv) if on_off_space_heating == 1 else 1.0
        if on_off == -1:
            return self.space_heating_part_load_command.requested_ratio(stsv) if on_off_space_heating == -1 else 1.0
        if on_off == 2 and on_off_space_heating == -1 and self.my_simulation_parameters.runs_part_load():
            return min(self.space_heating_part_load_command.requested_ratio(stsv), 1.0 - hot_water_ratio)
        return 0.0

    def hot_water_actual_ratio(self, stsv: SingleTimeStepValues, *, on_off: float, on_off_dhw: float) -> float:
        """Return the actual hot-water ratio, the fraction of the step the hot-water charge runs.

        A hot-water step the hot-water controller commands runs the requested ratio; a hot-water step the heat pump
        keeps running against its controller (its minimum running time) runs the whole step, 1; a step in any other
        mode, or a heat pump without hot-water preparation, runs 0. For example, a heat pump charging the cylinder
        whose controller sends 0.4 runs 0.4 of the step.

        Args:
            stsv: The step's values, to read the requested ratio from.
            on_off: The mode the heat pump runs after its minimum times, 2 for hot water.
            on_off_dhw: The hot-water controller's signal, 2 for a charge.

        Returns:
            The actual ratio, from 0 to 1.

        Raises:
            ValueError: If the controller sent a ratio outside [0, 1].
        """
        if on_off != 2 or not self.with_domestic_hot_water_preparation:
            return 0.0
        if on_off_dhw == 2:
            return self.hot_water_part_load_command.requested_ratio(stsv)
        return 1.0

    @staticmethod
    def published_mode(*, on_off: float, actual_ratio: float) -> float:
        """Return the mode the heat pump ran in, for its published state, timers, counters and KPIs only.

        Bookkeeping, not control. Above the part-load threshold the space-heating controller stays in heating while
        the buffer needs no charge and requests a ratio of 0; the heat pump then runs nothing, so the published track
        counts the step as off: ``OnOffStateHeatpump`` is 0, the published ``TimeOff`` grows, ``TimeOnHeating``
        restarts, and the next charge counts as a new start. A ratio between 0 and 1 counts as a whole step of heating,
        since the heat pump did run in it. The control track keeps the mode ``on_off``: the minimum running and idle
        times and everything else that decides what the machine does read it, so a ratio-0 step neither locks the
        machine off for its minimum idle time nor ends its minimum running time; a real machine would not stop for
        an hour because one step needed no charge. At and below the threshold the ratio is 1 whenever the heat pump
        heats, so both modes are the same there. A cooling step (-1) follows the same rule: its ratio comes from the
        same controller's lowering rule, and at ratio 0 it runs nothing. For example, mode 1 at ratio 0 gives 0, mode
        1 at ratio 0.3 gives 1, mode -1 at ratio 0 gives 0 and mode 2 (hot water) at ratio 0 gives 2.

        Args:
            on_off: The control mode, after the minimum times: 1 space heating, 2 hot water, -1 cooling, 0 off.
            actual_ratio: The actual space-heating or cooling part-load ratio (:meth:`space_heating_actual_ratio`).

        Returns:
            The published mode.
        """
        if on_off in (1, -1) and actual_ratio == 0.0:
            return 0
        return on_off

    def step_conditions(self, stsv: SingleTimeStepValues) -> "HeatPumpStepConditions":
        """Return the temperatures the heat pump reads in this step: source, ambient, returns and set points.

        Each set point comes twice from its controller: with the energy manager's raise and without it. Without
        hot-water preparation the hot-water return is 0 °C, the value its idle outputs have always carried, and both
        hot-water set temperatures are None.

        Raises:
            ValueError: If an air-source machine's source, ambient and defrost temperatures differ: they all read the
                same hourly outdoor air, and a custom setup that wires one to another source, such as the daily mean,
                must fail instead of running a mixed weather.
        """
        with_hot_water = self.with_domestic_hot_water_preparation
        return HeatPumpStepConditions(
            source_temperature_in_celsius=stsv.get_input_value(self.t_in_primary),
            ambient_temperature_in_celsius=stsv.get_input_value(self.t_amb),
            space_heating_return_temperature_in_celsius=stsv.get_input_value(self.t_in_secondary_space_heating),
            hot_water_return_temperature_in_celsius=(
                stsv.get_input_value(self.t_in_secondary_dhw) if with_hot_water else 0
            ),
            space_heating_set_temperature_in_celsius=stsv.get_input_value(self.set_temperature_hp_space_heating),
            hot_water_supply_set_temperature_in_celsius=(
                stsv.get_input_value(self.supply_temperature_set_for_dhw_in_celsius_channel) if with_hot_water else None
            ),
            space_heating_set_temperature_without_raise_in_celsius=stsv.get_input_value(
                self.set_temperature_without_raise_hp_space_heating
            ),
            hot_water_supply_set_temperature_without_raise_in_celsius=(
                stsv.get_input_value(self.supply_temperature_set_without_raise_in_celsius_channel)
                if with_hot_water
                else None
            ),
            minimal_cooling_supply_temperature_in_celsius=stsv.get_input_value(
                self.cooling_supply_temperature_floor_channel
            ),
            backup_rod_released=(
                stsv.get_input_value(self.backup_rod_released_channel) > 0.5
            ),
            temperature_outside_in_celsius=stsv.get_input_value(self.temperature_outside_channel),
            relative_humidity_in_percent=stsv.get_input_value(self.relative_humidity_outside_channel),
            pressure_in_pascal=stsv.get_input_value(self.pressure_outside_channel),
            hot_water_tank_start_temperature_in_celsius=(
                stsv.get_input_value(self.t_in_secondary_dhw_start_channel)
                if with_hot_water and self.t_in_secondary_dhw_start_channel.source_output is not None
                else None
            ),
            hot_water_tank_end_temperature_in_celsius=(
                stsv.get_input_value(self.t_in_secondary_dhw_end_channel)
                if with_hot_water and self.t_in_secondary_dhw_end_channel.source_output is not None
                else None
            ),
        ).validate_air_source_temperatures(self.defrosts)

    def operation_in_mode(
        self,
        on_off: float,
        conditions: "HeatPumpStepConditions",
        timers: "HeatPumpRunTimers",
        *,
        space_heating_part_load_ratio: float,
        hot_water_part_load_ratio: float,
        frost_capacity_and_cop_factor: float = 1.0,
    ) -> "HeatPumpOperation":
        """Return the heat pump's powers, outlets and flows for one step in the mode ``on_off`` selects.

        1 heats the building, holding the space-heating set point for the space-heating ratio's share of the step, 2
        charges the hot water for the hot-water ratio's share of the step and, above the part-load threshold, cools for
        the space-heating ratio's share of the same step if that ratio is above 0 (:meth:`space_heating_actual_ratio`),
        -1 cools the building (passively through the brine, or actively) for the space-heating ratio's share of the step
        and is idle at ratio 0, 0 is off. ``timers`` say how long the machine has heated or cooled before the step; the
        one of the step's own mode is 0 where a start-up begins. The cooling beside a hot-water charge, or in place of one
        at ratio 0, runs without a start-up of its own: a cooling step that follows one has it.

        Raises:
            ValueError: If ``on_off`` is no known mode.
        """
        if on_off == 1:
            return self.space_heating(
                conditions, timers, part_load_ratio=space_heating_part_load_ratio,
                frost_capacity_and_cop_factor=frost_capacity_and_cop_factor,
            )
        if on_off == 2:
            dhw_op = self.hot_water(
                conditions, timers, part_load_ratio=hot_water_part_load_ratio,
                frost_capacity_and_cop_factor=frost_capacity_and_cop_factor,
            )
            if self.my_simulation_parameters.runs_part_load() and space_heating_part_load_ratio > 0.0:
                cooling = self.cooling(conditions, part_load_ratio=space_heating_part_load_ratio, started_up_share=1.0)
                return HeatPumpOperation.hot_water_and_cooling(hot_water=dhw_op, cooling=cooling)
            return dhw_op
        if on_off == -1:
            if space_heating_part_load_ratio == 0.0:
                # a cooling charge that runs no share of the step is idle: no flow, its outlet its return
                return HeatPumpOperation.idle(conditions)
            running_time_in_seconds = space_heating_part_load_ratio * self.my_simulation_parameters.seconds_per_timestep
            started_up_share = StartUpProfile.thermal_ramp_share(
                elapsed_seconds=timers.time_on_cooling_in_seconds, duration_in_seconds=running_time_in_seconds
            )
            return self.cooling(conditions, part_load_ratio=space_heating_part_load_ratio, started_up_share=started_up_share)
        if on_off == 0:
            return HeatPumpOperation.idle(conditions)
        raise ValueError("Unknown mode for Advanced HPLib On_Off.")

    def cooling(self, conditions: "HeatPumpStepConditions", *, part_load_ratio: float, started_up_share: float) -> "HeatPumpOperation":
        """Return a cooling step: passively through the brine if the heat pump is built for it, else actively with the compressor.

        Args:
            conditions: The step's temperatures.
            part_load_ratio: The fraction of the step the heat pump cools, above 0 and at most 1.
            started_up_share: The share of its steady cooling the machine reaches over that time, from 0 to 1. Passive
                cooling runs no compressor and has no start-up.
        """
        if self.passive_cooling_with_brine:
            return self.passive_cooling(conditions, part_load_ratio=part_load_ratio)
        return self.active_cooling(conditions, part_load_ratio=part_load_ratio, started_up_share=started_up_share)

    def space_heating(
        self,
        conditions: "HeatPumpStepConditions",
        timers: "HeatPumpRunTimers",
        *,
        part_load_ratio: float,
        frost_capacity_and_cop_factor: float = 1.0,
    ) -> "HeatPumpOperation":
        """Return a space-heating step at a part-load ratio: the outlet held at the set point over the nominal flow.

        The machine controls its own outlet, in every arrangement: from the return ``T_ret`` it reads, its set point
        ``T_set``, its nominal flow ``m`` and its minimum output ``P_min``, it aims at ``P = max(m c (T_set - T_ret),
        P_min)``, times its start-up share (:meth:`nominal_flow_operating_point`). The outlet that power gives over the
        nominal flow is the raised one. The compressor is asked for it up to the smaller of its capacity there
        (:meth:`capacity_at_outlet`) and its configured maximal space-heating supply temperature; the backup rod adds
        only the lift the unraised set point needs above that outlet and, while its controller releases it, the unraised
        request's shortfall of capacity (:meth:`rod_assisted_heating`). So while the
        power lies between the minimum output and the capacity, the outlet is the raised set point capped at the
        compressor's limit, or the unraised set point where that lies above the limit and the rod lifts the water to
        it up to its rated power. It lies above the set point while the minimum output overheats the return, and
        below it where the capacity or the supply limit caps the compressor. The step runs the part-load ratio's share
        of that power, at the averaged flow ``r m``, and books the heat the flow carries.

        For example, 0.3723 kg/s, a 33 °C set point and a 31 °C return of a machine that has run for ten minutes ask
        for 3112 W at full start-up and run at 99.5 % of it, an outlet of 32.99 °C. The start-up share covers the time
        the compressor runs in the step (:meth:`CompressorRunningTime.share_of_space_heating_step`): the whole step unless
        the part-load ratio times the power it aims at lies below the minimum output.

        The minimum output is the compressor's alone. So a rod that is not released stays off for a set point within the
        supply limit: with a 75 °C limit, a 74.5 °C return and a 75 °C set point the compressor stops at 75 °C, although its minimum
        output would lift the water further.

        Why the set point and not the rated 5 K lift: an inverter unit modulates its compressor so that its outlet
        reaches the supply its controller asks for, down to its minimum output, and cycles only below it.

        Args:
            conditions: The step's temperatures, with the return and both the raised and the unraised set point.
            timers: How long the machine has been heating before this step.
            part_load_ratio: The fraction of the step the space-heating charge runs, from 0 to 1.
            frost_capacity_and_cop_factor: Dimensionless frost derating factor applied to compressor capacity and COP.

        Returns:
            The step's powers, outlet and flow.
        """
        return_in_celsius = conditions.space_heating_return_temperature_in_celsius
        lift_in_kelvin = max(conditions.space_heating_set_temperature_in_celsius - return_in_celsius, 0.0)
        minimum_in_watt = self.minimum_thermal_output_power_in_watt
        aimed_power_in_watt = self.aimed_thermal_power_in_watt(
            pump=self.secondary_pump, lift_in_kelvin=lift_in_kelvin, minimal_thermal_power_in_watt=minimum_in_watt
        )
        running_time_in_seconds = self.my_simulation_parameters.seconds_per_timestep * CompressorRunningTime.share_of_space_heating_step(
            heat_in_watt=part_load_ratio * aimed_power_in_watt, share_of_full_output=part_load_ratio, minimum_output_in_watt=minimum_in_watt
        )
        started_up_share = StartUpProfile.thermal_ramp_share(
            elapsed_seconds=timers.time_on_heating_in_seconds, duration_in_seconds=running_time_in_seconds
        )
        aimed = self.nominal_flow_operating_point(
            pump=self.secondary_pump, return_temperature_in_celsius=return_in_celsius, lift_in_kelvin=lift_in_kelvin,
            minimal_thermal_power_in_watt=minimum_in_watt, started_up_share=started_up_share,
        )
        aimed_without_raise = self.nominal_flow_operating_point(
            pump=self.secondary_pump, return_temperature_in_celsius=return_in_celsius,
            lift_in_kelvin=max(conditions.space_heating_set_temperature_without_raise_in_celsius - return_in_celsius, 0.0),
            minimal_thermal_power_in_watt=0.0,  # the unraised outlet bounds the rod, which has no minimum output
            started_up_share=started_up_share,
        )
        maximal_outlet_in_celsius = self.config.maximal_space_heating_supply_temperature_in_celsius
        results = self.capacity_at_outlet(
            conditions,
            outlet_temperature_in_celsius=min(aimed.supply_temperature_in_celsius, maximal_outlet_in_celsius),
        )
        heating = self.rod_assisted_heating(
            conditions,
            results,
            RodHeatingCircuit(
                part_load_ratio=part_load_ratio,
                mass_flow_in_kg_per_second=aimed.mass_flow_in_kg_per_second,
                return_temperature_in_celsius=return_in_celsius,
                required_outlet_temperature_in_celsius=aimed.supply_temperature_in_celsius,
                required_outlet_temperature_without_raise_in_celsius=aimed_without_raise.supply_temperature_in_celsius,
            ),
            compressor_maximal_outlet_temperature_in_celsius=maximal_outlet_in_celsius,
            frost_capacity_and_cop_factor=frost_capacity_and_cop_factor,
            capacity_shortfall_released=conditions.backup_rod_released,
        )
        return HeatPumpOperation.space_heating(
            conditions,
            heating=heating,
            compressor_running_share=CompressorRunningTime.share_of_space_heating_step(
                # the steady heat: a start-up reduces the heat of the running time and not the running time
                heat_in_watt=heating.compressor_thermal_power_in_watt / started_up_share if part_load_ratio > 0.0 else 0.0,
                share_of_full_output=heating.compressor_share_of_full_output,
                minimum_output_in_watt=minimum_in_watt,
            ),
            electrical_power_brine_pump_in_watt=self.electrical_input_power_brine_pump_in_watt,
            eer=results.eer,
        )

    def hot_water(
        self,
        conditions: "HeatPumpStepConditions",
        timers: "HeatPumpRunTimers",
        *,
        part_load_ratio: float,
        frost_capacity_and_cop_factor: float = 1.0,
    ) -> "HeatPumpOperation":
        """Return a hot-water step at a part-load ratio: the nominal flow, a 5 K target lift, the outlet capped.

        A hot-water charge holds the nominal 5 K lift at the machine's one minimum output, in every arrangement: it
        runs at full load for the part-load ratio's share of the step, and its controller ends it on the tank's
        temperature. The same sized constant nominal flow as space heating carries the heat.

        Args:
            conditions: The step's temperatures, with the hot-water return and set temperature.
            timers: How long the machine has been heating before this step.
            part_load_ratio: The fraction of the step the hot-water charge runs at full load, from 0 to 1.
            frost_capacity_and_cop_factor: Dimensionless frost derating factor applied to compressor capacity and COP.

        Returns:
            The step's powers, outlet and flow.
        """
        return self.hot_water_at_nominal_flow(
            conditions, timers, part_load_ratio=part_load_ratio, frost_capacity_and_cop_factor=frost_capacity_and_cop_factor
        )

    def compressor_result(
        self, conditions: "HeatPumpStepConditions", *, outlet_temperature_in_celsius: float, mode: int
    ) -> "CompressorResult":
        """Return the calibrated compressor's answer at one outlet, with its capacity, COP or EER and nominal flow.

        The compressor's laws are closed-form in the source, the outdoor and the outlet temperature, so its answer
        is computed at the outlet itself, without a grid, an interpolation or a cache. For example, a 35 °C heating
        outlet evaluates :meth:`CarnotCopHeatPump.heating` directly at A-source/W35 and applies
        :class:`ScopCalibration`.

        Args:
            conditions: The step's temperatures, with the source and the outdoor air.
            outlet_temperature_in_celsius: The water temperature leaving the machine, in °C.
            mode: 1 heating, 2 cooling.

        Returns:
            The compressor's calibrated answer at that outlet.

        Raises:
            ValueError: If ``mode`` is neither heating (1) nor cooling (2).
        """
        if mode == 1:
            return self.scop_calibration.apply(
                self.heatpump.heating(
                    source_temperature_in_celsius=conditions.source_temperature_in_celsius,
                    outlet_temperature_in_celsius=outlet_temperature_in_celsius,
                )
            )
        if mode == 2:
            return self.heatpump.cooling(
                outdoor_temperature_in_celsius=conditions.ambient_temperature_in_celsius,
                outlet_temperature_in_celsius=outlet_temperature_in_celsius,
            )
        raise ValueError(f"The heat pump has a heating (1) and a cooling (2) mode, got {mode}.")

    def capacity_at_outlet(
        self, conditions: "HeatPumpStepConditions", *, outlet_temperature_in_celsius: float
    ) -> "CompressorResult":
        """Return the compressor's thermal capacity and COP at the step's source and a space-heating outlet.

        The capacity law and the Carnot-efficiency COP depend on the source and the outlet only, not on the return,
        so the answer is evaluated at the outlet itself. Two lifts at one return are two outlets and get two
        capacities. For example, at 2 °C outside an outlet of 35 °C gives the capacity at A2/W35.

        Args:
            conditions: The step's temperatures.
            outlet_temperature_in_celsius: The outlet the compressor is asked for, in °C.

        Returns:
            The compressor's answer at that outlet.
        """
        return self.compressor_result(conditions, outlet_temperature_in_celsius=outlet_temperature_in_celsius, mode=1)

    def hot_water_at_nominal_flow(
        self,
        conditions: "HeatPumpStepConditions",
        timers: "HeatPumpRunTimers",
        *,
        part_load_ratio: float,
        frost_capacity_and_cop_factor: float = 1.0,
    ) -> "HeatPumpOperation":
        """Return a hot-water step in every arrangement: the nominal flow, a 5 K target lift, the outlet capped.

        The outlet follows from the target power at the nominal flow (:meth:`nominal_flow_operating_point`) and is
        capped at the lower of the maximal hot-water supply and the controller's raised set temperature; the unraised
        set temperature gets the same cap. The compressor's capacity and COP are evaluated at that capped outlet
        (:meth:`compressor_result`); above the part-load threshold a step that warms the tank, at an outlet the compressor
        reaches alone, takes the COP along the tank's rise instead (:meth:`ScopCalibration.cop_while_the_tank_warms`).
        The compressor and the backup rod deliver the raised outlet
        (:meth:`rod_assisted_heating`) for the part-load ratio's share of the step, the rod only for a shortfall
        against the unraised one, and the heat pump books the heat the averaged flow carries.

        Args:
            conditions: The step's temperatures, with the hot-water return and both supply set temperatures.
            timers: How long the machine has been heating before this step, for its start-up share.
            part_load_ratio: The fraction of the step the charge runs at full load, from 0 to 1.
            frost_capacity_and_cop_factor: Dimensionless frost derating factor applied to compressor capacity and COP.

        Returns:
            The step's powers, outlet and flow.
        """
        return_in_celsius = conditions.hot_water_return_temperature_in_celsius
        started_up_share = StartUpProfile.thermal_ramp_share(
            elapsed_seconds=timers.time_on_heating_in_seconds, duration_in_seconds=part_load_ratio * self.my_simulation_parameters.seconds_per_timestep,
        )
        pumped = self.nominal_flow_operating_point(
            pump=self.secondary_pump, return_temperature_in_celsius=return_in_celsius, lift_in_kelvin=self.NOMINAL_LIFT_IN_KELVIN,
            minimal_thermal_power_in_watt=self.minimum_thermal_output_power_in_watt, started_up_share=started_up_share,
        )
        assert conditions.hot_water_supply_set_temperature_in_celsius is not None
        assert conditions.hot_water_supply_set_temperature_without_raise_in_celsius is not None
        outlet_in_celsius = hydronics.capped_hot_water_supply_temperature_c(
            unthrottled_supply_c=pumped.supply_temperature_in_celsius,
            return_c=return_in_celsius,
            maximal_supply_c=self.config.maximal_dhw_supply_temperature_in_celsius,
            set_supply_c=conditions.hot_water_supply_set_temperature_in_celsius,
        )
        outlet_without_raise_in_celsius = hydronics.capped_hot_water_supply_temperature_c(
            unthrottled_supply_c=pumped.supply_temperature_in_celsius,
            return_c=return_in_celsius,
            maximal_supply_c=self.config.maximal_dhw_supply_temperature_in_celsius,
            set_supply_c=conditions.hot_water_supply_set_temperature_without_raise_in_celsius,
        )
        results = self.compressor_result(conditions, outlet_temperature_in_celsius=outlet_in_celsius, mode=1)
        max_compressor_outlet = self.maximal_outlet_temperature_for_dhw_in_celsius()
        # In a long step the tank warms by many kelvin, so one COP at the step's mean temperature books too much
        # electricity. Where the rod helps, the compressor stops at its own limit and has one outlet anyway.
        if (
            self.my_simulation_parameters.runs_part_load()
            and conditions.hot_water_tank_start_temperature_in_celsius is not None
            and conditions.hot_water_tank_end_temperature_in_celsius is not None
            and conditions.hot_water_tank_end_temperature_in_celsius > conditions.hot_water_tank_start_temperature_in_celsius
            and outlet_in_celsius <= max_compressor_outlet
        ):
            cop = self.scop_calibration.cop_while_the_tank_warms(
                self.heatpump.source_type,
                source_temperature_in_celsius=conditions.source_temperature_in_celsius,
                start_temperature_in_celsius=conditions.hot_water_tank_start_temperature_in_celsius,
                end_temperature_in_celsius=conditions.hot_water_tank_end_temperature_in_celsius,
                lift_in_kelvin=max(pumped.supply_temperature_in_celsius - return_in_celsius, 0.0),
                supply_limit_in_celsius=min(conditions.hot_water_supply_set_temperature_in_celsius, max_compressor_outlet),
            )
            results = results._replace(cop=cop, electrical_power_in_watt=results.thermal_power_in_watt / cop)
        heating = self.rod_assisted_heating(
            conditions,
            results,
            RodHeatingCircuit(
                part_load_ratio=part_load_ratio,
                mass_flow_in_kg_per_second=pumped.mass_flow_in_kg_per_second,
                return_temperature_in_celsius=return_in_celsius,
                required_outlet_temperature_in_celsius=outlet_in_celsius,
                required_outlet_temperature_without_raise_in_celsius=outlet_without_raise_in_celsius,
            ),
            compressor_maximal_outlet_temperature_in_celsius=max_compressor_outlet,
            frost_capacity_and_cop_factor=frost_capacity_and_cop_factor,
        )
        return HeatPumpOperation.hot_water(
            conditions,
            heating=heating,
            compressor_running_share=heating.compressor_share_of_full_output,
            electrical_power_brine_pump_in_watt=self.electrical_input_power_brine_pump_in_watt,
            eer=results.eer,
        )

    def passive_cooling(self, conditions: "HeatPumpStepConditions", *, part_load_ratio: float) -> "HeatPumpOperation":
        """Return a passive cooling step through the brine: the nominal flow cooled by up to 5 K, no compressor.

        As in :meth:`active_cooling`, the outlet lies 5 K below the circuit's return, but not below the space-heating
        controller's condensation floor, and a return at or below the floor gets no lift instead of being heated. When
        the buffer is cold enough is the controller's decision, not the machine's: an outlet held at the controller's
        switch-off temperature would only creep towards it and never end the charge. Only the brine pump draws
        electricity, so the COP is 0 and the EER is 1. The step runs the part-load ratio's share of that flow, heat and
        pump electricity.

        Args:
            conditions: The step's temperatures, with the return and the condensation floor.
            part_load_ratio: The fraction of the step the cooling charge runs, from 0 to 1.

        Returns:
            The step's powers, outlet and flow.
        """
        return_in_celsius = conditions.space_heating_return_temperature_in_celsius
        outlet_in_celsius = self.cooling_outlet_temperature_in_celsius(
            return_temperature_in_celsius=return_in_celsius,
            unguarded_outlet_temperature_in_celsius=return_in_celsius - self.NOMINAL_LIFT_IN_KELVIN,
            minimal_cooling_supply_temperature_in_celsius=conditions.minimal_cooling_supply_temperature_in_celsius,
        )
        thermal_power_in_watt = part_load_ratio * hydronics.circuit_power_w(
            mass_flow_kg_per_s=self.m_dot_ref, t_supply_c=outlet_in_celsius, t_return_c=return_in_celsius
        )
        return HeatPumpOperation.cooling(
            conditions,
            thermal_power_in_watt=thermal_power_in_watt,
            electrical_power_cooling_in_watt=0.0,
            electrical_power_brine_pump_in_watt=part_load_ratio * self.electrical_input_power_brine_pump_in_watt,
            cop=0,
            eer=1,
            outlet_temperature_in_celsius=outlet_in_celsius,
            mass_flow_in_kg_per_second=part_load_ratio * self.m_dot_ref,
            compressor_running_share_for_cooling=0.0,
        )

    def active_cooling(
        self, conditions: "HeatPumpStepConditions", *, part_load_ratio: float, started_up_share: float
    ) -> "HeatPumpOperation":
        """Return an active cooling step: the nominal flow and guarded outlet, at the Carnot-efficiency EER.

        The machine aims 5 K below the circuit's return and guards that outlet against the space-heating controller's
        condensation floor; a return at or below the floor leaves no lift. While it starts it reaches only the started-up
        share of that lift: with a 22 °C return and a 19 °C floor the outlet is 19 °C, and 21.36 °C in the first minute.
        The compressor's Carnot-efficiency EER is evaluated directly at that outlet (:meth:`compressor_result`). The circuit's
        water carries the heat drawn, which is negative, and the compressor's electricity is that heat over its EER
        (:meth:`active_cooling_electrical_power_in_watt`). The step runs the part-load ratio's share of that flow,
        heat, compressor electricity and brine pump electricity.

        Args:
            conditions: The step's temperatures, with the return and the condensation floor.
            part_load_ratio: The fraction of the step the cooling charge runs, from 0 to 1.
            started_up_share: The share of its steady cooling the machine delivers, from 0 to 1; 1 after its start-up.

        Returns:
            The step's powers, outlet and flow.

        Raises:
            ValueError: If the share lies outside 0 to 1, which would cool below the condensation floor.
        """
        if not 0.0 <= started_up_share <= 1.0:
            raise ValueError(f"The started-up share of a step lies from 0 to 1, got {started_up_share!r}.")
        return_in_celsius = conditions.space_heating_return_temperature_in_celsius
        steady_outlet_in_celsius = self.cooling_outlet_temperature_in_celsius(
            return_temperature_in_celsius=return_in_celsius,
            unguarded_outlet_temperature_in_celsius=return_in_celsius - self.NOMINAL_LIFT_IN_KELVIN,
            minimal_cooling_supply_temperature_in_celsius=conditions.minimal_cooling_supply_temperature_in_celsius,
        )
        outlet_in_celsius = started_up_share * steady_outlet_in_celsius + (1.0 - started_up_share) * return_in_celsius
        results = self.compressor_result(conditions, outlet_temperature_in_celsius=outlet_in_celsius, mode=2)
        thermal_power_in_watt = part_load_ratio * hydronics.circuit_power_w(
            mass_flow_kg_per_s=results.mass_flow_in_kg_per_second,
            t_supply_c=outlet_in_celsius,
            t_return_c=return_in_celsius,
        )
        return HeatPumpOperation.cooling(
            conditions,
            thermal_power_in_watt=thermal_power_in_watt,
            electrical_power_cooling_in_watt=self.active_cooling_electrical_power_in_watt(
                thermal_power_in_watt=thermal_power_in_watt, eer=results.eer
            ),
            electrical_power_brine_pump_in_watt=part_load_ratio * self.electrical_input_power_brine_pump_in_watt,
            cop=results.cop,
            eer=results.eer,
            outlet_temperature_in_celsius=outlet_in_celsius,
            mass_flow_in_kg_per_second=part_load_ratio * results.mass_flow_in_kg_per_second,
            compressor_running_share_for_cooling=part_load_ratio if thermal_power_in_watt < 0.0 else 0.0,
        )

    @staticmethod
    def stepped_energy_totals(
        *,
        operation: "HeatPumpOperation",
        state: "MoreAdvancedHeatPumpHPLibState",
        seconds_per_timestep: int,
        start_up_loss: StartUpLossEnergyByMode,
    ) -> "HeatPumpEnergyTotals":
        """Return the step's thermal and electrical energies in Wh and the running totals after the step.

        Each energy is its power times the step length. A thermal running total grows by its step's heat in a heating
        or idle step, net of what a reverse-cycle defrost draws out of the circuit, and by the magnitude of the heat in
        a cooling step, so a cooling step's negative heat counts towards it and a defrost's draw does not count as
        delivered; the mode decides (:attr:`HeatPumpOperation.cools`), not the sign. An electrical running total grows
        by its step's energy. The start-up loss enters the electrical total and the electricity of the step's mode. For
        example, 1,000 W of space-heating compressor electricity over 900 s and a start-up loss of 36 kJ give 260 Wh of
        space heating and 260 Wh in all.

        Args:
            operation: The step's powers, without the start-up loss.
            state: The heat pump's state at the start of the step, with the totals so far.
            seconds_per_timestep: The step length, in s.
            start_up_loss: The start-up loss of the step, under the step's mode, in J.

        Returns:
            The step's energies and the totals after it.
        """
        return HeatPumpEnergyTotals.after_step(
            operation=operation,
            seconds_per_timestep=seconds_per_timestep,
            seconds_per_hour=hydronics.UnitConversion.JOULES_PER_WATT_HOUR,
            start_up_loss_total_in_joule=start_up_loss.total_in_joule,
            start_up_loss_space_heating_in_joule=start_up_loss.space_heating_in_joule,
            start_up_loss_hot_water_in_joule=start_up_loss.hot_water_in_joule,
            previous_cumulative_thermal_total_in_watt_hour=state.cumulative_thermal_energy_tot_in_watt_hour,
            previous_cumulative_thermal_space_heating_in_watt_hour=state.cumulative_thermal_energy_space_heating_in_watt_hour,
            previous_cumulative_thermal_hot_water_in_watt_hour=state.cumulative_thermal_energy_dhw_in_watt_hour,
            previous_cumulative_electrical_total_in_watt_hour=state.cumulative_electrical_energy_tot_in_watt_hour,
            previous_cumulative_electrical_space_heating_in_watt_hour=state.cumulative_electrical_energy_space_heating_in_watt_hour,
            previous_cumulative_electrical_hot_water_in_watt_hour=state.cumulative_electrical_energy_dhw_in_watt_hour,
        )

    @staticmethod
    def starts_from_standstill(*, on_off: float, control_on_off: float, state: "MoreAdvancedHeatPumpHPLibState") -> bool:
        """Return whether the machine starts in this step from off, as its counters and its start-up see it.

        It does where the step before ran nothing and this one runs, with one exception: space heating that goes on after
        a space-heating step at ratio 0, within one heating run of the control track. Above the part-load threshold the
        machine cycles inside such steps, and its controller estimates those starts. For example, hot water after a
        space-heating step at ratio 0 is a start, and space heating after the same step is none.

        Args:
            on_off: The published mode of this step: 1 space heating, 2 hot water, -1 cooling, 0 off.
            control_on_off: The control mode of this step, after the minimum times.
            state: The state before the step, with both modes of the step before.

        Returns:
            Whether the step is a start.
        """
        resumes_space_heating = state.on_off_previous == 1 and control_on_off == 1
        return state.published_on_off_previous == 0 and on_off != 0 and not resumes_space_heating

    @staticmethod
    def switch_counters(
        *, on_off: float, control_on_off: float, state: "MoreAdvancedHeatPumpHPLibState", commanded_starts: int, hot_water_starts: int
    ) -> "HeatPumpSwitchCounters":
        """Return the space-heating, hot-water and on/off switch counters after a step, on the published track.

        A counter grows by one when the machine enters its mode in this step: space heating or hot water from any
        other mode, and on from off. The counters count what the machine ran, so both the mode of this step and the
        mode before it are published modes (:meth:`published_mode`), with one exception: space heating resumed after
        a space-heating step at ratio 0, within one heating run of the control track, is no start of its own. Above
        the part-load threshold the machine cycles inside such steps, and its space-heating controller estimates those
        starts and commands them (``commanded_starts``); they are added to the on/off and the space-heating counters.
        The starts of hot-water charges that follow such a step (``hot_water_starts``) grow the on/off counter alone, since
        the hot-water counter counts the switch already. At and below the threshold both estimates are 0 and no step runs
        at ratio 0. Cooling resumed after a cooling step at ratio 0 counts as a start: no estimate commands cooling
        starts. For example, a machine that was off and heats the building in this step counts one more space-heating
        switch and one more switch on; one that heats again after a step at ratio 0 with 1 commanded start counts one of
        each as well, with 0 commanded starts none.

        Args:
            on_off: The published mode of this step: 1 space heating, 2 hot water, -1 cooling, 0 off.
            control_on_off: The control mode of this step, after the minimum times.
            state: The state before the step, with the counters and both modes of the step before.
            commanded_starts: The starts the space-heating controller estimated for this step, 0 or more.
            hot_water_starts: The starts estimated for hot-water charges that follow a cycling space-heating step, 0 or more.

        Returns:
            The counters after the step.

        Raises:
            ValueError: If the commanded starts are negative.
        """
        if commanded_starts < 0:
            raise ValueError(f"The space-heating controller commands 0 or more compressor starts, got {commanded_starts!r}.")
        previous = state.published_on_off_previous
        starts = MoreAdvancedHeatPumpHPLib.starts_from_standstill(on_off=on_off, control_on_off=control_on_off, state=state)
        return HeatPumpSwitchCounters(
            # from off only a start counts, from hot water or cooling every switch
            space_heating=state.counter_switch_space_heating
            + (1 if on_off == 1 and (starts or previous not in (0, 1)) else 0)
            + commanded_starts,
            hot_water=state.counter_switch_dhw + (1 if previous != on_off and on_off == 2 else 0),
            on_off=state.counter_onoff
            + int(starts)
            + commanded_starts
            + hot_water_starts,
        )

    def publish_primary_side(
        self, stsv: SingleTimeStepValues, on_off: float, conditions: "HeatPumpStepConditions", operation: "HeatPumpOperation"
    ) -> None:
        """Publish the brine or water source circuit of a machine with a primary circuit of its own.

        The source circuit carries the heat taken from the environment at a fixed 5 K difference, or, where the step
        rejects more heat than it takes, the heat rejected at -5 K: the flow is never negative, and the outlet is then
        warmer than the inlet. A step that charges hot water and cools publishes the net of both. While the machine is
        off the circuit moves nothing. ``on_off`` is the published mode (:meth:`published_mode`), so a space-heating step at
        a part-load ratio of 0, which runs nothing, publishes the source circuit idle as well: no flow and 0 K.

        Raises:
            ValueError: If the primary fluid's specific heat is not configured.
        """
        if self.specific_heat_capacity_of_primary_fluid is None:
            raise ValueError("specific heat capacity on primary side has to be a value not none!")
        temperature_difference_primary_side = math.copysign(
            self.PRIMARY_SIDE_TEMPERATURE_DIFFERENCE_IN_KELVIN, operation.thermal_power_from_environment_in_watt
        )
        m_dot_water_primary = operation.thermal_power_from_environment_in_watt / (
            self.specific_heat_capacity_of_primary_fluid * temperature_difference_primary_side
        )
        if on_off == 0:
            temperature_difference_primary_side = 0.0
            m_dot_water_primary = 0.0
        t_out_primary = conditions.source_temperature_in_celsius - temperature_difference_primary_side
        self.state.delta_t_primary_side = temperature_difference_primary_side
        stsv.set_output_value(self.m_dot_water_primary, m_dot_water_primary)
        stsv.set_output_value(self.temp_brine_primary_side_in, conditions.source_temperature_in_celsius)
        stsv.set_output_value(self.temp_brine_primary_side_out, t_out_primary)
        stsv.set_output_value(self.temperature_difference_primary_side, temperature_difference_primary_side)

    #: The temperature difference across the source circuit of a brine or water source machine, in K.
    PRIMARY_SIDE_TEMPERATURE_DIFFERENCE_IN_KELVIN: ClassVar[float] = 5.0

    #: The run timers of a machine that has heated or cooled for a day, in s: its start-up is over to the last digit.
    LONG_AFTER_A_START: ClassVar[HeatPumpRunTimers] = HeatPumpRunTimers(86400, 86400, 0)

    #: How long after hot water the estimate of starts takes space heating for the pause of the same charge, in s: 2 h.
    #: The hot-water controller pauses a charge for 15 min by default, and 120 min is the longest pause the controllers
    #: allow that :class:`~hisim.components.dual_circuit_system.HotWaterPriorityLimit` names with a range of their own.
    #: A longer pause counts as the time between two charges, and a new charge within 2 h as the old one going on.
    LONGEST_PAUSE_OF_A_HOT_WATER_CHARGE_IN_SECONDS: ClassVar[int] = 7200

    def start_up_loss_in_step(
        self, *, on_off: float, conditions: "HeatPumpStepConditions", operation_without_defrost: "HeatPumpOperation",
        steady_operation: "HeatPumpOperation", defrost_share_of_running_time: float, run_timers: "HeatPumpRunTimers",
        estimated_starts: int, space_heating_full_load_electrical_power_in_watt: float,
    ) -> StartUpLossEnergyByMode:
        """Return the electricity of the step's starts that becomes no heat, under the step's mode, in J.

        Hands :meth:`StartUpProfile.start_up_loss_in_joule` the running time and the electricity of the step's heat or
        cooling, and what the same step would draw with the start-up over. A reverse cycle delivers no heat, so none
        comes late in its share of the running time. For example, a machine that has heated for an hour and has no
        estimated start loses nothing.

        Args:
            on_off: The published mode of the step: 1 space heating, 2 hot water, -1 cooling, 0 off.
            conditions: The step's temperatures.
            operation_without_defrost: The step's powers and running shares before a defrost takes its share.
            steady_operation: The same step of a machine whose start-up is over.
            defrost_share_of_running_time: The share of the heating run spent defrosting, from 0 to 1.
            run_timers: How long the machine has heated or cooled before the step; the timer of the step's own mode is 0
                where a start-up begins.
            estimated_starts: The starts estimated inside the step, 0 or more.
            space_heating_full_load_electrical_power_in_watt: The step's ``ElectricalPowerAtFullLoadSpaceHeatingInWatt``.

        Returns:
            The loss, 0 J in a step whose compressor does not run, also where starts were estimated for it.
        """
        cooling = on_off == -1
        elapsed_seconds = run_timers.running_time_in_seconds(cooling=cooling)
        run = operation_without_defrost
        heating_share = 1.0 if cooling else 1.0 - defrost_share_of_running_time
        running_share = run.compressor_running_share_for_cooling if cooling else heating_share * run.compressor_running_share
        if (elapsed_seconds >= StartUpProfile.START_UP_WINDOW_IN_SECONDS and estimated_starts == 0) or running_share == 0.0:
            return StartUpLossEnergyByMode()
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        loss_in_joule = StartUpProfile.start_up_loss_in_joule(
            compressor_control=self.compressor_control, elapsed_seconds=elapsed_seconds,
            running_time_in_seconds=running_share * seconds_per_timestep,
            electrical_power_in_watt=heating_share * run.compressor_electrical_power_in_watt(cooling=cooling),
            steady_electrical_power_in_watt=heating_share * steady_operation.compressor_electrical_power_in_watt(cooling=cooling),
            full_load_electrical_power_in_watt=self.full_load_electrical_power_of_mode_in_watt(
                on_off=on_off, conditions=conditions,
                space_heating_full_load_electrical_power_in_watt=space_heating_full_load_electrical_power_in_watt,
            ),
            estimated_starts=estimated_starts, seconds_per_timestep=seconds_per_timestep,
            minimum_running_time_in_seconds=float(self.minimum_running_time_in_seconds or 0.0) if self.cycling_mode else 0.0,
        )
        return StartUpLossEnergyByMode().plus(mode=on_off, energy_in_joule=loss_in_joule)

    def publish_operation(
        self,
        stsv: SingleTimeStepValues,
        conditions: "HeatPumpStepConditions",
        operation: "HeatPumpOperation",
        *,
        control: "HeatPumpModeTrack",
        published: "HeatPumpModeTrack",
        commanded_starts: int,
        space_heating_full_load_electrical_power_in_watt: float,
        defrost: "DefrostContribution",
        defrost_state: "DefrostState",
        run_timers: "HeatPumpRunTimers",
        operation_without_defrost: "HeatPumpOperation",
        steady_operation: "HeatPumpOperation",
    ) -> None:
        """Publish the step's circuits, powers, energies, totals and counters, and store them in the state.

        The energies and running totals come from :meth:`stepped_energy_totals`, the counters from
        :meth:`switch_counters`. A step within ten minutes after a start, or with estimated starts, also draws the
        electricity of :meth:`start_up_loss_in_step`: it is added to the electricity of the step's mode and so to the
        total, and published as an equal loss on ``StartUpLossPowerInWatt`` (and, without a port, on
        ``ElectricalInputPowerStartUpLoss``).

        The on/off state, ``TimeOnHeating``, ``TimeOnCooling``, ``TimeOff``, the counters and the source circuit's flow come
        from the published track, what the machine ran; the state stores both tracks, and the next step's minimum times read
        only the control track. For example, at 900 s a space-heating step at ratio 0 publishes state 0 and a growing
        ``TimeOff`` while the control track keeps heating.

        Args:
            stsv: The step's values, to publish to.
            conditions: The temperatures the heat pump read in this step.
            operation: The step's powers, outlets and flows, at the actual ratio.
            control: The control mode and its timers after the step.
            published: The published mode and its timers after the step (:meth:`published_mode`).
            commanded_starts: The compressor starts the space-heating controller estimated for this step, 0 or more.
            space_heating_full_load_electrical_power_in_watt: The step's ``ElectricalPowerAtFullLoadSpaceHeatingInWatt``, the
                full load of a start into space heating.
            defrost: What this step defrosted; a reverse cycle counts as running time, not as a start, so neither track changes
                for it.
            defrost_state: The ice and the running event at the end of the step.
            run_timers: How long the machine has heated or cooled before the step; the timer of the step's own mode is 0
                where a start-up begins.
            operation_without_defrost: The step's powers and running shares before a defrost takes its share.
            steady_operation: The same step of a machine whose start-up is over (:meth:`start_up_loss_in_step`).
        """
        # a hot-water step at a ratio of 0 runs nothing, so it starts nothing either
        charges_hot_water = published.on_off == 2 and operation.compressor_running_share > 0.0
        idle_share = self.state.idle_share_before_hot_water if charges_hot_water else 0.0
        hot_water_starts, hot_water_start_fraction = divmod(self.state.hot_water_start_fraction + idle_share, 1.0)
        counters = self.switch_counters(
            on_off=published.on_off, control_on_off=control.on_off, state=self.state, commanded_starts=commanded_starts,
            hot_water_starts=int(hot_water_starts),
        )
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        start_up_loss = self.start_up_loss_in_step(
            on_off=published.on_off, conditions=conditions, operation_without_defrost=operation_without_defrost,
            steady_operation=steady_operation, defrost_share_of_running_time=defrost.share_of_running_time, run_timers=run_timers,
            estimated_starts=commanded_starts + int(hot_water_starts),
            space_heating_full_load_electrical_power_in_watt=space_heating_full_load_electrical_power_in_watt,
        )
        totals = self.stepped_energy_totals(
            operation=operation,
            state=self.state,
            seconds_per_timestep=seconds_per_timestep,
            start_up_loss=start_up_loss,
        )
        if self.group_id in (2, 3, 5, 6):
            self.publish_primary_side(stsv, published.on_off, conditions, operation)

        stsv.set_output_value(self.p_th_space_heating, operation.thermal_power_space_heating_in_watt)
        stsv.set_output_value(self.p_th_tot, operation.total_thermal_power_in_watt)
        stsv.set_output_value(
            self.p_el_space_heating,
            operation.electrical_power_space_heating_in_watt + start_up_loss.space_heating_in_joule / seconds_per_timestep,
        )
        stsv.set_output_value(
            self.p_el_cooling, operation.electrical_power_cooling_in_watt + start_up_loss.cooling_in_joule / seconds_per_timestep
        )
        stsv.set_output_value(self.p_el_brine_pump, operation.electrical_power_brine_pump_in_watt)
        stsv.set_output_value(self.p_el_brine_pump_for_cooling, operation.brine_pump_electrical_power_for_cooling_in_watt)
        stsv.set_output_value(self.p_el_heating_rod, operation.electrical_power_heating_rod_in_watt)
        start_up_loss_power_in_watt = start_up_loss.total_in_joule / seconds_per_timestep
        stsv.set_output_value(self.p_el_start_up_loss, start_up_loss_power_in_watt)
        stsv.set_output_value(self.start_up_loss, start_up_loss_power_in_watt)
        stsv.set_output_value(self.start_up_loss_for_cooling, start_up_loss.cooling_in_joule / seconds_per_timestep)
        stsv.set_output_value(self.p_el_tot, operation.total_electrical_power_in_watt + start_up_loss_power_in_watt)
        stsv.set_output_value(self.cop, operation.cop)
        stsv.set_output_value(self.eer, operation.eer)
        stsv.set_output_value(self.heatpump_state, published.on_off)
        stsv.set_output_value(self.t_in_space_heating, conditions.space_heating_return_temperature_in_celsius)
        stsv.set_output_value(self.t_out_space_heating, operation.outlet_temperature_space_heating_in_celsius)
        stsv.set_output_value(self.m_dot_space_heating, operation.mass_flow_space_heating_in_kg_per_second)
        stsv.set_output_value(self.time_on_heating, published.timers.time_on_heating_in_seconds)
        stsv.set_output_value(self.time_on_cooling, published.timers.time_on_cooling_in_seconds)
        stsv.set_output_value(self.time_off, published.timers.time_off_in_seconds)
        stsv.set_output_value(self.thermal_power_from_environment, operation.thermal_power_from_environment_in_watt)
        stsv.set_output_value(self.heat_from_ambient, operation.heat_from_ambient_in_watt)
        stsv.set_output_value(self.heat_to_ambient, operation.heat_to_ambient_in_watt)
        stsv.set_output_value(self.electricity_lost, operation.electricity_lost_in_watt)
        stsv.set_output_value(self.defrost_heat_to_ambient, operation.defrost_heat_to_ambient_in_watt)
        stsv.set_output_value(
            self.thermal_power_delivered_for_space_heating, max(operation.thermal_power_space_heating_in_watt, 0.0)
        )
        stsv.set_output_value(
            self.thermal_power_drawn_for_cooling,
            max(-operation.thermal_power_space_heating_in_watt - defrost.heat_drawn_from_circuit_in_watt, 0.0) if operation.cools else 0.0,
        )
        stsv.set_output_value(self.thermal_energy_hp_tot_channel, totals.thermal_total_in_watt_hour)
        stsv.set_output_value(self.thermal_energy_hp_space_heating_channel, totals.thermal_space_heating_in_watt_hour)
        stsv.set_output_value(self.electrical_energy_hp_tot_channel, totals.electrical_total_in_watt_hour)
        stsv.set_output_value(self.electrical_energy_hp_space_heating_channel, totals.electrical_space_heating_in_watt_hour)
        stsv.set_output_value(self.cumulative_hp_thermal_energy_tot_channel, totals.cumulative_thermal_total_in_watt_hour)
        stsv.set_output_value(
            self.cumulative_hp_thermal_energy_space_heating_channel, totals.cumulative_thermal_space_heating_in_watt_hour
        )
        stsv.set_output_value(
            self.cumulative_hp_electrical_energy_tot_channel, totals.cumulative_electrical_total_in_watt_hour
        )
        stsv.set_output_value(
            self.cumulative_hp_electrical_energy_space_heating_channel, totals.cumulative_electrical_space_heating_in_watt_hour
        )
        stsv.set_output_value(self.counter_on_off_channel, counters.on_off)
        # Publish the active mode's condenser lift (negative while cooling or pure defrost). During a coarse DHW step
        # that also defrosts on the SH loop, both circuits flow; publish the hot-water lift in mode 2.
        if published.on_off == 2 and operation.mass_flow_hot_water_in_kg_per_second > 0.0:
            delta_t_secondary_side_in_kelvin = (
                operation.outlet_temperature_hot_water_in_celsius - conditions.hot_water_return_temperature_in_celsius
            )
        else:
            delta_t_secondary_side_in_kelvin = (
                operation.outlet_temperature_space_heating_in_celsius
                - conditions.space_heating_return_temperature_in_celsius
            )
        stsv.set_output_value(self.delta_t_hp_secondary_side_channel, delta_t_secondary_side_in_kelvin)
        stsv.set_output_value(self.defrost_heat_from_circuit_channel, defrost.heat_drawn_from_circuit_in_watt)
        stsv.set_output_value(self.defrost_events_channel, self.state.defrost_events + defrost.events)
        stsv.set_output_value(self.defrost_time_channel, self.state.defrost_time_in_seconds + defrost.duration_in_seconds)

        if self.with_domestic_hot_water_preparation:
            stsv.set_output_value(self.p_th_dhw, operation.thermal_power_hot_water_in_watt)
            stsv.set_output_value(
                self.p_el_dhw,
                operation.electrical_power_hot_water_in_watt + start_up_loss.hot_water_in_joule / seconds_per_timestep,
            )
            stsv.set_output_value(self.t_in_dhw, conditions.hot_water_return_temperature_in_celsius)
            stsv.set_output_value(self.t_out_dhw, operation.outlet_temperature_hot_water_in_celsius)
            stsv.set_output_value(self.m_dot_dhw, operation.mass_flow_hot_water_in_kg_per_second)
            stsv.set_output_value(self.thermal_energy_hp_dhw_channel, totals.thermal_hot_water_in_watt_hour)
            stsv.set_output_value(self.electrical_energy_hp_dhw_channel, totals.electrical_hot_water_in_watt_hour)
            stsv.set_output_value(
                self.cumulative_hp_thermal_energy_dhw_channel, totals.cumulative_thermal_hot_water_in_watt_hour
            )
            stsv.set_output_value(
                self.cumulative_hp_electrical_energy_dhw_channel, totals.cumulative_electrical_hot_water_in_watt_hour
            )
            stsv.set_output_value(self.counter_switch_dhw_channel, counters.hot_water)
            stsv.set_output_value(self.counter_switch_space_heating_channel, counters.space_heating)

        self.state.time_on_heating = control.timers.time_on_heating_in_seconds
        self.state.time_on_cooling = control.timers.time_on_cooling_in_seconds
        self.state.time_off = control.timers.time_off_in_seconds
        self.state.on_off_previous = control.on_off
        time_since_hot_water_in_seconds = self.state.time_since_hot_water_in_seconds + seconds_per_timestep
        self.state.time_since_hot_water_in_seconds = 0 if charges_hot_water else time_since_hot_water_in_seconds
        is_no_pause = self.state.time_since_hot_water_in_seconds > self.LONGEST_PAUSE_OF_A_HOT_WATER_CHARGE_IN_SECONDS
        may_cycle = published.on_off == 1 and is_no_pause and self.my_simulation_parameters.runs_part_load()
        self.state.idle_share_before_hot_water = 1.0 - operation.compressor_running_share if may_cycle else 0.0
        self.state.hot_water_start_fraction = hot_water_start_fraction
        self.state.published_time_on_heating = published.timers.time_on_heating_in_seconds
        self.state.published_time_on_cooling = published.timers.time_on_cooling_in_seconds
        self.state.published_time_off = published.timers.time_off_in_seconds
        self.state.published_on_off_previous = published.on_off
        self.state.cumulative_thermal_energy_tot_in_watt_hour = totals.cumulative_thermal_total_in_watt_hour
        self.state.cumulative_thermal_energy_space_heating_in_watt_hour = totals.cumulative_thermal_space_heating_in_watt_hour
        self.state.cumulative_thermal_energy_dhw_in_watt_hour = totals.cumulative_thermal_hot_water_in_watt_hour
        self.state.cumulative_electrical_energy_tot_in_watt_hour = totals.cumulative_electrical_total_in_watt_hour
        self.state.cumulative_electrical_energy_space_heating_in_watt_hour = totals.cumulative_electrical_space_heating_in_watt_hour
        self.state.cumulative_electrical_energy_dhw_in_watt_hour = totals.cumulative_electrical_hot_water_in_watt_hour
        self.state.counter_switch_space_heating = counters.space_heating
        self.state.counter_switch_dhw = counters.hot_water
        self.state.counter_onoff = counters.on_off
        self.state.delta_t_secondary_side = delta_t_secondary_side_in_kelvin
        self.state.defrost = defrost_state
        self.state.defrost_events += defrost.events
        self.state.defrost_time_in_seconds += defrost.duration_in_seconds

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list.

        The electricity for space heating and for hot water, and so the seasonal performance factor, include the
        backup heating rod's electricity in that mode (:meth:`heating_rod_energies_in_kilowatt_hour`); the rod's
        electricity and its share of the heat pump's heat are KPIs of their own. The compressor starts' extra
        electricity over the run is its own KPI, :attr:`START_UP_LOSS_ENERGY_KPI`; the per-mode electricity outputs carry
        it under the mode of the step that draws it, so the electricity for space heating, for hot water and for cooling,
        the SPF, the SEER and the total include it.
        """

        output_heating_energy_in_kilowatt_hour: float = 0.0
        output_cooling_energy_in_kilowatt_hour: float = 0.0
        electrical_energy_for_heating_in_kilowatt_hour: float = 1.0
        electrical_energy_for_cooling_in_kilowatt_hour: float = 1.0
        number_of_heat_pump_starts: Optional[int] = None
        number_of_space_heating_starts: Optional[int] = None
        seasonal_performance_factor: Optional[float] = None
        seasonal_energy_efficiency_ratio: Optional[float] = None
        total_electrical_energy_input_in_kilowatt_hour: Optional[float] = None
        heating_time_in_hours: Optional[float] = None
        cooling_time_in_hours: Optional[float] = None
        return_temperature_list_in_celsius: pd.Series = pd.Series([])
        flow_temperature_list_in_celsius: pd.Series = pd.Series([])
        dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour: Optional[float] = None
        dhw_heat_pump_heating_energy_output_in_kilowatt_hour: Optional[float] = None
        heating_rod_power_in_watt: pd.Series = pd.Series([], dtype=float)
        start_up_loss_energy_in_kilowatt_hour: Optional[float] = None
        on_off_state: pd.Series = pd.Series([], dtype=float)
        counter_on_off: pd.Series = pd.Series([], dtype=float)
        space_heating_thermal_power_in_watt: pd.Series = pd.Series([], dtype=float)
        space_heating_ratio: pd.Series = pd.Series([], dtype=float)
        # a machine without hot-water preparation publishes no hot-water ratio
        hot_water_ratio: pd.Series = pd.Series(0.0, index=postprocessing_results.index)
        cooling_power_drawn_in_watt: pd.Series = pd.Series([], dtype=float)
        defrost_heat_in_watt: pd.Series = pd.Series([], dtype=float)
        defrost_events: pd.Series = pd.Series([], dtype=float)
        defrost_time_in_seconds: pd.Series = pd.Series([], dtype=float)

        list_of_kpi_entries: List[KpiEntry] = []
        for index, output in enumerate(all_outputs):
            if output.component_name == self.component_name:
                if output.field_name == self.ElectricalInputPowerHeatingRod:
                    heating_rod_power_in_watt = postprocessing_results.iloc[:, index]
                if output.field_name == self.ElectricalInputPowerStartUpLoss:
                    start_up_loss_energy_in_kilowatt_hour = KpiHelperClass.compute_total_energy_from_power_timeseries(
                        power_timeseries_in_watt=postprocessing_results.iloc[:, index],
                        time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                    )
                if output.field_name == self.HeatPumpOnOffState:
                    on_off_state = postprocessing_results.iloc[:, index]
                elif output.field_name == self.CounterOnOff:
                    counter_on_off = postprocessing_results.iloc[:, index]
                elif output.field_name == self.ThermalOutputPowerSH and output.load_type == LoadTypes.HEATING:
                    space_heating_thermal_power_in_watt = postprocessing_results.iloc[:, index]
                elif output.field_name == self.ActualPartLoadRatioSh:
                    space_heating_ratio = postprocessing_results.iloc[:, index]
                elif output.field_name == self.ActualPartLoadRatioDhw:
                    hot_water_ratio = postprocessing_results.iloc[:, index]
                elif output.field_name == self.ThermalPowerDrawnForCooling:
                    cooling_power_drawn_in_watt = postprocessing_results.iloc[:, index]
                elif output.field_name == self.ThermalOutputPowerDHW:
                    dhw_heat_pump_heating_power_output_in_watt_series = postprocessing_results.iloc[:, index]
                    dhw_heat_pump_heating_energy_output_in_kilowatt_hour = (
                        KpiHelperClass.compute_total_energy_from_power_timeseries(
                            power_timeseries_in_watt=dhw_heat_pump_heating_power_output_in_watt_series,
                            time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                        )
                    )

                elif output.field_name == self.ElectricalInputPowerSH:
                    # get electrical energie values for heating
                    electrical_energy_for_heating_in_kilowatt_hour = (
                        KpiHelperClass.compute_total_energy_from_power_timeseries(
                            power_timeseries_in_watt=postprocessing_results.iloc[:, index],
                            time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                        )
                    )
                elif output.field_name == self.ElectricalInputPowerDHW:
                    dhw_heat_pump_total_electricity_consumption_in_watt_series = postprocessing_results.iloc[:, index]
                    dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour = (
                        KpiHelperClass.compute_total_energy_from_power_timeseries(
                            power_timeseries_in_watt=dhw_heat_pump_total_electricity_consumption_in_watt_series,
                            time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                        )
                    )

                elif output.field_name == self.ElectricalInputPowerForCooling:
                    # get electrical energie values for cooling
                    electrical_energy_for_cooling_in_kilowatt_hour = (
                        KpiHelperClass.compute_total_energy_from_power_timeseries(
                            power_timeseries_in_watt=postprocessing_results.iloc[:, index],
                            time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
                        )
                    )

                elif output.field_name == self.TemperatureOutputSH:
                    flow_temperature_list_in_celsius = postprocessing_results.iloc[:, index]

                elif output.field_name == self.TemperatureInputSH:
                    return_temperature_list_in_celsius = postprocessing_results.iloc[:, index]
                elif output.field_name == self.DefrostHeatFromCircuitInWatt:
                    defrost_heat_in_watt = postprocessing_results.iloc[:, index]
                elif output.field_name == self.DefrostEvents:
                    defrost_events = postprocessing_results.iloc[:, index]
                elif output.field_name == self.DefrostTimeInSeconds:
                    defrost_time_in_seconds = postprocessing_results.iloc[:, index]

        if not space_heating_thermal_power_in_watt.empty:
            output_heating_energy_in_kilowatt_hour, output_cooling_energy_in_kilowatt_hour = (
                self.space_heating_and_cooling_energies_in_kilowatt_hour(
                    space_heating_thermal_power_in_watt=space_heating_thermal_power_in_watt.to_numpy(dtype=float),
                    on_off_state=on_off_state.to_numpy(dtype=float),
                    seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
                    cooling_power_drawn_in_watt=cooling_power_drawn_in_watt.to_numpy(dtype=float),
                )
            )
        if not counter_on_off.empty:
            number_of_heat_pump_starts = self.heat_pump_starts(counter_on_off.to_numpy(dtype=float))
            if not on_off_state.empty:
                number_of_space_heating_starts = self.space_heating_starts(
                    counter_on_off=counter_on_off.to_numpy(dtype=float), on_off_state=on_off_state.to_numpy(dtype=float)
                )
        if not on_off_state.empty:
            # a long step may charge hot water and cool; its mode says hot water, its cooling heat that it cooled
            cools = (on_off_state == -1) | (cooling_power_drawn_in_watt > 0.0)
            cooling_time_in_hours = float(cools.sum()) * self.my_simulation_parameters.seconds_per_timestep / 3600
            heating_time_in_hours = CompressorRunningTime.heating_time_in_hours(
                on_off_state=on_off_state.to_numpy(dtype=float),
                space_heating_thermal_power_in_watt=space_heating_thermal_power_in_watt.to_numpy(dtype=float),
                space_heating_ratio=space_heating_ratio.to_numpy(dtype=float),
                hot_water_ratio=hot_water_ratio.to_numpy(dtype=float),
                minimum_output_in_watt=self.minimum_thermal_output_power_in_watt,
                seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            )

        # get flow and return temperatures
        if not flow_temperature_list_in_celsius.empty and not return_temperature_list_in_celsius.empty:
            list_of_kpi_entries = self.get_flow_and_return_temperatures(
                flow_temperature_list_in_celsius=flow_temperature_list_in_celsius,
                return_temperature_list_in_celsius=return_temperature_list_in_celsius,
                list_of_kpi_entries=list_of_kpi_entries,
            )
        # the backup rod's electricity belongs to the mode it heated in
        heating_rod_space_heating_in_kilowatt_hour, heating_rod_hot_water_in_kilowatt_hour = (
            self.heating_rod_energies_in_kilowatt_hour(
                heating_rod_power_in_watt=heating_rod_power_in_watt,
                on_off_state=on_off_state,
                seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            )
        )
        electrical_energy_for_heating_in_kilowatt_hour += heating_rod_space_heating_in_kilowatt_hour
        if dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour is not None:
            dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour += heating_rod_hot_water_in_kilowatt_hour
        heating_rod_in_kilowatt_hour = heating_rod_space_heating_in_kilowatt_hour + heating_rod_hot_water_in_kilowatt_hour
        heat_pump_heat_in_kilowatt_hour = output_heating_energy_in_kilowatt_hour + (
            dhw_heat_pump_heating_energy_output_in_kilowatt_hour or 0.0
        )
        heating_rod_share_of_heat_in_percent = (
            100.0 * heating_rod_in_kilowatt_hour / heat_pump_heat_in_kilowatt_hour
            if heat_pump_heat_in_kilowatt_hour > 0.0
            else 0.0
        )
        defrost_heat_in_kilowatt_hour = (
            KpiHelperClass.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=defrost_heat_in_watt,
                time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
            )
            if not defrost_heat_in_watt.empty
            else 0.0
        )
        defrost_share_of_heat_in_percent = (
            100.0 * defrost_heat_in_kilowatt_hour / heat_pump_heat_in_kilowatt_hour
            if heat_pump_heat_in_kilowatt_hour > 0.0
            else 0.0
        )

        # calculate SPF
        if electrical_energy_for_heating_in_kilowatt_hour != 0.0:
            seasonal_performance_factor = (
                output_heating_energy_in_kilowatt_hour / electrical_energy_for_heating_in_kilowatt_hour
            )

        # calculate SEER
        if electrical_energy_for_cooling_in_kilowatt_hour != 0.0:
            seasonal_energy_efficiency_ratio = (
                output_cooling_energy_in_kilowatt_hour / electrical_energy_for_cooling_in_kilowatt_hour
            )

        # calculate total electricty input energy
        total_electrical_energy_input_in_kilowatt_hour = (
            electrical_energy_for_cooling_in_kilowatt_hour + electrical_energy_for_heating_in_kilowatt_hour
        )

        # make kpi entry
        dhw_heatpump_heating_energy_output_entry = KpiEntry(
            name="Heating output energy of DHW heat pump",
            unit="kWh",
            value=dhw_heat_pump_heating_energy_output_in_kilowatt_hour,
            tag=KpiTagEnumClass.HEATPUMP_DOMESTIC_HOT_WATER,
            description=self.component_name,
        )
        list_of_kpi_entries.append(dhw_heatpump_heating_energy_output_entry)

        dhw_heatpump_total_electricity_consumption_entry = KpiEntry(
            name="DHW heat pump total electricity consumption",
            unit="kWh",
            value=dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour,
            tag=KpiTagEnumClass.HEATPUMP_DOMESTIC_HOT_WATER,
            description=self.component_name,
        )
        list_of_kpi_entries.append(dhw_heatpump_total_electricity_consumption_entry)

        # Every start of the machine, into space heating, hot water or cooling. It stays in the group of the
        # component's other machine KPIs (heating and cooling hours, electrical input) rather than opening a group
        # of its own.
        number_of_heat_pump_starts_entry = KpiEntry(
            name="Number of heat pump starts",
            unit="-",
            value=number_of_heat_pump_starts,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(number_of_heat_pump_starts_entry)

        number_of_space_heating_starts_entry = KpiEntry(
            name="Number of space-heating starts",
            unit="-",
            value=number_of_space_heating_starts,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(number_of_space_heating_starts_entry)

        seasonal_performance_factor_entry = KpiEntry(
            name="Seasonal performance factor of SH heat pump",
            unit="-",
            value=seasonal_performance_factor,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(seasonal_performance_factor_entry)

        seasonal_energy_efficiency_entry = KpiEntry(
            name="Seasonal energy efficiency ratio of SH heat pump",
            unit="-",
            value=seasonal_energy_efficiency_ratio,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(seasonal_energy_efficiency_entry)

        heating_output_energy_heatpump_entry = KpiEntry(
            name="Heating output energy of SH heat pump",
            unit="kWh",
            value=output_heating_energy_in_kilowatt_hour,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(heating_output_energy_heatpump_entry)

        cooling_output_energy_heatpump_entry = KpiEntry(
            name="Cooling output energy of SH heat pump",
            unit="kWh",
            value=output_cooling_energy_in_kilowatt_hour,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(cooling_output_energy_heatpump_entry)

        electrical_input_energy_for_heating_entry = KpiEntry(
            name="Electrical input energy for heating of SH heat pump",
            unit="kWh",
            value=electrical_energy_for_heating_in_kilowatt_hour,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(electrical_input_energy_for_heating_entry)

        electrical_input_energy_for_cooling_entry = KpiEntry(
            name="Electrical input energy for cooling of SH heat pump",
            unit="kWh",
            value=electrical_energy_for_cooling_in_kilowatt_hour,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(electrical_input_energy_for_cooling_entry)

        electrical_input_energy_total_entry = KpiEntry(
            name="Total electrical input energy of SH heat pump",
            unit="kWh",
            value=total_electrical_energy_input_in_kilowatt_hour,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(electrical_input_energy_total_entry)

        list_of_kpi_entries.append(
            KpiEntry(
                name=self.HEATING_ROD_ELECTRICITY_KPI,
                unit="kWh",
                value=heating_rod_in_kilowatt_hour,
                tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
                description=self.component_name,
            )
        )
        list_of_kpi_entries.append(
            KpiEntry(
                name=self.HEATING_ROD_SHARE_OF_HEAT_KPI,
                unit="%",
                value=heating_rod_share_of_heat_in_percent,
                tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
                description=self.component_name,
            )
        )
        if self.defrosts:
            list_of_kpi_entries.append(
                KpiEntry(
                    name=self.DEFROST_HEAT_KPI,
                    unit="kWh",
                    value=defrost_heat_in_kilowatt_hour,
                    tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
                    description=self.component_name,
                )
            )
            list_of_kpi_entries.append(
                KpiEntry(
                    name=self.DEFROST_SHARE_OF_HEAT_KPI,
                    unit="%",
                    value=defrost_share_of_heat_in_percent,
                    tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
                    description=self.component_name,
                )
            )
            if self.my_simulation_parameters.runs_part_load():
                defrost_hours = (
                    float(defrost_time_in_seconds.iloc[-1]) / 3600.0 if not defrost_time_in_seconds.empty else 0.0
                )
                list_of_kpi_entries.append(
                    KpiEntry(
                        name=self.DEFROST_TIME_KPI,
                        unit="h",
                        value=defrost_hours,
                        tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
                        description=self.component_name,
                    )
                )
            else:
                number_of_defrosts = int(defrost_events.iloc[-1]) if not defrost_events.empty else 0
                list_of_kpi_entries.append(
                    KpiEntry(
                        name=self.NUMBER_OF_DEFROSTS_KPI,
                        unit="-",
                        value=number_of_defrosts,
                        tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
                        description=self.component_name,
                    )
                )

        list_of_kpi_entries.append(
            KpiEntry(
                name=self.START_UP_LOSS_ENERGY_KPI,
                unit="kWh",
                value=start_up_loss_energy_in_kilowatt_hour,
                tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER,
                description=self.component_name,
            )
        )

        heating_hours_entry = KpiEntry(
            name="Heating hours of SH heat pump",
            unit="h",
            value=heating_time_in_hours,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(heating_hours_entry)

        cooling_hours_entry = KpiEntry(
            name="Cooling hours of SH heat pump",
            unit="h",
            value=cooling_time_in_hours,
            tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            description=self.component_name,
        )
        list_of_kpi_entries.append(cooling_hours_entry)

        return list_of_kpi_entries

    @staticmethod
    def heating_rod_energies_in_kilowatt_hour(
        *, heating_rod_power_in_watt: pd.Series, on_off_state: pd.Series, seconds_per_timestep: int
    ) -> Tuple[float, float]:
        """Return the backup heating rod's electricity in space heating and in hot water over the run, in kWh.

        The rod has one output for both circuits; a step whose published on/off state is 2 heated the hot water, any
        other step with rod electricity the building. For example, 9000 W in a space-heating step and 3000 W in a
        hot-water step at 900 s give 2.25 kWh and 0.75 kWh. Without a rod column (an empty series) both are 0.

        Args:
            heating_rod_power_in_watt: The rod's electricity per step, in W.
            on_off_state: The heat pump's published on/off state per step: 1 space heating, 2 hot water.
            seconds_per_timestep: The step length, in s.

        Returns:
            The rod's electricity in space heating and in hot water, in kWh.
        """
        if heating_rod_power_in_watt.empty:
            return 0.0, 0.0
        power_in_watt = heating_rod_power_in_watt.to_numpy(dtype=float)
        hot_water = on_off_state.to_numpy(dtype=float) == 2
        watt_seconds_per_kilowatt_hour = 3.6e6
        return (
            float(power_in_watt[~hot_water].sum()) * seconds_per_timestep / watt_seconds_per_kilowatt_hour,
            float(power_in_watt[hot_water].sum()) * seconds_per_timestep / watt_seconds_per_kilowatt_hour,
        )

    @staticmethod
    def heat_pump_starts(counter_on_off: np.ndarray) -> int:
        """Return the number of starts of the heat pump in the simulated period, from its published ``CounterOnOff``.

        The counter grows by every start into space heating, hot water or cooling the heat pump counts from its own
        on/off state and, above the part-load threshold, by two estimates: the starts its space-heating controller
        commands for the cycles inside a step, and the starts of hot-water charges that follow such a step more than
        two hours after the last hot water (:meth:`switch_counters`). The starts of the period are the counter's growth from the
        first step to the last, so a start in the first step, which has no idle step before it, is not counted. For
        example, the counter 1, 1, 2, 2, 4 holds three starts.

        Args:
            counter_on_off: The published ``CounterOnOff`` per step.

        Returns:
            The number of starts, 0 for an empty period.
        """
        if counter_on_off.size == 0:
            return 0
        return int(round(counter_on_off[-1] - counter_on_off[0]))

    @staticmethod
    def space_heating_starts(*, counter_on_off: np.ndarray, on_off_state: np.ndarray) -> int:
        """Return the number of space-heating starts of the heat pump, the starts counted in its space-heating steps.

        A space-heating start is a growth of the published ``CounterOnOff`` in a step whose published
        ``OnOffStateHeatpump`` is 1 (space heating): a start from off into space heating, or a start the space-heating
        controller estimated for the cycles inside such a step above the part-load threshold. Starts into hot water (2)
        or cooling (-1) are not counted, and neither is a switch from hot water straight to space heating, since the
        machine did not stop. For example, the states 0, 1, 1, 0, 2, 0, 1, 2, 1 with the counter 0, 1, 1, 1, 2, 2, 3, 3,
        3 hold two space-heating starts and one hot-water start. As for :meth:`heat_pump_starts`, a start in the first
        step is not counted.

        Args:
            counter_on_off: The published ``CounterOnOff`` per step.
            on_off_state: The published ``OnOffStateHeatpump`` per step: 1 space heating, 2 hot water, -1 cooling, 0 off.

        Returns:
            The number of space-heating starts.

        Raises:
            ValueError: If the two series differ in length.
        """
        if counter_on_off.shape != on_off_state.shape:
            raise ValueError(
                f"The start counter and the on/off state cover the same steps, got {counter_on_off.shape[0]} and "
                f"{on_off_state.shape[0]} steps."
            )
        starts_in_step = np.diff(counter_on_off)
        return int(round(float(starts_in_step[on_off_state[1:] == 1].sum())))

    @staticmethod
    def space_heating_and_cooling_energies_in_kilowatt_hour(
        *,
        space_heating_thermal_power_in_watt: np.ndarray,
        on_off_state: np.ndarray,
        seconds_per_timestep: float,
        cooling_power_drawn_in_watt: np.ndarray,
    ) -> Tuple[float, float]:
        """Return the space-heating circuit's net heating energy and its cooling energy over the run, in kWh.

        The published mode decides, never the sign of the heat: every step that is not a cooling step adds its signed heat to the
        heating energy, so the heat a reverse-cycle defrost draws back out of the circuit is subtracted and the heating energy is
        net at every step length; every cooling step adds the magnitude of its heat to the cooling energy. A long step may hold
        hot water and cooling at once; its cooling is known by the power drawn for cooling. For example, at 900 s the heats
        4,000 W, -2,000 W (a whole step of defrost while heating) and -3,000 W in the modes 1, 1 and -1 give 0.5 kWh of heating
        and 0.75 kWh of cooling.

        Args:
            space_heating_thermal_power_in_watt: The published ``ThermalOutputPowerSH`` per step, in W.
            on_off_state: The published ``OnOffStateHeatpump`` per step: 1 space heating, 2 hot water, -1 cooling, 0 off.
            seconds_per_timestep: The step length, in s.
            cooling_power_drawn_in_watt: The published ``ThermalPowerDrawnForCooling`` per step, in W.

        Returns:
            The net heating energy and the cooling energy, in kWh, the second 0 or more.

        Raises:
            ValueError: If the three series differ in length.
        """
        if not space_heating_thermal_power_in_watt.shape == on_off_state.shape == cooling_power_drawn_in_watt.shape:
            raise ValueError(
                "The heating and cooling energies read the mode of every step of the space-heating heat, got "
                f"{space_heating_thermal_power_in_watt.shape[0]} heat values for {on_off_state.shape[0]} modes and "
                f"{cooling_power_drawn_in_watt.shape[0]} values of the heat drawn for cooling."
            )
        cooling = (on_off_state == -1) | (cooling_power_drawn_in_watt > 0.0)
        watt_hours_per_kilowatt_hour = 1000.0 * hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        heating_in_kilowatt_hour = float(space_heating_thermal_power_in_watt[~cooling].sum()) * seconds_per_timestep / watt_hours_per_kilowatt_hour
        cooling_in_kilowatt_hour = 0.0 - float(space_heating_thermal_power_in_watt[cooling].sum()) * seconds_per_timestep / watt_hours_per_kilowatt_hour
        return heating_in_kilowatt_hour, max(cooling_in_kilowatt_hour, 0.0)

    def get_flow_and_return_temperatures(
        self,
        flow_temperature_list_in_celsius: pd.Series,
        return_temperature_list_in_celsius: pd.Series,
        list_of_kpi_entries: List[KpiEntry],
    ) -> List[KpiEntry]:
        """Get flow and return temperatures of heat pump."""
        series_by_label = (
            ("flow temperature", flow_temperature_list_in_celsius),
            ("return temperature", return_temperature_list_in_celsius),
            ("temperature difference", flow_temperature_list_in_celsius - return_temperature_list_in_celsius),
        )
        stats_by_label = {
            label: KpiHelperClass.compute_mean_max_min_values(list_or_pandas_series=series)
            for label, series in series_by_label
        }
        for stat_index, stat_prefix in enumerate(("Mean", "Max", "Min")):
            for label, _ in series_by_label:
                list_of_kpi_entries.append(
                    KpiEntry(
                        name=f"{stat_prefix} {label} of SH heat pump",
                        unit="°C",
                        value=stats_by_label[label][stat_index],
                        tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
                    )
                )
        return list_of_kpi_entries


@dataclass
class MoreAdvancedHeatPumpHPLibState:
    """The heat pump's state between steps: both tracks of its mode and run timers, its running totals and counters.

    The control track (``time_on_heating``, ``time_off``, ``time_on_cooling``, ``on_off_previous``) is the mode the
    heat pump ran on after its minimum times and how long it has been in it; the minimum running and idle times and
    the start-up ramp read it. The published track (``published_time_on_heating``, ``published_time_on_cooling``,
    ``published_time_off``, ``published_on_off_previous``) is what the machine ran, where a space-heating or cooling
    step at a part-load ratio of 0 is off (:meth:`MoreAdvancedHeatPumpHPLib.published_mode`); the published on/off
    state, timers, switch counters and KPIs follow it. For example, at 900 s after a space-heating step at ratio 0 that followed 600 s of heating,
    ``time_on_heating`` is 1500 and ``on_off_previous`` 1, while ``published_time_off`` is 900,
    ``published_time_on_heating`` 0 and ``published_on_off_previous`` 0.

    The air-source machine also keeps the ice on its evaporator and the running reverse cycle in ``defrost``
    (:class:`DefrostState`), with the event counter and the defrost time of the KPIs. A defrost event counts as running
    time, not as a start, so no timer or counter of either track changes for it.
    """

    #: How long the control track has been heating, in s.
    time_on_heating: int
    #: How long the control track has been off, in s.
    time_off: int
    #: How long the heat pump has been cooling, in s; the same on both tracks.
    time_on_cooling: int
    #: The control mode of the step before: 1 space heating, 2 hot water, -1 cooling, 0 off.
    on_off_previous: float
    #: How long the published track has been heating, in s.
    published_time_on_heating: int
    #: How long the published track has been cooling, in s.
    published_time_on_cooling: int
    #: How long the published track has been off, in s.
    published_time_off: int
    #: The published mode of the step before, as :attr:`on_off_previous`.
    published_on_off_previous: float
    cumulative_thermal_energy_tot_in_watt_hour: float
    cumulative_thermal_energy_space_heating_in_watt_hour: float
    cumulative_thermal_energy_dhw_in_watt_hour: float
    cumulative_electrical_energy_tot_in_watt_hour: float
    cumulative_electrical_energy_space_heating_in_watt_hour: float
    cumulative_electrical_energy_dhw_in_watt_hour: float
    counter_switch_space_heating: int
    counter_switch_dhw: int
    counter_onoff: int
    delta_t_secondary_side: float
    delta_t_primary_side: float
    #: Ice on the evaporator and the running reverse cycle, saved and restored with the rest of the state. Brine and
    #: water machines keep the clean coil they were built with.
    defrost: DefrostState = field(default_factory=DefrostState.idle)
    #: Reverse-cycle defrost events started since the run began, dimensionless.
    defrost_events: int = 0
    #: Time spent defrosting since the run began, in s.
    defrost_time_in_seconds: float = 0.0
    #: The share of the step before in which the compressor stood still between two cycles of space heating, from 0 to 1:
    #: how likely a hot-water charge that follows has to start it. 0 at and below the part-load threshold, after a
    #: step in any other mode and in the pause of a charge.
    idle_share_before_hot_water: float = 0.0
    #: How long ago the last step that charged hot water ended, in s. A run begins beyond the longest pause, since no
    #: charge is under way.
    time_since_hot_water_in_seconds: int = MoreAdvancedHeatPumpHPLib.LONGEST_PAUSE_OF_A_HOT_WATER_CHARGE_IN_SECONDS
    #: The fraction of a start the estimated hot-water starts carry on, from 0 to below 1.
    hot_water_start_fraction: float = 0.0

    def self_copy(self) -> "MoreAdvancedHeatPumpHPLibState":
        """Return a copy of the state with every field; a field that is an object itself is immutable and shared."""
        return MoreAdvancedHeatPumpHPLibState(**vars(self))  # runs in every pass; dataclasses.replace takes three times as long
