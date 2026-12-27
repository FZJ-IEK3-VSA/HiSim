"""The space-heating L1 controller of the heat pump.

:class:`MoreAdvancedHeatPumpHPLibControllerSpaceHeating` switches the heat pump's space-heating side on and off on the
buffer's start-of-step water temperature against the supply temperature the heating curve asks for, heats only in the
heating season, cools the buffer in control mode 2 down to a dew-point-safe target, and commands the part-load ratio a
space-heating charge or a cooling charge runs. Its configuration
(:class:`MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig`), its operating modes
(:class:`HeatPumpSpaceHeatingMode`) and the state it keeps between steps (:class:`HeatPumpSpaceHeatingControllerState`)
live beside it. The heat pump it commands is :mod:`hisim.components.more_advanced_heat_pump.heat_pump`.
"""

import math
from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, List, NamedTuple, Optional, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim.component import ComponentConnection, ComponentInput, ComponentOutput, L1ControllerComponent, SingleTimeStepValues
from hisim.components.more_advanced_heat_pump.backup_rod import next_backup_rod_release
from hisim.config import ComponentID, ConfigBase, DisplayConfig, Sizable, Size, concrete, preset, sized_field
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.kpi_structure import KpiEntry
from hisim.explicit_state_controller import ExplicitStateController
from hisim.loadtypes import HeatDistributionSystemType, LoadTypes, OutputAggregation, Units
from hisim.part_load import PartLoadRule, StartOfStepPartLoadControl
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig(ConfigBase):
    """Configuration of the heat pump's space-heating controller.

    The on/off logic in front of the machine's space-heating side: it compares the buffer
    vessel's water temperature with the supply temperature the heating curve asks for, and it
    heats only in the heating season the heating curve publishes. The named default is
    :meth:`preset_standard`; the two fields that belong to the building and its emitter
    circuit rather than to the machine -- :attr:`heat_distribution_system_type` and
    :attr:`set_heating_temperature_for_building_in_celsius` -- are sizable, so the preset
    leaves them ``AUTO`` and ``.resolve(ctx)`` copies them from the facts the building and
    the heat distribution controller contribute::

        MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard(
            "MoreAdvancedHeatPumpHPLibControllerSH"
        ).resolve(
            SizingContext(
                set_heating_temperature_in_celsius=20.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            )
        )

    Copying rather than restating is the point: the building decides the room temperature it
    is heated to and the emitter circuit decides which emitter it feeds, and a generator
    controller that disagreed with either would heat water too cold for the room.
    """

    MAIN_CLASS = "hisim.components.more_advanced_heat_pump.MoreAdvancedHeatPumpHPLibControllerSpaceHeating"

    component_id: ComponentID
    #: Which control law runs: 1 is the plain on/off switch, 2 adds a cooling state and is
    #: only admissible for floor heating. The controller refuses any other value, and mode 2
    #: with another emitter, when it is built.
    mode: int = 1
    #: Daily average outside temperature below which the machine does not cool in ``mode``
    #: 2. ``None`` means cooling is available at any outside temperature.
    set_cooling_threshold_outside_temperature_in_celsius: Optional[float] = 20.0
    #: How far the water temperature may rise above the flow temperature the distribution
    #: system asks for before the machine switches off, in kelvin.
    upper_temperature_offset_for_state_conditions_in_celsius: float = 5.0
    #: How far it may fall below that flow temperature before the machine switches on, in
    #: kelvin. Together with the upper offset this is the hysteresis band. In control mode 2 cooling also ends this far
    #: below the flow temperature, but not below the heating curve's condensation floor. The default is 0 K: the machine switches on as soon as the buffer falls below the
    #: flow temperature the curve asks for, the owner's decision of 2026-12-01 (hisim-component-physics-4g9.129). Why:
    #: with 5 K the buffer coasted to 5 K below the curve before the machine started again, and the emitters deliver
    #: less than the building needs from water below the curve; on household_heatpump_building_sizer (full year 2021,
    #: 900 s, with EN 442 emitters) the room spent 228 quarter-hours below 19.5 °C at 5 K and 3 at 0 K, for 0.1 % more
    #: electricity and 10 % more starts (477 to 527 a year).
    lower_temperature_offset_for_state_conditions_in_celsius: float = 0.0
    #: Which emitter the circuit this controller heats into feeds, copied from the emitter
    #: circuit. Sizable: left ``AUTO`` it is the heat distribution controller's own emitter
    #: type. The component reads it to decide whether ``mode`` 2 is admissible at all.
    heat_distribution_system_type: Sizable[HeatDistributionSystemType] = sized_field(
        rule=Size.HEAT_DISTRIBUTION_SYSTEM_TYPE, value_type=HeatDistributionSystemType
    )
    #: The room temperature the building is heated to, copied from the building. Sizable: left
    #: ``AUTO`` it is the building's own setpoint. It floors the hysteresis band (hisim-q1rm).
    set_heating_temperature_for_building_in_celsius: Sizable[float] = sized_field(
        rule=Size.SET_HEATING_TEMPERATURE_IN_CELSIUS
    )
    #: The heat the space-heating buffer takes per kelvin, in J/K, copied from the buffer. Above the part-load
    #: threshold the controller estimates from it how often the heat pump cycles on the buffer's hysteresis band
    #: (:meth:`MoreAdvancedHeatPumpHPLibControllerSpaceHeating.starts_per_step_of_hysteresis_cycle`). Sizable: left
    #: ``AUTO`` it is the buffer's own heat capacity; a stated value wins. ``None`` (``null`` in a file) is a system
    #: without a buffer: the controller then estimates no starts, and the heat pump counts its own.
    storage_heat_capacity_in_joule_per_kelvin: Sizable[Optional[float]] = sized_field(
        rule=Size.STORAGE_HEAT_CAPACITY_IN_JOULE_PER_KELVIN, optional=True
    )
    #: The heat pump's minimum running time, in s, copied from the heat pump: the shortest on phase of an estimated
    #: cycle. Sizable: left ``AUTO`` it is the heat pump's own; ``None`` means no minimum.
    heat_pump_minimum_running_time_in_seconds: Sizable[Optional[float]] = sized_field(
        rule=Size.MINIMUM_RUNNING_TIME_IN_SECONDS, optional=True, unit=Units.SECONDS
    )
    #: The heat pump's minimum idle time, in s, copied from the heat pump: the shortest off phase of an estimated
    #: cycle. Sizable: left ``AUTO`` it is the heat pump's own; ``None`` means no minimum.
    heat_pump_minimum_idle_time_in_seconds: Sizable[Optional[float]] = sized_field(
        rule=Size.MINIMUM_IDLE_TIME_IN_SECONDS, optional=True, unit=Units.SECONDS
    )

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig":
        """The one space-heating controller the fleet runs, taking its limits from the emitter circuit.

        The field defaults are that controller: the plain on/off law, a five-kelvin
        hysteresis band from the requested flow temperature up (switch on below it, off five
        kelvin above it), and no cooling below 20 °C outside. What the preset does not fix is the emitter type and the room setpoint,
        which stay ``AUTO`` so that they are copied from the heat distribution controller and the
        building instead of repeating their choices here, nor the buffer's heat capacity and the
        heat pump's minimum running and idle times, copied from the buffer and the heat pump for
        the cycle estimate above the part-load threshold. The heating season comes from the
        heating curve.

        Args:
            name: Instance name of the controller in the simulation.

        Returns:
            The configuration, with its five sizable fields still ``AUTO``.
        """
        return cls(component_id=ComponentID(name=name))


@unique
class HeatPumpSpaceHeatingMode(int, Enum):
    """The modes of the heat pump's space-heating controller, with the ``State_SH`` values it publishes.

    The heat pump reads the value as its space-heating switch: 1 heats, -1 cools (control mode 2 with floor heating
    only), 0 does neither.
    """

    #: Cooling through the floor.
    COOLING = -1
    #: Neither heating nor cooling.
    OFF = 0
    #: Heating.
    HEATING = 1


class AccumulatedStarts(NamedTuple):
    """The compressor starts the cycle estimate publishes in one step, and the fraction of a start it carries on.

    For example, 0.95 of a start carried from the steps before and 0.1 estimated in this step give
    ``AccumulatedStarts(whole_starts=1, remainder=0.05)``
    (:meth:`MoreAdvancedHeatPumpHPLibControllerSpaceHeating.whole_starts_of`).
    """

    #: The whole starts published in the step, 0 or more.
    whole_starts: int
    #: The fraction of a start carried to the next step, from 0 to 1.
    remainder: float


class HeatingBand(NamedTuple):
    """The buffer temperatures the controller heats between, in °C, for one raise of the energy manager.

    For example, a 35 °C flow temperature with the default offsets and no raise gives a target and a charge end of
    37.5 °C, a switch-on point of 35 °C and a switch-off point of 40 °C.
    """

    #: The temperature the heat pump holds its outlet at.
    target_in_celsius: float
    #: The temperature at which the part-load ratio of a coarse step ends the buffer.
    charge_end_in_celsius: float
    #: Heating starts when the buffer is colder.
    switch_on_in_celsius: float
    #: Heating ends when the buffer is hotter.
    switch_off_in_celsius: float


class HeatPumpSpaceHeatingControllerState(NamedTuple):
    """The whole memory of the heat pump's space-heating controller: its mode and the part-load outputs it publishes.

    :class:`MoreAdvancedHeatPumpHPLibControllerSpaceHeating` keeps nothing else between passes or steps
    (:class:`hisim.explicit_state_controller.ExplicitStateController`). For example, a controller that switched heating
    on below a 37.5 °C target and asks for two thirds of a 900 s step holds ``mode=HeatPumpSpaceHeatingMode.HEATING``,
    ``requested_part_load_ratio_sh=0.67`` and ``target_temperature_sh_in_celsius=37.5``. It is a NamedTuple, so a pass
    builds a new state instead of changing the old one.

    Beside the decision it acts on, the controller keeps the decision it would take without the energy manager's
    raise, its own need: the mode of the same hysteresis at the unraised switch points, and the ratio that would end
    the buffer at the unraised target. The energy manager reads the own need's electricity to tell its raise's extra
    draw from what the heat pump draws anyway.
    """

    #: Heating, cooling or off: the hysteresis decision, which the next step starts from.
    mode: HeatPumpSpaceHeatingMode
    #: The fraction of the step the space-heating charge is to run, from 0 to 1.
    requested_part_load_ratio_sh: float
    #: The buffer temperature the space-heating charge aims at, in °C, with the energy manager's raise.
    target_temperature_sh_in_celsius: float
    #: The buffer temperature the charge would aim at without the energy manager's raise, in °C.
    target_temperature_without_raise_in_celsius: float
    #: The hysteresis decision at the switch points without the energy manager's raise, which the next step starts
    #: from.
    mode_without_raise: HeatPumpSpaceHeatingMode
    #: The ratio that would end the buffer at the target without the raise, from this pass's readings, from 0 to 1;
    #: the next step's own need is taken from it (1 at and below the part-load threshold).
    part_load_ratio_without_raise_sh: float
    #: The space-heating electricity of the own need in this step, in W: the ratio without the raise, from the state
    #: at the step's start, times the heat pump's full-load electricity.
    own_need_electrical_power_in_watt: float
    #: The whole compressor starts the cycle estimate crossed in this step, 0 or more; 0 at and below the part-load
    #: threshold (:meth:`MoreAdvancedHeatPumpHPLibControllerSpaceHeating.estimated_compressor_starts`).
    compressor_starts_in_step: int
    #: The fraction of a start the cycle estimate has accumulated and not yet published, from 0 to 1, carried from
    #: step to step so that a cycle longer than a step is counted once.
    cycle_starts_accumulated: float
    #: The heating curve's condensation floor as this pass read it, in °C, which the controller forwards to the heat
    #: pump (``CoolingSupplyTemperatureFloorInCelsius``); 0 before the first pass has read it.
    cooling_supply_temperature_floor_in_celsius: float
    #: Elapsed time the buffer's start-of-step temperature has stayed below the unraised switch-on point while heating, in s.
    shortfall_time_in_seconds: float = 0.0
    #: Whether the controller releases the heat pump's backup heating rod to cover a capacity shortfall.
    backup_rod_released: bool = False


class MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
    ExplicitStateController[HeatPumpSpaceHeatingControllerState], L1ControllerComponent
):
    """Heat Pump Controller for Space Heating.

    It takes data from other
    components and sends signal to the heat pump for
    activation or deactivation.
    On/off Switch with respect to water temperature from storage.

    Parameters
    ----------
    t_air_heating: float
        Minimum comfortable temperature for residents
    t_air_cooling: float
        Maximum comfortable temperature for residents
    offset: float
        Temperature offset to compensate the hysteresis
        correction for the building temperature change
    mode : int
        Mode index for operation type for this heat pump

    The controller also owns how much of a step a space-heating charge runs
    (:class:`hisim.part_load.StartOfStepPartLoadControl`): it switches heating on and off on the buffer's
    start-of-step temperature as before, and commands the requested part-load ratio ``RequestedPartLoadRatioSh`` with
    it. At and below the part-load threshold the requested ratio is 1 whenever the heat pump heats. Above it, with the
    buffer wired, the requested ratio is the one of :meth:`hisim.part_load.StartOfStepPartLoadRule.raising_signal_and_ratio`
    for a generator at full power: the fraction that ends the buffer at its target (``TargetTemperatureShInCelsius``),
    the heating curve's supply temperature raised by the energy manager's modifier and
    by half the upper offset of the hysteresis band (:attr:`SHARE_OF_UPPER_OFFSET_IN_TARGET`), read from
    the buffer's end temperature and its end temperature without the heat pump. While the controller heats, a buffer
    at or above its target that its draw would take below it is charged as well, for the fraction that ends it at
    the target. The controller stays in heating while it requests a ratio of 0; the heat pump counts such a step as off
    in its published state and counters, not in its minimum times (:meth:`MoreAdvancedHeatPumpHPLib.published_mode`).
    Under ``force_convergence``, above the threshold with the buffer wired, the requested-ratio port carries the actual
    ratio the heat pump reports it ran with (``ActualPartLoadRatioSh``); otherwise it keeps the value of the last
    unforced pass
    (:meth:`hisim.part_load.StartOfStepPartLoadControl.publish_held`).

    The controller keeps its whole memory in one :class:`HeatPumpSpaceHeatingControllerState` and leaves saving,
    restoring and forcing to :class:`hisim.explicit_state_controller.ExplicitStateController`: :meth:`decide` returns
    the state of a pass, :meth:`publish` writes its outputs, and a forced pass republishes the state of the last unforced
    pass (:meth:`publish_forced`), which is also the state the step commits. So a forced step whose last unforced pass
    switched heating off commits off, the mode the heat pump ran, not the mode the step started in
    (hisim-component-physics-4g9.28).

    In control mode 2 the controller also cools the buffer, and the same part-load control commands that charge's
    ratio by the lowering rule of :class:`hisim.part_load.StartOfStepPartLoadRule`: the largest share of a coarse step
    that ends the buffer at or above its cooling target, or a little above that target while the house needs much
    cooling (:meth:`coarse_step_cooling_floor_in_celsius`). The cooling target is the switch-off temperature of the
    cooling state raised to the condensation floor the heating curve publishes
    (``CondensationFloorTemperatureInCelsius``, 19 °C). At and below the part-load threshold the charge runs whole
    steps, which a fine step integrates without passing the floor. The controller never starts or continues cooling a
    buffer at or below that floor, and forwards the floor it reads as an L1 signal
    (``CoolingSupplyTemperatureFloorInCelsius``) for the heat pump's cooling outlet.

    PV mode: the energy manager raises the set temperatures on a PV surplus and sends an electrical power target
    (``ElectricalPowerTargetFromEnergyManagerInWatt``, 0 outside PV mode). While the target is above 0 and the raised
    controller heats, the requested ratio is :meth:`pv_mode_part_load_ratio`: at least the own need's ratio, and the
    target's share of the heat pump's full-load electricity up to the ratio that ends the buffer at its raised target.
    So the heat pump covers its own need, adds what the surplus allows, and stops at the buffer's raised limit. The
    full-load electricity, and with it the target and the own need, are the compressor's: the backup heating rod inside
    the heat pump runs only where the compressor falls short and is not steered by the target. The
    controller publishes the own need's electricity (``OwnNeedElectricalPowerInWatt``): what it would run without the
    raise, from the state at the step's start (:class:`HeatPumpSpaceHeatingControllerState`), so the energy manager
    can decide the raise without its own effect in the figure it decides on. It also publishes the target without the
    raise (``TargetTemperatureWithoutRaiseInCelsius``) beside the raised target: the heat pump's backup rod covers
    only a shortfall against that outlet, never the raised part of a target.

    Supply limit: the heat pump publishes the highest supply temperature of its space-heating circuit
    (``MaximalSpaceHeatingSupplyTemperatureInCelsius``). A target stops there and a charge ends
    at the latest :attr:`SWITCH_OFF_BELOW_MAXIMAL_SUPPLY_IN_KELVIN` below it (:meth:`heating_band`); steps above the
    part-load threshold end it earlier, with a 5 K upper offset at 70.5 °C for a 75 °C limit. A supply temperature of
    the heating curve above the limit stays the target, since the backup rod lifts the water to it.

    Cycle estimate: above the part-load threshold a step is longer than the heat pump's cycles, and the heat pump's
    on/off state cannot show the starts inside it. The controller, which owns the hysteresis band, estimates them from
    the hysteresis cycle (:meth:`starts_per_step_of_hysteresis_cycle`): from the heat pump's delivered space-heating heat
    (``DeliveredThermalPowerSpaceHeatingInWatt``) and minimum output (``ThermalPowerAtMinimumLoadSpaceHeatingInWatt``),
    the buffer's heat capacity and the heat pump's minimum times, which its configuration copies from the buffer and
    the heat pump at configuration time. It carries the fraction of a start from step to step in its state and
    publishes the whole starts as ``CompressorStartsInStep``, which the heat pump adds to its counters
    (:meth:`estimated_compressor_starts`). At and below the threshold it publishes 0.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    WaterTemperatureInput = "WaterTemperatureInput"
    #: The buffer's temperature at the end of the step, which the requested part-load ratio is set against.
    WaterTemperatureAtEndOfStepFromWaterStorageInCelsius = "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius"
    #: The buffer's temperature at the end of the step without the heat pump's circuit.
    WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius = (
        "WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius"
    )
    #: The actual part-load ratio: the fraction of the step the heat pump's space-heating charge ran, as the heat pump
    #: reports it.
    ActualPartLoadRatioSh = "ActualPartLoadRatioSh"
    SpaceHeatingSupplyTemperatureSetInCelsius = "SpaceHeatingSupplyTemperatureSetInCelsius"
    #: The highest supply temperature of the heat pump's space-heating circuit, in °C, as the heat pump publishes it.
    MaximalSpaceHeatingSupplyTemperatureInCelsius = "MaximalSpaceHeatingSupplyTemperatureInCelsius"
    HeatingSeason = "HeatingSeason"
    #: The lowest supply temperature of a cooling circuit, in °C, as the heating curve publishes it.
    CondensationFloorTemperatureInCelsius = "CondensationFloorTemperatureInCelsius"

    DailyAverageOutsideTemperature = "DailyAverageOutsideTemperature"

    SimpleHotWaterStorageTemperatureModifier = "SimpleHotWaterStorageTemperatureModifier"
    #: The energy manager's electrical power target for the heat pump in PV mode, 0 outside it.
    ElectricalPowerTargetFromEnergyManagerInWatt = "ElectricalPowerTargetFromEnergyManagerInWatt"
    #: The heat pump compressor's space-heating electricity at full load, from the step's start temperatures.
    ElectricalPowerAtFullLoadSpaceHeatingInWatt = "ElectricalPowerAtFullLoadSpaceHeatingInWatt"
    #: The heat pump's space-heating heat, the mean over the step, in W: the delivered mean power of the cycle estimate.
    DeliveredThermalPowerSpaceHeatingInWatt = "DeliveredThermalPowerSpaceHeatingInWatt"
    #: The heat pump's minimum thermal output, in W: the power below which it cycles.
    ThermalPowerAtMinimumLoadSpaceHeatingInWatt = "ThermalPowerAtMinimumLoadSpaceHeatingInWatt"

    # Outputs
    State_SH = "State_SH"
    #: The requested part-load ratio: the fraction of the step the space-heating charge, or in control mode 2 the
    #: cooling charge, is to run.
    RequestedPartLoadRatioSh = "RequestedPartLoadRatioSh"
    #: The buffer temperature the space-heating charge aims at.
    TargetTemperatureShInCelsius = "TargetTemperatureShInCelsius"
    #: The buffer temperature the same charge would aim at without the energy manager's raise, in °C. The heat pump
    #: reads it to bound its backup rod's shortfall; 0 raise gives the same value as the raised target.
    TargetTemperatureWithoutRaiseInCelsius = "TargetTemperatureWithoutRaiseInCelsius"
    #: The space-heating electricity the controller would run the heat pump at without the energy manager's raise.
    OwnNeedElectricalPowerInWatt = "OwnNeedElectricalPowerInWatt"
    #: The compressor starts the cycle estimate counts in this step, a whole number (:meth:`estimated_compressor_starts`).
    CompressorStartsInStep = "CompressorStartsInStep"
    #: The condensation floor the controller read from the heating curve, in °C: an L1 signal for the heat pump's
    #: dew-point guard.
    CoolingSupplyTemperatureFloorInCelsius = "CoolingSupplyTemperatureFloorInCelsius"
    #: Binary L1 signal (0 or 1) releasing the heat pump's backup rod on a sustained shortfall below unraised switch-on.
    BackupRodReleased = "BackupRodReleased"

    #: The share of the band's upper offset that the space-heating target lies above the supply temperature,
    #: dimensionless. Owner decision of 2026-10-19 (hisim-hydronics-fxix.27): half the upper offset, so a charge
    #: above the part-load threshold ends the buffer where the on/off controller holds it on average at 60 s, and the
    #: heat pump charges at the COP of the 60 s run.
    SHARE_OF_UPPER_OFFSET_IN_TARGET: ClassVar[float] = 0.5
    #: Share of the cooling hysteresis band above the cooling target at which a cooling charge above the part-load
    #: threshold holds the buffer, dimensionless: 20.75 °C for a band from 20 to 25 °C. A charge that ended at the target
    #: itself would switch cooling off in the next step although the house still warms the buffer. An estimate from the
    #: 60 s run of one floor-heated house in one July week, whose buffer settles 0.3 to 1 K above the target in the
    #: afternoon.
    SHARE_OF_COOLING_BAND_IN_HOLD_TARGET: ClassVar[float] = 0.15
    #: The fraction of a step below which a charge that would hold the buffer ends cooling instead, dimensionless.
    #: A heat pump that is needed for less time cycles at 60 s, and between two charges the buffer warms up to the
    #: switch-on point. An estimate, checked on the same house in July and August: values from 0.4 to 0.6 change
    #: the house's cooling in one July week by less than 1 %.
    SHARE_OF_STEP_THAT_KEEPS_COOLING_ON: ClassVar[float] = 0.5

    #: How far below the highest supply the heat pump reaches a charge ends at the latest, in K; a step above the
    #: part-load threshold ends it earlier by half the upper offset. The supply stops at that limit, so the buffer
    #: approaches it without reaching it, and its last kelvins come slowly. An estimate: the same 2 K as the default
    #: charge end of the hot-water controller, which meets the same effect.
    SWITCH_OFF_BELOW_MAXIMAL_SUPPLY_IN_KELVIN: ClassVar[float] = 2.0

    #: How long the buffer stays below the unraised switch-on point before the backup rod is released if the heat pump
    #: states no minimum running time, in s. The same 600 s as the heat pump's default minimum running time: without a
    #: delay the rod would take over every ordinary warm-up of the buffer.
    RELEASE_DELAY_WITHOUT_MINIMUM_RUNNING_TIME_IN_SECONDS: ClassVar[float] = 600.0

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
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

        self.heat_distribution_system_type = self.heatpump_controller_config.heat_distribution_system_type
        self.set_heating_temperature_for_building_in_celsius: float = float(
            concrete(self.heatpump_controller_config.set_heating_temperature_for_building_in_celsius)
        )
        #: The buffer's heat capacity, in J/K, or None for a system without a buffer, which gets no cycle estimate.
        self.storage_heat_capacity_in_joule_per_kelvin: Optional[float] = concrete(
            self.heatpump_controller_config.storage_heat_capacity_in_joule_per_kelvin
        )
        #: The heat pump's minimum running and idle times, in s, which floor the phases of an estimated cycle.
        self.heat_pump_minimum_running_time_in_seconds: float = float(
            concrete(self.heatpump_controller_config.heat_pump_minimum_running_time_in_seconds) or 0.0
        )
        #: How long the buffer stays below the unraised switch-on point before the backup rod is released, in s.
        self.backup_rod_release_delay_in_seconds: float = (
            self.heat_pump_minimum_running_time_in_seconds or self.RELEASE_DELAY_WITHOUT_MINIMUM_RUNNING_TIME_IN_SECONDS
        )
        if not 0.0 < self.backup_rod_release_delay_in_seconds < math.inf:
            raise ValueError(
                "The space-heating controller's heat_pump_minimum_running_time_in_seconds must be a finite time of at least "
                f"0 s, got {self.heat_pump_minimum_running_time_in_seconds!r} s: it is also the backup rod's release delay."
            )
        self.heat_pump_minimum_idle_time_in_seconds: float = float(
            concrete(self.heatpump_controller_config.heat_pump_minimum_idle_time_in_seconds) or 0.0
        )
        self.build(
            mode=self.heatpump_controller_config.mode,
            upper_temperature_offset_for_state_conditions_in_celsius=self.heatpump_controller_config.upper_temperature_offset_for_state_conditions_in_celsius,
            lower_temperature_offset_for_state_conditions_in_celsius=self.heatpump_controller_config.lower_temperature_offset_for_state_conditions_in_celsius,
        )

        self.water_temperature_input_channel: ComponentInput = self.add_input(
            self.component_name, self.WaterTemperatureInput, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.supply_temperature_set_channel: ComponentInput = self.add_input(
            self.component_name, self.SpaceHeatingSupplyTemperatureSetInCelsius, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.maximal_supply_temperature_channel: ComponentInput = self.add_input(
            self.component_name, self.MaximalSpaceHeatingSupplyTemperatureInCelsius, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.heating_season_channel: ComponentInput = self.add_input(
            self.component_name, self.HeatingSeason, LoadTypes.ANY, Units.BINARY, True
        )
        self.condensation_floor_temperature_channel: ComponentInput = self.add_input(
            self.component_name, self.CondensationFloorTemperatureInCelsius, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.daily_avg_outside_temperature_input_channel: ComponentInput = self.add_input(
            self.component_name, self.DailyAverageOutsideTemperature, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.simple_hot_water_storage_temperature_modifier_channel: ComponentInput = self.add_input(
            self.component_name, self.SimpleHotWaterStorageTemperatureModifier, LoadTypes.TEMPERATURE, Units.CELSIUS, mandatory=False
        )

        self.state_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.State_SH,
            LoadTypes.ANY,
            Units.ANY,
            output_description=f"here a description for {self.State_SH} will follow.",
            aggregation=OutputAggregation.NONE,
        )

        self.space_heating_part_load = StartOfStepPartLoadControl(
            self,
            end_temperature_input_name=self.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius,
            end_temperature_without_circuit_input_name=(
                self.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius
            ),
            actual_ratio_input_name=self.ActualPartLoadRatioSh,
            requested_ratio_output_name=self.RequestedPartLoadRatioSh,
            device_description="the heat pump's space-heating charge",
            target_output_name=self.TargetTemperatureShInCelsius,
        )
        # Unwired, it would read 0, no space heating, and the backup rod would silently never be released.
        self.space_heating_part_load.actual_ratio_channel.is_mandatory = True

        self.target_temperature_without_raise_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.TargetTemperatureWithoutRaiseInCelsius,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            output_description=(
                "The buffer temperature the space-heating charge would end the step at without the energy manager's "
                "raise, in °C. The heat pump's backup rod covers a shortfall against this outlet only; a raise above "
                "the compressor's maximal outlet is capped there instead. Equals TargetTemperatureShInCelsius with no "
                "raise."
            ),
        )

        # PV mode: the energy manager's target, and the heat pump's full load the target and the own need are
        # measured against. Signals, no energy ports. Both are optional: with the full
        # load unwired the controller reads 0 W, so its own need is 0 and, without a target, it keeps its own ratio; a
        # target with no full load still fails loudly (pv_mode_part_load_ratio).
        self.electrical_power_target_channel: ComponentInput = self.add_input(
            self.component_name,
            self.ElectricalPowerTargetFromEnergyManagerInWatt,
            LoadTypes.ELECTRICITY,
            Units.WATT,
            mandatory=False,
        )
        self.electrical_power_at_full_load_channel: ComponentInput = self.add_input(
            self.component_name,
            self.ElectricalPowerAtFullLoadSpaceHeatingInWatt,
            LoadTypes.ELECTRICITY,
            Units.WATT,
            mandatory=False,
        )
        self.own_need_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.OwnNeedElectricalPowerInWatt,
            LoadTypes.ELECTRICITY,
            Units.WATT,
            output_description=(
                "The space-heating electricity the controller would run the heat pump at in this step without the "
                "energy manager's raise, in W, zero or positive: the heat pump's full-load electricity times the ratio "
                "of the controller's own hysteresis at the unraised switch points, taken from the state at the step's "
                "start (above the part-load threshold the ratio that ends the buffer at the unraised target). A signal "
                "for the energy manager, not a draw."
            ),
        )

        # The cycle estimate above the part-load threshold: the heat pump's delivered space-heating heat and its minimum
        # output, read as signals. Optional: unwired they read 0 W and nothing is estimated.
        self.delivered_thermal_power_channel: ComponentInput = self.add_input(
            self.component_name,
            self.DeliveredThermalPowerSpaceHeatingInWatt,
            LoadTypes.HEATING,
            Units.WATT,
            mandatory=False,
        )
        self.minimum_thermal_power_channel: ComponentInput = self.add_input(
            self.component_name,
            self.ThermalPowerAtMinimumLoadSpaceHeatingInWatt,
            LoadTypes.HEATING,
            Units.WATT,
            mandatory=False,
        )
        self.compressor_starts_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.CompressorStartsInStep,
            LoadTypes.ANY,
            Units.ANY,
            output_description=(
                "The compressor starts the controller estimates for this step above the part-load threshold, a whole "
                "number, 0 or more: the starts of the heat pump's cycles on the buffer's hysteresis band where it "
                "delivers less than its minimum output, accumulated over the steps until a whole start is reached. 0 at "
                "and below the threshold, where the heat pump counts its starts from its own on/off state. A command "
                "the heat pump adds to its start counters."
            ),
            aggregation=OutputAggregation.SUM,
        )
        self.cooling_supply_temperature_floor_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.CoolingSupplyTemperatureFloorInCelsius,
            LoadTypes.TEMPERATURE,
            Units.CELSIUS,
            output_description=(
                "The heating curve's condensation floor, in °C, below which room air would condense on a floor-heating "
                "circuit: the heat pump cools no water below it, and a return already below it gets no lift. An L1 "
                "signal for the heat pump's cooling outlet, forwarded from the heating curve."
            ),
        )
        self.backup_rod_released_channel: ComponentOutput = self.add_output(
            self.component_name, self.BackupRodReleased, LoadTypes.ANY, Units.BINARY,
            output_description=(
                "Binary L1 signal (0 or 1) releasing the heat pump's backup heating rod to cover a capacity shortfall "
                "once the buffer has stayed below the unraised switch-on point for the release delay (the heat pump's "
                "minimum running time, 600 s where it states none) while it heated space; 0 again once the buffer reaches that point, heating ends, or the heat pump "
                "charges hot water or idles. Released, the rod runs only if the compressor falls short."
            ),
            aggregation=OutputAggregation.MEAN,
        )

        self.add_default_connections(self.get_default_connections_from_heating_curve())
        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_simple_hot_water_storage())
        self.add_default_connections(self.get_default_connections_from_stratified_hot_water_storage())
        self.add_default_connections(self.get_default_connections_from_energy_management_system())
        self.add_default_connections(self.get_default_connections_from_more_advanced_heat_pump())

    @staticmethod
    def get_default_connections_from_heating_curve() -> List[ComponentConnection]:
        """Return the connections of the supply temperature set point, the heating season and the condensation floor.

        Returns:
            The three connections from the heating curve.
        """
        ctrl = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
        curve = "HeatingCurveController"
        return [
            ComponentConnection(ctrl.SpaceHeatingSupplyTemperatureSetInCelsius, curve, "SpaceHeatingSupplyTemperatureSetInCelsius"),
            ComponentConnection(ctrl.HeatingSeason, curve, "HeatingSeason"),
            ComponentConnection(ctrl.CondensationFloorTemperatureInCelsius, curve, "CondensationFloorTemperatureInCelsius"),
        ]

    @staticmethod
    def get_default_connections_from_weather() -> List[ComponentConnection]:
        """Return the connection of the daily mean outside temperature."""
        return [
            ComponentConnection(
                MoreAdvancedHeatPumpHPLibControllerSpaceHeating.DailyAverageOutsideTemperature,
                "Weather",
                "DailyAverageOutsideTemperatures",
            )
        ]

    @staticmethod
    def get_default_connections_from_simple_hot_water_storage(buf: str = "SimpleHotWaterStorage") -> List[ComponentConnection]:
        """Return the connections of the buffer's temperatures at the start and at the end of the step.

        The sensor is the buffer's start-of-step temperature, which no pass of the step moves, so the on/off decision
        cannot cycle with the temperatures the buffer publishes to its circuits.
        """
        ctrl = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
        return [
            ComponentConnection(ctrl.WaterTemperatureInput, buf, "WaterTemperatureAtStartOfStepInCelsius"),
            ComponentConnection(ctrl.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius, buf, "WaterTemperatureAtEndOfStepInCelsius"),
            ComponentConnection(
                ctrl.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius, buf, "WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius"
            ),
        ]

    @staticmethod
    def get_default_connections_from_stratified_hot_water_storage() -> List[ComponentConnection]:
        """Return the connections of the stratified buffer's temperatures at the start and at the end of the step."""
        return MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_default_connections_from_simple_hot_water_storage("StratifiedHotWaterStorage")

    @staticmethod
    def get_default_connections_from_more_advanced_heat_pump() -> List[ComponentConnection]:
        """Return the connections of what the heat pump reports: its ratio, its powers and its highest supply temperature.

        Returns:
            The connections of ``ActualPartLoadRatioSh``, ``ElectricalPowerAtFullLoadSpaceHeatingInWatt``,
            ``DeliveredThermalPowerSpaceHeatingInWatt`` (the heat pump's ``ThermalOutputPowerSH``),
            ``ThermalPowerAtMinimumLoadSpaceHeatingInWatt`` and ``MaximalSpaceHeatingSupplyTemperatureInCelsius``.
        """
        ctrl = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
        hp = "MoreAdvancedHeatPumpHPLib"
        return [
            ComponentConnection(ctrl.ActualPartLoadRatioSh, hp, "ActualPartLoadRatioSh"),
            ComponentConnection(ctrl.ElectricalPowerAtFullLoadSpaceHeatingInWatt, hp, "ElectricalPowerAtFullLoadSpaceHeatingInWatt"),
            ComponentConnection(ctrl.DeliveredThermalPowerSpaceHeatingInWatt, hp, "ThermalOutputPowerSH"),
            ComponentConnection(ctrl.ThermalPowerAtMinimumLoadSpaceHeatingInWatt, hp, "ThermalPowerAtMinimumLoadSpaceHeatingInWatt"),
            ComponentConnection(ctrl.MaximalSpaceHeatingSupplyTemperatureInCelsius, hp, "MaximalSpaceHeatingSupplyTemperatureInCelsius"),
        ]

    @staticmethod
    def get_default_connections_from_energy_management_system() -> List[ComponentConnection]:
        """Return the connections of the energy manager's raise of the buffer and of its electrical power target."""
        ctrl = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
        ems = "L2GenericEnergyManagementSystem"
        return [
            ComponentConnection(ctrl.SimpleHotWaterStorageTemperatureModifier, ems, "SpaceHeatingWaterStorageTemperatureModifier"),
            ComponentConnection(ctrl.ElectricalPowerTargetFromEnergyManagerInWatt, ems, "HeatPumpElectricalPowerTargetInWatt"),
        ]

    def build(
        self,
        mode: float,
        upper_temperature_offset_for_state_conditions_in_celsius: float,
        lower_temperature_offset_for_state_conditions_in_celsius: float,
    ) -> None:
        """Set the control law and the hysteresis band; the controller starts switched off (:meth:`initial_state`).

        The control law is refused here, when the controller is built, rather than in its first simulated step:
        mode 1 (on/off) is accepted for every emitter, mode 2 (heating, cooling, off) only for floor heating,
        because only a floor can be cooled through. For example, mode 2 with radiators, or a mode of 3, fails the
        construction with the field that is wrong instead of failing the run at its first step.

        Args:
            mode: The control law, 1 or 2.
            upper_temperature_offset_for_state_conditions_in_celsius: How far the water may rise above the requested
                flow temperature before the machine switches off, in K.
            lower_temperature_offset_for_state_conditions_in_celsius: How far it may fall below it before the machine
                switches on, in K.

        Raises:
            ValueError: If ``mode`` is neither 1 nor 2, or is 2 while the emitter is not floor heating.
        """
        if mode not in (1, 2):
            raise ValueError(
                f"{self.component_name}: the space-heating controller's mode must be 1 (on/off) or 2 (heating, "
                f"cooling, off), got {mode!r}."
            )
        if mode == 2 and self.heat_distribution_system_type != HeatDistributionSystemType.FLOORHEATING:
            raise ValueError(
                f"{self.component_name}: the space-heating controller's mode 2 cools through the emitter, which only "
                f"floor heating can do, but the emitter is {self.heat_distribution_system_type!r}."
            )
        # Configuration
        self.mode = mode
        self.upper_temperature_offset_for_state_conditions_in_celsius = (
            upper_temperature_offset_for_state_conditions_in_celsius
        )
        self.lower_temperature_offset_for_state_conditions_in_celsius = (
            lower_temperature_offset_for_state_conditions_in_celsius
        )

    def initial_state(self) -> HeatPumpSpaceHeatingControllerState:
        """Return the state before the first step: off with and without the raise, no part-load ratio and no target.

        The ratio without the raise starts at 1, the whole step, so a first step whose own hysteresis heats reports
        the heat pump's full load as its own need until the controller has read the buffer once.

        Returns:
            The initial state.
        """
        return HeatPumpSpaceHeatingControllerState(
            mode=HeatPumpSpaceHeatingMode.OFF,
            requested_part_load_ratio_sh=0.0,
            target_temperature_sh_in_celsius=0.0,
            target_temperature_without_raise_in_celsius=0.0,
            mode_without_raise=HeatPumpSpaceHeatingMode.OFF,
            part_load_ratio_without_raise_sh=1.0,
            own_need_electrical_power_in_watt=0.0,
            compressor_starts_in_step=0,
            cycle_starts_accumulated=0.0,
            cooling_supply_temperature_floor_in_celsius=0.0,
            shortfall_time_in_seconds=0.0,
            backup_rod_released=False,
        )

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublecheck."""

    def write_to_report(self) -> List[str]:
        """Write important variables to report."""
        return self.heatpump_controller_config.get_string_dict()

    def heating_band(
        self,
        *,
        set_heating_flow_temperature_in_celsius: float,
        storage_temperature_modifier: float,
        maximal_supply_temperature_in_celsius: float,
    ) -> HeatingBand:
        """Return the buffer temperatures a charge aims at, ends at and starts at, within the heat pump's supply limit.

        The target is the flow temperature plus the energy manager's raise plus half the upper offset
        (:attr:`SHARE_OF_UPPER_OFFSET_IN_TARGET`), at most the highest supply the heat pump reaches. A flow temperature
        above that limit is a real need, which the backup rod covers; the target without a raise then stays.

        The buffer comes close to the hottest water it gets and never passes it. The switch-off point therefore lies at
        least :attr:`SWITCH_OFF_BELOW_MAXIMAL_SUPPLY_IN_KELVIN` below that water, or the charge would run on for the
        whole heating season. The charge end of a coarse step stays as far below the switch-off point as it does
        elsewhere.

        For example, with 5 K upper and 0 K lower offset and a 75 °C limit, a 72 °C flow without a raise gives a target
        of 74.5 °C, a charge end of 70.5 °C, and switch points of 68 °C and 73 °C. An 80 °C flow gives a target of
        82.5 °C and a switch-off point of 80.5 °C, with or without a raise.

        Args:
            set_heating_flow_temperature_in_celsius: The flow temperature the circuit asks for, in °C.
            storage_temperature_modifier: The energy manager's raise, in K, 0 or more; 0 for the own need.
            maximal_supply_temperature_in_celsius: The highest supply the heat pump reaches, in °C.

        Returns:
            The band.
        """
        upper_offset_in_kelvin = self.upper_temperature_offset_for_state_conditions_in_celsius
        offset_of_target_in_kelvin = self.SHARE_OF_UPPER_OFFSET_IN_TARGET * upper_offset_in_kelvin
        if set_heating_flow_temperature_in_celsius <= maximal_supply_temperature_in_celsius:
            target_in_celsius = min(
                set_heating_flow_temperature_in_celsius + storage_temperature_modifier + offset_of_target_in_kelvin,
                maximal_supply_temperature_in_celsius,
            )
            hottest_water_in_celsius = maximal_supply_temperature_in_celsius
        else:
            target_in_celsius = set_heating_flow_temperature_in_celsius + offset_of_target_in_kelvin
            hottest_water_in_celsius = target_in_celsius
        maximal_switch_off_in_celsius = hottest_water_in_celsius - self.SWITCH_OFF_BELOW_MAXIMAL_SUPPLY_IN_KELVIN
        switch_on_in_celsius, switch_off_in_celsius = self.heating_switch_temperatures_in_celsius(
            set_heating_flow_temperature_in_celsius,
            upper_offset_in_kelvin,
            self.lower_temperature_offset_for_state_conditions_in_celsius,
            storage_temperature_modifier,
            maximal_switch_off_temperature_in_celsius=maximal_switch_off_in_celsius,
        )
        return HeatingBand(
            target_in_celsius=target_in_celsius,
            charge_end_in_celsius=min(
                target_in_celsius, maximal_switch_off_in_celsius - upper_offset_in_kelvin + offset_of_target_in_kelvin
            ),
            switch_on_in_celsius=switch_on_in_celsius,
            switch_off_in_celsius=switch_off_in_celsius,
        )

    def decide(
        self, *, timestep: int, stsv: SingleTimeStepValues, state: HeatPumpSpaceHeatingControllerState
    ) -> HeatPumpSpaceHeatingControllerState:
        """Decide heating, cooling or off on the buffer's start temperature, the requested ratio and the own need.

        For example, a controller that is off, with the buffer at 29 °C below the 35 °C switch-on point of a 35 °C
        supply temperature, returns heating with the ratio that ends the buffer at its 37.5 °C target. Control mode 1
        switches between heating and off (:meth:`conditions_on_off`), mode 2 also cools
        (:meth:`conditions_heating_cooling_off`). The same law decides a second time at the switch points without the
        energy manager's raise, from the mode without the raise the step started with: the own need. Its ratio is the
        ratio without the raise of the state at the step's start, so the own need does not move within the step. In
        PV mode the requested ratio is :meth:`pv_mode_part_load_ratio`. Outside the heating season the energy manager's
        buffer raise is ignored here, at the L1 controller that receives it, so neither the switch points nor the
        published target carry it. The decision is returned as a new state and published by :meth:`publish`; a forced
        pass publishes the state of the last unforced pass (:meth:`publish_forced`).

        Args:
            timestep: The step.
            stsv: The step's values, to read the inputs from.
            state: The state at the start of the step.

        Returns:
            The new state.

        Raises:
            ValueError: If the configured control mode is neither 1 nor 2.
        """
        heating_flow_temperature_from_heat_distribution_system = stsv.get_input_value(self.supply_temperature_set_channel)
        effective_storage_temperature_modifier_in_kelvin = (
            stsv.get_input_value(self.simple_hot_water_storage_temperature_modifier_channel)
            if stsv.get_input_value(self.heating_season_channel) > 0.5
            else 0.0
        )
        condensation_floor_in_celsius = stsv.get_input_value(self.condensation_floor_temperature_channel)
        band, band_without_raise = (
            self.heating_band(
                set_heating_flow_temperature_in_celsius=heating_flow_temperature_from_heat_distribution_system,
                storage_temperature_modifier=modifier_in_kelvin,
                maximal_supply_temperature_in_celsius=stsv.get_input_value(self.maximal_supply_temperature_channel),
            )
            for modifier_in_kelvin in (effective_storage_temperature_modifier_in_kelvin, 0.0)
        )
        mode = self.mode_after_decision(state.mode, stsv=stsv, heating_band=band)
        mode_without_raise = self.mode_after_decision(state.mode_without_raise, stsv=stsv, heating_band=band_without_raise)
        requested_part_load_ratio = self.space_heating_part_load.next_requested_raising_ratio(
            stsv, device_runs=mode == HeatPumpSpaceHeatingMode.HEATING, target_temperature_in_celsius=band.charge_end_in_celsius
        )
        if mode == HeatPumpSpaceHeatingMode.COOLING:
            cooling_target_in_celsius = self.cooling_target_temperature_in_celsius(
                cooling_set_temperature_in_celsius=heating_flow_temperature_from_heat_distribution_system,
                lower_temperature_offset_in_kelvin=self.lower_temperature_offset_for_state_conditions_in_celsius,
                condensation_floor_in_celsius=condensation_floor_in_celsius,
            )
            cooling_floor_in_celsius = cooling_target_in_celsius
            if self.space_heating_part_load.runs_fractions():
                cooling_floor_in_celsius = self.coarse_step_cooling_floor_in_celsius(
                    cooling_target_in_celsius=cooling_target_in_celsius,
                    cooling_switch_on_in_celsius=self.cooling_switch_on_temperature_in_celsius(
                        cooling_set_temperature_in_celsius=heating_flow_temperature_from_heat_distribution_system,
                        cooling_target_in_celsius=cooling_target_in_celsius,
                    ),
                    buffer_start_in_celsius=stsv.get_input_value(self.water_temperature_input_channel),
                    buffer_end_in_celsius=stsv.get_input_value(self.space_heating_part_load.end_temperature_channel),
                    buffer_end_without_heat_pump_in_celsius=stsv.get_input_value(
                        self.space_heating_part_load.end_temperature_without_circuit_channel
                    ),
                    actual_part_load_ratio=self.space_heating_part_load.actual_ratio(stsv),
                )
            requested_part_load_ratio = self.space_heating_part_load.next_requested_lowering_ratio(
                stsv, device_runs=True, floor_temperature_in_celsius=cooling_floor_in_celsius
            )
        # only heating is the own need the energy manager weighs: it ranks the space-heating electricity, not cooling
        own_part_load_ratio = (
            state.part_load_ratio_without_raise_sh if mode_without_raise == HeatPumpSpaceHeatingMode.HEATING else 0.0
        )
        full_load_electrical_power_in_watt = stsv.get_input_value(self.electrical_power_at_full_load_channel)
        if mode == HeatPumpSpaceHeatingMode.HEATING:
            requested_part_load_ratio = self.pv_mode_part_load_ratio(
                own_part_load_ratio=own_part_load_ratio,
                electrical_power_target_in_watt=stsv.get_input_value(self.electrical_power_target_channel),
                full_load_electrical_power_in_watt=full_load_electrical_power_in_watt,
                raised_part_load_ratio=requested_part_load_ratio,
            )
        starts = self.estimated_compressor_starts(
            stsv, accumulated_starts=state.cycle_starts_accumulated, heating_band=band
        )
        rod_release = next_backup_rod_release(
            shortfall_time_in_seconds=state.shortfall_time_in_seconds,
            heating_without_raise=(
                mode == HeatPumpSpaceHeatingMode.HEATING and mode_without_raise == HeatPumpSpaceHeatingMode.HEATING
            ),
            heat_pump_heating_space=stsv.get_input_value(self.space_heating_part_load.actual_ratio_channel) > 0.0,
            water_temperature_in_celsius=stsv.get_input_value(self.water_temperature_input_channel),
            unraised_switch_on_in_celsius=band_without_raise.switch_on_in_celsius,
            release_delay_in_seconds=self.backup_rod_release_delay_in_seconds,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )
        return HeatPumpSpaceHeatingControllerState(
            mode=mode,
            requested_part_load_ratio_sh=requested_part_load_ratio,
            target_temperature_sh_in_celsius=band.target_in_celsius,
            target_temperature_without_raise_in_celsius=band_without_raise.target_in_celsius,
            mode_without_raise=mode_without_raise,
            part_load_ratio_without_raise_sh=self.space_heating_part_load.next_requested_raising_ratio(
                stsv, device_runs=True, target_temperature_in_celsius=band_without_raise.charge_end_in_celsius
            ),
            own_need_electrical_power_in_watt=own_part_load_ratio * full_load_electrical_power_in_watt,
            compressor_starts_in_step=starts.whole_starts,
            cycle_starts_accumulated=starts.remainder,
            cooling_supply_temperature_floor_in_celsius=condensation_floor_in_celsius,
            shortfall_time_in_seconds=rod_release.shortfall_time_in_seconds,
            backup_rod_released=rod_release.backup_rod_released,
        )

    def mode_after_decision(
        self,
        mode: HeatPumpSpaceHeatingMode,
        *,
        stsv: SingleTimeStepValues,
        heating_band: HeatingBand,
    ) -> HeatPumpSpaceHeatingMode:
        """Return the mode after one decision of the configured control law in a heating band.

        Control mode 1 is :meth:`conditions_on_off`, control mode 2 :meth:`conditions_heating_cooling_off`, with the
        buffer's start-of-step temperature, the heating season and, for mode 2, the flow temperature, the cooling
        condition and the heating curve's condensation floor read from ``stsv``. The controller calls it twice per pass:
        with the band the energy manager's raise gives, for the decision it acts on, and with the band without a raise,
        for its own need. For example, heating at 39 °C with a 40 °C switch-off point stays heating.

        Args:
            mode: The mode at the start of the step.
            stsv: The step's values, to read the temperatures, the heating season and the condensation floor from.
            heating_band: The buffer temperatures at which heating starts and ends.

        Returns:
            The mode after the decision.

        Raises:
            ValueError: If the configured control mode is neither 1 nor 2.
        """
        # the heat pump heats only in the heating season the heating curve publishes
        summer_heating_mode = "on" if stsv.get_input_value(self.heating_season_channel) > 0.5 else "off"
        water_temperature_input_in_celsius = stsv.get_input_value(self.water_temperature_input_channel)
        if self.mode == 1:
            return self.conditions_on_off(
                mode,
                water_temperature_input_in_celsius=water_temperature_input_in_celsius,
                heating_band=heating_band,
                summer_heating_mode=summer_heating_mode,
            )
        # mode 2 is the regulated controller (heating, cooling, off); build() admits it only for floor heating
        if self.mode == 2:
            # turning heat pump cooling mode off when the average daily outside temperature is below a certain threshold
            summer_cooling_mode = self.summer_cooling_condition(
                daily_average_outside_temperature_in_celsius=stsv.get_input_value(
                    self.daily_avg_outside_temperature_input_channel
                ),
                set_cooling_threshold_temperature_in_celsius=self.heatpump_controller_config.set_cooling_threshold_outside_temperature_in_celsius,
            )
            return self.conditions_heating_cooling_off(
                mode,
                water_temperature_input_in_celsius=water_temperature_input_in_celsius,
                heating_band=heating_band,
                cooling_set_temperature_in_celsius=stsv.get_input_value(self.supply_temperature_set_channel),
                summer_heating_mode=summer_heating_mode,
                summer_cooling_mode=summer_cooling_mode,
                condensation_floor_in_celsius=stsv.get_input_value(self.condensation_floor_temperature_channel),
            )
        raise ValueError(f"The space-heating controller's mode must be 1 or 2, got {self.mode!r}.")

    @staticmethod
    def pv_mode_part_load_ratio(
        *,
        own_part_load_ratio: float,
        electrical_power_target_in_watt: float,
        full_load_electrical_power_in_watt: float,
        raised_part_load_ratio: float,
    ) -> float:
        """Return the requested space-heating ratio in PV mode, from the energy manager's power target.

        PV mode is on while the energy manager sends a target above 0. The heat pump then runs at least its own need's
        ratio, and the target's share of its full-load electricity as far as the ratio that ends the buffer at its
        raised target allows: ``max(own, min(target / full load, raised))``. Outside PV mode (a target of 0) the
        ratio the controller decided stays as it is. For example, an own ratio of 0.2, a 900 W target, 1,500 W at full
        load and a raised ratio of 1 give 0.6; with a raised ratio of 0.4, because the buffer is near its raised
        limit, 0.4; with an own ratio of 0.7, 0.7.

        Why the raised ratio caps the target: the raise of the buffer is the store the surplus goes into, and once
        the buffer reaches its raised limit, PV mode has nothing left to fill.

        Args:
            own_part_load_ratio: The ratio of the own need, without the raise, from 0 to 1.
            electrical_power_target_in_watt: The energy manager's target, in W, 0 outside PV mode.
            full_load_electrical_power_in_watt: The heat pump's space-heating electricity at full load, in W.
            raised_part_load_ratio: The ratio that ends the buffer at its raised target, from 0 to 1 (1 at and below
                the part-load threshold).

        Returns:
            The requested ratio, from 0 to 1.

        Raises:
            ValueError: If a ratio lies outside [0, 1], the target is negative, or a target above 0 meets a full load
                of 0 W or less, which no ratio can follow.
        """
        PartLoadRule.validated_ratio(own_part_load_ratio, "The own need's part-load ratio")
        PartLoadRule.validated_ratio(raised_part_load_ratio, "The raised part-load ratio")
        if electrical_power_target_in_watt < 0.0:
            raise ValueError(f"The energy manager's power target must not be negative, got {electrical_power_target_in_watt} W.")
        if electrical_power_target_in_watt == 0.0:
            return raised_part_load_ratio
        if full_load_electrical_power_in_watt <= 0.0:
            raise ValueError(
                f"A power target of {electrical_power_target_in_watt} W needs a full-load electricity above 0 W to turn "
                f"into a ratio, got {full_load_electrical_power_in_watt} W."
            )
        target_ratio = electrical_power_target_in_watt / full_load_electrical_power_in_watt
        return max(own_part_load_ratio, min(target_ratio, raised_part_load_ratio))

    #: A sum of fractional starts that lies this close below a whole number counts as that whole number, dimensionless.
    #: It absorbs the rounding of a sum of fractions: 24 steps of 1/24 start each add up to 0.9999999999999999.
    START_COUNT_ROUNDING_TOLERANCE: ClassVar[float] = 1e-9

    def estimated_compressor_starts(
        self,
        stsv: SingleTimeStepValues,
        *,
        accumulated_starts: float,
        heating_band: HeatingBand,
    ) -> "AccumulatedStarts":
        """Return the whole compressor starts the cycle estimate crosses in this step and the fraction it carries on.

        Above the part-load threshold, with a buffer wired and its heat capacity known, the controller estimates the
        starts of the heat pump's hysteresis cycles in the step (:meth:`starts_per_step_of_hysteresis_cycle`) from the
        heat pump's delivered space-heating heat, its minimum output, the buffer's heat capacity, the band between the
        switch-on and switch-off points this pass uses (``heating_band``) and the heat
        pump's minimum times, and adds them to the fraction carried from the steps before (:meth:`whole_starts_of`). At
        and below the threshold, or without a buffer, it estimates nothing: the heat pump runs whole steps there and
        counts its starts from its own on/off state. For example, a 6 h cycle at 900 s gives 1/24 start per step and one
        whole start every 24 steps.

        Args:
            stsv: The step's values, to read the heat pump's delivered heat and minimum output from.
            accumulated_starts: The fraction of a start carried from the steps before, from 0 to 1.
            heating_band: The buffer temperatures at which heating starts and ends in this pass.

        Returns:
            The whole starts of the step and the fraction carried on.
        """
        if self.storage_heat_capacity_in_joule_per_kelvin is None or not self.space_heating_part_load.runs_fractions():
            return AccumulatedStarts(whole_starts=0, remainder=accumulated_starts)
        band_in_kelvin = heating_band.switch_off_in_celsius - heating_band.switch_on_in_celsius
        starts_in_step = self.starts_per_step_of_hysteresis_cycle(
            delivered_thermal_power_in_watt=stsv.get_input_value(self.delivered_thermal_power_channel),
            minimum_thermal_power_in_watt=stsv.get_input_value(self.minimum_thermal_power_channel),
            band_heat_in_joule=self.storage_heat_capacity_in_joule_per_kelvin * band_in_kelvin,
            minimum_running_time_in_seconds=self.heat_pump_minimum_running_time_in_seconds,
            minimum_idle_time_in_seconds=self.heat_pump_minimum_idle_time_in_seconds,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        )
        return self.whole_starts_of(accumulated_starts=accumulated_starts, starts_in_step=starts_in_step)

    @staticmethod
    def starts_per_step_of_hysteresis_cycle(
        *,
        delivered_thermal_power_in_watt: float,
        minimum_thermal_power_in_watt: float,
        band_heat_in_joule: float,
        minimum_running_time_in_seconds: float,
        minimum_idle_time_in_seconds: float,
        seconds_per_timestep: float,
    ) -> float:
        """Return the compressor starts of a step whose delivered mean power lies below the minimum output, a fraction.

        Terms: the delivered mean power ``P`` is the heat pump's space-heating heat averaged over the step; the minimum
        output ``P_min`` is the lowest power its compressor holds; the band heat ``Q`` is the heat the buffer takes
        between the switch-on and the switch-off point, its heat capacity times the band. A step at or above the
        minimum output is continuous running, and a step without load has no cycle: both give 0. Below the minimum
        output the machine heats the buffer through the band at ``P_min - P`` while the house draws ``P``, and rests
        while the house drains it at ``P``: ``t_on = Q / (P_min - P)``, ``t_off = Q / P``, each at least the heat
        pump's minimum running and idle time, and the step holds ``dt / (t_on + t_off)`` starts.

        For example, a buffer of 1.613 MJ/K over a 10 K band holds 16.13 MJ. At 900 W delivered and 1945 W minimum
        output the machine runs 15435 s and rests 17922 s, so a 900 s step holds 0.0270 starts.

        Why the hysteresis cycle: above the part-load threshold a step is longer than a cycle, and the heat pump's
        on/off state cannot show the cycles inside it. The minimum times give only the most starts they allow, an
        upper bound, not the expected count.

        Args:
            delivered_thermal_power_in_watt: The heat pump's space-heating heat, the mean over the step, in W; 0 or less
                is a step without load.
            minimum_thermal_power_in_watt: The heat pump's minimum thermal output, in W, 0 or more.
            band_heat_in_joule: The heat the buffer takes across the hysteresis band, in J, above 0.
            minimum_running_time_in_seconds: The shortest on phase, in s, 0 or more.
            minimum_idle_time_in_seconds: The shortest off phase, in s, 0 or more.
            seconds_per_timestep: The step length, in s.

        Returns:
            The starts in the step, 0 or more, a fraction of a start in general.

        Raises:
            ValueError: If the band heat is not above 0 J, or a minimum time or the minimum output is negative. A
                non-finite value is caught once after the run (setup rule AR-01), not on every step.
        """
        if band_heat_in_joule <= 0.0:
            raise ValueError(f"The buffer's band heat is a heat above 0 J, got {band_heat_in_joule!r} J.")
        if minimum_running_time_in_seconds < 0.0 or minimum_idle_time_in_seconds < 0.0 or minimum_thermal_power_in_watt < 0.0:
            raise ValueError(
                "The heat pump's minimum running time, minimum idle time and minimum output are 0 or more, got "
                f"{minimum_running_time_in_seconds!r} s, {minimum_idle_time_in_seconds!r} s and "
                f"{minimum_thermal_power_in_watt!r} W."
            )
        if delivered_thermal_power_in_watt <= 0.0 or delivered_thermal_power_in_watt >= minimum_thermal_power_in_watt:
            return 0.0
        on_phase_in_seconds = max(
            band_heat_in_joule / (minimum_thermal_power_in_watt - delivered_thermal_power_in_watt),
            minimum_running_time_in_seconds,
        )
        off_phase_in_seconds = max(band_heat_in_joule / delivered_thermal_power_in_watt, minimum_idle_time_in_seconds)
        return seconds_per_timestep / (on_phase_in_seconds + off_phase_in_seconds)

    @classmethod
    def whole_starts_of(cls, *, accumulated_starts: float, starts_in_step: float) -> "AccumulatedStarts":
        """Return the whole starts a carried fraction and a step's starts cross together, and the fraction left over.

        The estimate gives a fraction of a start per step; only whole starts are published, the rest is carried to
        the next step. A sum within :attr:`START_COUNT_ROUNDING_TOLERANCE` below a whole number counts as that number.
        For example, 0.95 carried and 0.1 in the step give 1 start and 0.05 carried on; 0.2 and 2.9 give 3 and 0.1.

        Args:
            accumulated_starts: The fraction carried from the steps before, from 0 to 1.
            starts_in_step: The step's starts, 0 or more.

        Returns:
            The whole starts and the fraction carried on.

        Raises:
            ValueError: If either value is negative. A non-finite value is caught once after the run (setup rule
                AR-01), not on every step.
        """
        if accumulated_starts < 0.0 or starts_in_step < 0.0:
            raise ValueError(f"Carried and estimated starts are 0 or more, got {accumulated_starts!r} and {starts_in_step!r}.")
        total = accumulated_starts + starts_in_step
        whole_starts = math.floor(total + cls.START_COUNT_ROUNDING_TOLERANCE)
        # the tolerance can make the whole starts exceed the total by less than itself: no fraction is left then
        return AccumulatedStarts(whole_starts=whole_starts, remainder=max(total - whole_starts, 0.0))

    def publish(self, *, stsv: SingleTimeStepValues, state: HeatPumpSpaceHeatingControllerState) -> None:
        """Write the outputs that belong to ``state``: the mode, the ratio, both targets, the own need and the floor.

        Args:
            stsv: The step's values, to write the outputs to.
            state: The state whose outputs are written.
        """
        stsv.set_output_value(self.state_channel, state.mode.value)
        stsv.set_output_value(self.space_heating_part_load.requested_ratio_channel, state.requested_part_load_ratio_sh)
        if self.space_heating_part_load.target_channel is not None:
            stsv.set_output_value(self.space_heating_part_load.target_channel, state.target_temperature_sh_in_celsius)
        stsv.set_output_value(
            self.target_temperature_without_raise_channel, state.target_temperature_without_raise_in_celsius
        )
        stsv.set_output_value(self.own_need_channel, state.own_need_electrical_power_in_watt)
        stsv.set_output_value(self.compressor_starts_channel, state.compressor_starts_in_step)
        stsv.set_output_value(self.cooling_supply_temperature_floor_channel, state.cooling_supply_temperature_floor_in_celsius)
        stsv.set_output_value(self.backup_rod_released_channel, 1.0 if state.backup_rod_released else 0.0)

    def publish_forced(self, *, stsv: SingleTimeStepValues, state: HeatPumpSpaceHeatingControllerState) -> None:
        """Write the outputs of a forced pass: those of ``state``, except the requested ratio above the threshold.

        Above the threshold with the buffer wired the requested ratio becomes the actual ratio the heat pump reports it
        ran with, so the charge stops changing; the state keeps the ratio its pass decided. At and below the threshold,
        or without the buffer, the ratio is the state's, like every other output.

        Args:
            stsv: The step's values.
            state: The state of the last unforced pass.
        """
        self.publish(stsv=stsv, state=state)
        self.space_heating_part_load.publish_held(stsv)

    @staticmethod
    def cooling_target_temperature_in_celsius(
        *,
        cooling_set_temperature_in_celsius: float,
        lower_temperature_offset_in_kelvin: float,
        condensation_floor_in_celsius: float,
    ) -> float:
        """Return the buffer temperature at which control mode 2 stops cooling, in °C.

        It is the cooling set temperature less the lower offset of the hysteresis band, but never below the
        condensation floor the heating curve publishes: colder water would let room air condense on a floor-heating
        circuit. For example, a 20 °C set temperature, a 5 K lower offset and a 19 °C floor give 19 °C, and the same
        set temperature with no offset gives 20 °C. A cooling charge above the part-load threshold ends
        at this temperature or a little above it (:meth:`coarse_step_cooling_floor_in_celsius`), never below.

        Args:
            cooling_set_temperature_in_celsius: The flow temperature the circuit asks for, in °C; the cooling set
                temperature of control mode 2.
            lower_temperature_offset_in_kelvin: How far below that temperature the controller would end cooling, in K.
            condensation_floor_in_celsius: The lowest supply temperature of a cooling circuit, in °C, as the heating
                curve publishes it.

        Returns:
            The cooling target, in °C, at or above the condensation floor.
        """
        return max(cooling_set_temperature_in_celsius - lower_temperature_offset_in_kelvin, condensation_floor_in_celsius)

    def cooling_switch_on_temperature_in_celsius(
        self, *, cooling_set_temperature_in_celsius: float, cooling_target_in_celsius: float
    ) -> float:
        """Return the buffer temperature above which control mode 2 starts cooling, in °C.

        It is the cooling set temperature plus the upper offset of the hysteresis band, and never below the cooling
        target. For example, a 20 °C set temperature with a 5 K upper offset gives 25 °C.

        Args:
            cooling_set_temperature_in_celsius: The flow temperature the circuit asks for, in °C.
            cooling_target_in_celsius: The temperature at which cooling ends, in °C.

        Returns:
            The switch-on temperature, in °C.
        """
        return max(cooling_set_temperature_in_celsius + self.upper_temperature_offset_for_state_conditions_in_celsius, cooling_target_in_celsius)

    @classmethod
    def coarse_step_cooling_floor_in_celsius(
        cls, *, cooling_target_in_celsius: float, cooling_switch_on_in_celsius: float, buffer_start_in_celsius: float,
        buffer_end_in_celsius: float, buffer_end_without_heat_pump_in_celsius: float, actual_part_load_ratio: float,
    ) -> float:
        """Return the buffer temperature a cooling charge above the part-load threshold aims to end at, in °C.

        A charge that ends at the cooling target switches cooling off in the next step. In a warm afternoon the buffer
        then warms up for hours in which a heat pump at 60 s cools on. So the charge holds the buffer a little above the
        target (:attr:`SHARE_OF_COOLING_BAND_IN_HOLD_TARGET`) as long as the house needs much cooling, and ends at the
        target when it needs little:

        * a buffer that starts above the hold temperature is cooled to the hold temperature;
        * a buffer that starts at it is held there if that takes at least :attr:`SHARE_OF_STEP_THAT_KEEPS_COOLING_ON`
          of the step, and else cooled to the target.

        For example, with a band from 20 to 25 °C the charge holds 20.75 °C. A buffer that starts there, ends at
        25.25 °C without the heat pump and at 20 °C with a whole step of it needs 0.86 of the step to be held and is held.
        One that ends at 21.5 °C without it and at 16.25 °C with it needs 0.14 and is cooled to 20 °C.

        The two end temperatures and the ratio come from the same pass, and the buffer's fall grows in proportion to
        the ratio, so the share needed is the same at every ratio above 0. At a ratio of 0 it is unknown and the charge
        holds. A buffer that warms past the hold temperature always gets a charge, so the request settles.

        Args:
            cooling_target_in_celsius: The temperature at which cooling ends, in °C.
            cooling_switch_on_in_celsius: The temperature above which cooling starts, in °C.
            buffer_start_in_celsius: The buffer's temperature at the start of the step, in °C.
            buffer_end_in_celsius: Its temperature at the end of the step, in °C.
            buffer_end_without_heat_pump_in_celsius: The same if the heat pump had stood still, in °C.
            actual_part_load_ratio: The fraction of the step the heat pump cooled, from 0 to 1.

        Returns:
            The temperature to end the step at, in °C: the hold temperature or the cooling target.
        """
        hold_in_celsius = cooling_target_in_celsius + cls.SHARE_OF_COOLING_BAND_IN_HOLD_TARGET * (
            cooling_switch_on_in_celsius - cooling_target_in_celsius
        )
        if buffer_start_in_celsius > hold_in_celsius + PartLoadRule.TARGET_BAND_IN_KELVIN:
            return hold_in_celsius
        warming_past_hold_in_kelvin = buffer_end_without_heat_pump_in_celsius - hold_in_celsius
        fall_in_kelvin = buffer_end_without_heat_pump_in_celsius - buffer_end_in_celsius
        needs_little_cooling = warming_past_hold_in_kelvin <= 0.0 or (
            actual_part_load_ratio * warming_past_hold_in_kelvin < cls.SHARE_OF_STEP_THAT_KEEPS_COOLING_ON * fall_in_kelvin
        )
        return cooling_target_in_celsius if needs_little_cooling else hold_in_celsius

    def conditions_on_off(
        self,
        mode: HeatPumpSpaceHeatingMode,
        *,
        water_temperature_input_in_celsius: float,
        heating_band: HeatingBand,
        summer_heating_mode: str,
    ) -> HeatPumpSpaceHeatingMode:
        """Return the mode of control mode 1 (on/off) after one decision on the buffer's start temperature.

        Heating switches off above the switch-off point or outside the heating season; off switches to heating below
        the switch-on point in the heating season (:meth:`heating_switch_temperatures_in_celsius`); inside the band the
        mode stays. For example, with the switch points 30 °C and 40 °C, heating at 39 °C stays heating and heating at
        41 °C switches off.

        Args:
            mode: The mode at the start of the step.
            water_temperature_input_in_celsius: The buffer's start-of-step temperature, in °C.
            heating_band: The buffer temperatures at which heating starts and ends.
            summer_heating_mode: "on" in the heating season, "off" outside it.

        Returns:
            The mode after the decision.

        Raises:
            ValueError: If ``mode`` is cooling, which control mode 1 never decides.
        """
        if mode == HeatPumpSpaceHeatingMode.HEATING:
            heating_ends = water_temperature_input_in_celsius > heating_band.switch_off_in_celsius or summer_heating_mode == "off"
            return HeatPumpSpaceHeatingMode.OFF if heating_ends else mode
        if mode == HeatPumpSpaceHeatingMode.OFF:
            heating_starts = self.heating_is_due(water_temperature_input_in_celsius, heating_band.switch_on_in_celsius, summer_heating_mode)
            return HeatPumpSpaceHeatingMode.HEATING if heating_starts else mode
        raise ValueError(f"{self.component_name}: control mode 1 has no mode {mode!r}.")

    def heating_switch_temperatures_in_celsius(
        self,
        set_heating_flow_temperature_in_celsius: float,
        upper_temperature_offset_for_state_conditions_in_celsius: float,
        lower_temperature_offset_for_state_conditions_in_celsius: float,
        storage_temperature_modifier: float,
        *,
        maximal_switch_off_temperature_in_celsius: float,
    ) -> Tuple[float, float]:
        """Return the water temperatures at which the machine starts and stops heating.

        The hysteresis band puts the switch-on point ``lower_temperature_offset`` below the flow
        temperature the emitter circuit asks for, and the switch-off point ``upper_temperature_offset``
        above it. A floor-heating curve asks for barely more than the room setpoint in mild
        weather (about 23 °C at 21 °C), which put the switch-on point below the room temperature:
        the buffer, sitting at room temperature, never reached it, and the machine stayed off
        from spring to autumn while the room cooled to 18 °C (hisim-q1rm). The switch-on point is
        therefore never below the building's heating setpoint, since water colder than that
        cannot heat the room.

        The switch-off point is floored the same way, at least ``upper_temperature_offset`` above
        the switch-on point: a flow request below ``room setpoint - upper_temperature_offset``
        would otherwise put it below the switch-on point, and the machine would toggle every
        step. The invariant is ``switch-off - switch-on >= upper_temperature_offset``, the
        storage modifier included, since the modifier raises both points alike. Wherever the
        flow temperature is at or above the room setpoint -- which the heat distribution
        controller's heating curve guarantees, its lowest flow being the room setpoint -- the
        switch-off point is exactly ``flow + upper_temperature_offset + modifier``, as it always was.

        Near the heat pump's supply limit the switch-off point stops at the highest one, and the switch-on point stays
        ``upper_temperature_offset`` below it. For example, a 74 °C flow with 5 K offsets and a highest switch-off point
        of 73 °C switches on below 68 °C and off above 73 °C.

        Args:
            set_heating_flow_temperature_in_celsius: The flow temperature the circuit asks for.
            upper_temperature_offset_for_state_conditions_in_celsius: The upper half of the band.
            lower_temperature_offset_for_state_conditions_in_celsius: The lower half of the band.
            storage_temperature_modifier: The energy management system's raise of the target.
            maximal_switch_off_temperature_in_celsius: The highest switch-off point, in °C (:meth:`heating_band`).

        Returns:
            The switch-on and the switch-off temperature in °C.
        """
        switch_on_without_modifier_in_celsius = max(
            set_heating_flow_temperature_in_celsius - lower_temperature_offset_for_state_conditions_in_celsius,
            self.set_heating_temperature_for_building_in_celsius,
        )
        switch_off_without_modifier_in_celsius = (
            max(set_heating_flow_temperature_in_celsius, switch_on_without_modifier_in_celsius)
            + upper_temperature_offset_for_state_conditions_in_celsius
        )
        return (
            min(
                switch_on_without_modifier_in_celsius + storage_temperature_modifier,
                maximal_switch_off_temperature_in_celsius - upper_temperature_offset_for_state_conditions_in_celsius,
            ),
            min(
                switch_off_without_modifier_in_celsius + storage_temperature_modifier,
                maximal_switch_off_temperature_in_celsius,
            ),
        )

    @staticmethod
    def heating_is_due(
        water_temperature_input_in_celsius: float,
        switch_on_temperature_in_celsius: float,
        summer_heating_mode: str,
    ) -> bool:
        """Return whether an idle machine starts heating: the water is below the switch-on point in the heating season.

        For example, water at 29 °C below a 30 °C switch-on point starts heating in the heating season ("on") and not
        outside it ("off").

        Args:
            water_temperature_input_in_celsius: The buffer's start-of-step temperature, in °C.
            switch_on_temperature_in_celsius: The switch-on point, in °C.
            summer_heating_mode: "on" in the heating season, "off" outside it.

        Returns:
            Whether the machine starts heating.
        """
        return water_temperature_input_in_celsius < switch_on_temperature_in_celsius and summer_heating_mode == "on"

    def conditions_heating_cooling_off(
        self,
        mode: HeatPumpSpaceHeatingMode,
        *,
        water_temperature_input_in_celsius: float,
        heating_band: HeatingBand,
        cooling_set_temperature_in_celsius: float,
        summer_heating_mode: str,
        summer_cooling_mode: str,
        condensation_floor_in_celsius: float,
    ) -> HeatPumpSpaceHeatingMode:
        """Return the mode of control mode 2 (heating, cooling, off) after one decision on the buffer's start temperature.

        Heating switches off at or above the switch-off point or outside the heating season; cooling switches off at or
        below its cooling target, the flow temperature less the lower offset raised to the condensation floor, or when
        it is too cold for cooling; off starts heating below the switch-on point in the heating season
        (:meth:`heating_is_due`), else cooling above the flow temperature plus the upper offset, never at or below the
        floor, when it is warm enough. For example, off at 41 °C with a 35 °C flow temperature, 5 K offsets and the
        cooling season on switches to cooling.

        Args:
            mode: The mode at the start of the step.
            water_temperature_input_in_celsius: The buffer's start-of-step temperature, in °C.
            heating_band: The buffer temperatures at which heating starts and ends.
            cooling_set_temperature_in_celsius: The flow temperature the circuit asks for, in °C, around which cooling
                starts and ends.
            summer_heating_mode: "on" in the heating season, "off" outside it.
            summer_cooling_mode: "on" when it is warm enough for cooling (:meth:`summer_cooling_condition`).
            condensation_floor_in_celsius: The heating curve's condensation floor, in °C, below which no cooling
                target lies.

        Returns:
            The mode after the decision.
        """
        # Todo: storage temperature modifier is only working for heating so far. Implement for cooling similar
        cooling_target_in_celsius = self.cooling_target_temperature_in_celsius(
            cooling_set_temperature_in_celsius=cooling_set_temperature_in_celsius,
            lower_temperature_offset_in_kelvin=self.lower_temperature_offset_for_state_conditions_in_celsius,
            condensation_floor_in_celsius=condensation_floor_in_celsius,
        )
        if mode == HeatPumpSpaceHeatingMode.HEATING:
            heating_ends = water_temperature_input_in_celsius >= heating_band.switch_off_in_celsius or summer_heating_mode == "off"
            return HeatPumpSpaceHeatingMode.OFF if heating_ends else mode
        if mode == HeatPumpSpaceHeatingMode.COOLING:
            cooling_ends = (
                water_temperature_input_in_celsius <= cooling_target_in_celsius or summer_cooling_mode == "off"
            )
            return HeatPumpSpaceHeatingMode.OFF if cooling_ends else mode
        if self.heating_is_due(water_temperature_input_in_celsius, heating_band.switch_on_in_celsius, summer_heating_mode):
            return HeatPumpSpaceHeatingMode.HEATING
        # heat pump is only turned on for cooling if the water temperature is above a certain flow temperature
        # and if the avg daily outside temperature is warm enough (summer cooling mode on). The cooling target
        # keeps a buffer at or below the condensation floor out of the cooling state altogether.
        cooling_is_due = (
            water_temperature_input_in_celsius
            > self.cooling_switch_on_temperature_in_celsius(
                cooling_set_temperature_in_celsius=cooling_set_temperature_in_celsius,
                cooling_target_in_celsius=cooling_target_in_celsius,
            )
            and summer_cooling_mode == "on"
        )
        return HeatPumpSpaceHeatingMode.COOLING if cooling_is_due else mode

    def summer_cooling_condition(
        self,
        daily_average_outside_temperature_in_celsius: float,
        set_cooling_threshold_temperature_in_celsius: Optional[float],
    ) -> str:
        """Set conditions for the heat pump."""

        # if no cooling threshold is set, cooling is always possible no matter what daily outside temperature
        if set_cooling_threshold_temperature_in_celsius is None:
            cooling_mode = "on"

        # it is hot enough for cooling
        elif daily_average_outside_temperature_in_celsius > set_cooling_threshold_temperature_in_celsius:
            cooling_mode = "on"

        # it is too cold for cooling
        elif daily_average_outside_temperature_in_celsius < set_cooling_threshold_temperature_in_celsius:
            cooling_mode = "off"

        else:
            raise ValueError(
                f"daily average temperature {daily_average_outside_temperature_in_celsius}°C"
                f"or cooling threshold temperature {set_cooling_threshold_temperature_in_celsius}°C is not acceptable."
            )

        return cooling_mode

    def get_component_kpi_entries(self, all_outputs: List, postprocessing_results: pd.DataFrame) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        return []
