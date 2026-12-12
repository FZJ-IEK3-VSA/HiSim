"""Case B and its floor-heated twin: a streaming measurement rig for the heat pump's rod share.

Case B is the recorded ``household_heatpump_building_sizer`` twin put on the unrenovated 1860–1918 TABULA row, with
radiators sized from that house's own 16,270 W heating load and pinned to the 70/55 °C design point: the retrofit
case, a heat pump on old radiators kept at 70/55 °C. The pin (``emitter_design_supply_class: CONVENTIONAL`` on the
heat distribution controller) is needed since #1369 (2026-12-12): left to sizing, radiators under a heat pump are
designed at 55/45 °C, which gives a different house whose heat pump needs no rod in the January week. Today's
installer margin gives the radiators 1.1 times their rating at the same design-day supply, so the derived heating
curve is unchanged. The air/water heat pump, buffer, domestic hot water, PV, battery and energy manager stay as
recorded. The rig also runs case B with the design point left to sizing (``case_b_auto_emitters``, 55/45 °C on main of
2026-12-12) and the recorded floor-heated twin unchanged. All three use the shipped predefined occupancy profile, so a
measurement needs neither the local LoadProfileGenerator nor credentials.

The runner reads the outputs of every converged step directly from the simulator's value vector. It writes no result
frame and asks for no post-processing: a full year at 60 s has 525,600 steps and 205 outputs, so keeping that frame
would cost close to a gigabyte per run. It books energy from the mean power over a step and counts the steps the
simulator forced to converge. The charge-target law is a Strategy on the controller class, added by the patch
``charge_target_strategy.patch`` beside this file; this rig supplies two measurement-only alternatives, selects one on
the class before the system is built and puts the shipped law back after the run. No alternative law ships.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import ClassVar, Dict, List, NamedTuple, Sequence, Tuple, cast

import numpy as np
import yaml

from hisim import log
from hisim.calculation_scope import CalculationScope
from hisim.component import ComponentOutput, SingleTimeStepValues
from hisim.components.building.building import Building
from hisim.components.heat_distribution_system import HeatDistribution, HeatDistributionSystemType
from hisim.components.loadprofilegenerator_utsp_connector import LpgDataAcquisitionMode
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    SpaceHeatingChargeTargetStrategy,
    SpaceHeatingEndTarget,
)
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.loadtypes import DesignSupplyClass
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.simulator import Simulator


class MeasuredChargeTargetStrategies:
    """The two charge-target laws the measurement compares with the shipped end target.

    ``end_at_supply_in_celsius`` drops the upper offset. ``midpoint_of_step_in_celsius`` ends a part-load step so that
    the mean of the buffer's start and end temperatures is at the shipped law's target, capped at the 60 s switch-off
    point; fine steps keep the shipped target, so the 60 s reference does not move. These laws live under ``tests/``
    because the owner's decision of 2026-12-10 did not adopt either of them.
    """

    @staticmethod
    def end_at_supply_in_celsius(
        *,
        supply_temperature_set_in_celsius: float,
        storage_temperature_modifier_in_kelvin: float,
        upper_temperature_offset_in_kelvin: float,
        start_temperature_in_celsius: float,
        share_of_upper_offset: float,
        part_load_is_active: bool,
    ) -> float:
        """Return the supply temperature plus the energy manager's raise, in °C."""
        del upper_temperature_offset_in_kelvin, start_temperature_in_celsius, share_of_upper_offset, part_load_is_active
        return supply_temperature_set_in_celsius + storage_temperature_modifier_in_kelvin

    @staticmethod
    def midpoint_of_step_in_celsius(
        *,
        supply_temperature_set_in_celsius: float,
        storage_temperature_modifier_in_kelvin: float,
        upper_temperature_offset_in_kelvin: float,
        start_temperature_in_celsius: float,
        share_of_upper_offset: float,
        part_load_is_active: bool,
    ) -> float:
        """Return the end temperature whose mean with the start is half the upper offset above the supply, in °C."""
        wanted_mean_in_celsius = (
            supply_temperature_set_in_celsius
            + storage_temperature_modifier_in_kelvin
            + share_of_upper_offset * upper_temperature_offset_in_kelvin
        )
        if not part_load_is_active:
            return wanted_mean_in_celsius
        switch_off_temperature_in_celsius = (
            supply_temperature_set_in_celsius
            + storage_temperature_modifier_in_kelvin
            + upper_temperature_offset_in_kelvin
        )
        return min(2.0 * wanted_mean_in_celsius - start_temperature_in_celsius, switch_off_temperature_in_celsius)


class MeasurementCase(str, Enum):
    """Which energy system a measurement runs.

    ``CASE_B`` is the retrofit on radiators pinned to 70/55 °C; ``CASE_B_AUTO_EMITTERS`` is the same house with the
    radiators' design point left to sizing, 55/45 °C under a heat pump on main of 2026-12-12; ``FLOOR_TWIN`` is the
    recorded floor-heated twin.
    """

    CASE_B = "case_b"
    CASE_B_AUTO_EMITTERS = "case_b_auto_emitters"
    FLOOR_TWIN = "floor_twin"


class MeasurementWindow(str, Enum):
    """The two periods the owner's decision names."""

    JANUARY_WEEK = "january_week"
    YEAR = "year"


class TargetRule(str, Enum):
    """The three charge-target laws the measurement compares."""

    END_HALF_OFFSET = "end_half_offset"
    END_AT_SUPPLY = "end_at_supply"
    MIDPOINT = "midpoint"


@dataclass(frozen=True)
class Measurement:
    """One run: an energy system, a period, a step length and a charge-target law."""

    case: MeasurementCase
    window: MeasurementWindow
    target_rule: TargetRule
    seconds_per_timestep: int

    @property
    def label(self) -> str:
        """Return a filesystem-safe name for this run."""
        return f"{self.case.value}_{self.window.value}_{self.seconds_per_timestep}s_{self.target_rule.value}"


@dataclass(frozen=True)
class MeasurementResult:
    """The measured figures of one run, all energies in kWh and temperatures in °C."""

    case: str
    window: str
    target_rule: str
    seconds_per_timestep: int
    steps: int
    heating_rod_electricity_in_kwh: float
    space_heating_heating_rod_electricity_in_kwh: float
    rod_share_of_heat_pump_heat_in_percent: float
    space_heating_rod_share_of_space_heating_heat_in_percent: float
    heat_pump_heat_in_kwh: float
    reached_supply_mean_in_celsius: float
    reached_supply_p99_in_celsius: float
    delivered_heat_in_kwh: float
    space_heating_compressor_electricity_in_kwh: float
    compressor_electricity_in_kwh: float
    space_heating_electricity_in_kwh: float
    total_heat_pump_electricity_in_kwh: float
    hours_below_20_degrees_celsius: float
    forced_steps: int
    largest_pass_count: int


class MetricChannels(NamedTuple):
    """The indexes of the output values one measurement step reads."""

    heating_rod_electrical_power_in_watt_index: int
    heat_pump_on_off_state_index: int
    thermal_power_space_heating_in_watt_index: int
    thermal_power_hot_water_in_watt_index: int
    compressor_space_heating_electrical_power_in_watt_index: int
    compressor_hot_water_electrical_power_in_watt_index: int
    total_heat_pump_electrical_power_in_watt_index: int
    heat_delivered_in_watt_index: int
    supply_temperature_in_celsius_index: int
    distribution_mass_flow_in_kg_per_second_index: int
    indoor_air_temperature_in_celsius_index: int


def weighted_mean_in_celsius(*, values_in_celsius: Sequence[float], weights_in_kg_per_second: Sequence[float]) -> float:
    """Return the mass-flow-weighted mean of water supply temperatures, in °C.

    For example, one step at 60 °C and 0.2 kg/s and one at 70 °C and 0.6 kg/s give 67.5 °C.

    Args:
        values_in_celsius: The supply temperature of every step with flowing water, in °C.
        weights_in_kg_per_second: The distribution circuit's mass flow in each of those steps, in kg/s.

    Returns:
        The weighted mean, in °C.

    Raises:
        ValueError: If the two sequences differ in length or are empty, or a weight is negative or not finite, or
            the weights sum to zero.
    """
    if len(values_in_celsius) != len(weights_in_kg_per_second) or not values_in_celsius:
        raise ValueError("A weighted mean needs one positive mass flow for every supply temperature.")
    temperatures = np.asarray(values_in_celsius, dtype=float)
    weights = np.asarray(weights_in_kg_per_second, dtype=float)
    if not np.all(np.isfinite(weights)) or float(weights.sum()) <= 0.0 or np.any(weights < 0.0):
        raise ValueError("The mass-flow weights must be finite, non-negative and not all zero.")
    return float(np.average(temperatures, weights=weights))


def weighted_percentile_in_celsius(
    *, values_in_celsius: Sequence[float], weights_in_kg_per_second: Sequence[float], quantile: float
) -> float:
    """Return a mass-flow-weighted percentile of water supply temperatures, in °C.

    The percentile is the temperature at which the cumulative mass flow reaches ``quantile`` of its total. For example,
    60 °C at 0.2 kg/s and 70 °C at 0.6 kg/s give 70 °C at the 0.5 quantile and 60 °C at the 0.2 quantile.

    Args:
        values_in_celsius: The supply temperature of every step with flowing water, in °C.
        weights_in_kg_per_second: The distribution circuit's mass flow in each of those steps, in kg/s.
        quantile: The fraction of the total mass flow at which to read the temperature, from 0 to 1.

    Returns:
        The weighted percentile, in °C.

    Raises:
        ValueError: If the sequences differ in length or are empty, the quantile is outside [0, 1], or a weight is
            negative or not finite, or the weights sum to zero.
    """
    if len(values_in_celsius) != len(weights_in_kg_per_second) or not values_in_celsius:
        raise ValueError("A weighted percentile needs one positive mass flow for every supply temperature.")
    if not 0.0 <= quantile <= 1.0:
        raise ValueError(f"A quantile is a fraction from 0 to 1, not {quantile}.")
    temperatures = np.asarray(values_in_celsius, dtype=float)
    weights = np.asarray(weights_in_kg_per_second, dtype=float)
    if not np.all(np.isfinite(weights)) or float(weights.sum()) <= 0.0 or np.any(weights < 0.0):
        raise ValueError("The mass-flow weights must be finite, non-negative and not all zero.")
    order = np.argsort(temperatures)
    cumulative_weights = np.cumsum(weights[order])
    position = int(np.searchsorted(cumulative_weights, quantile * cumulative_weights[-1], side="left"))
    return float(temperatures[order[min(position, len(temperatures) - 1)]])


@dataclass
class RunAccumulator:
    """The sums and supply samples of one streamed simulation."""

    WATT_SECONDS_PER_KILOWATT_HOUR: ClassVar[float] = 3.6e6
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    P99_QUANTILE: ClassVar[float] = 0.99
    HOT_WATER_STATE: ClassVar[float] = 2.0
    ROOM_TEMPERATURE_THRESHOLD_IN_CELSIUS: ClassVar[float] = 20.0

    seconds_per_timestep: int
    steps: int = 0
    heating_rod_power_in_watt_steps: float = 0.0
    space_heating_heating_rod_power_in_watt_steps: float = 0.0
    thermal_power_space_heating_in_watt_steps: float = 0.0
    thermal_power_hot_water_in_watt_steps: float = 0.0
    compressor_space_heating_power_in_watt_steps: float = 0.0
    compressor_hot_water_power_in_watt_steps: float = 0.0
    total_heat_pump_power_in_watt_steps: float = 0.0
    delivered_heat_in_watt_steps: float = 0.0
    hours_below_20_degrees_celsius: float = 0.0
    forced_steps: int = 0
    largest_pass_count: int = 0
    supply_temperatures_in_celsius: List[float] = field(default_factory=list)
    supply_mass_flows_in_kg_per_second: List[float] = field(default_factory=list)

    def add_step(self, values: List[float], channels: MetricChannels, *, passes: int, forced: bool) -> None:
        """Book one converged step's mean powers, temperatures, comfort and convergence."""
        self.steps += 1
        self.largest_pass_count = max(self.largest_pass_count, passes)
        self.forced_steps += int(forced)
        rod_power_in_watt = float(values[channels.heating_rod_electrical_power_in_watt_index])
        self.heating_rod_power_in_watt_steps += rod_power_in_watt
        if float(values[channels.heat_pump_on_off_state_index]) != self.HOT_WATER_STATE:
            self.space_heating_heating_rod_power_in_watt_steps += rod_power_in_watt
        self.thermal_power_space_heating_in_watt_steps += max(
            0.0, float(values[channels.thermal_power_space_heating_in_watt_index])
        )
        self.thermal_power_hot_water_in_watt_steps += max(0.0, float(values[channels.thermal_power_hot_water_in_watt_index]))
        self.compressor_space_heating_power_in_watt_steps += float(
            values[channels.compressor_space_heating_electrical_power_in_watt_index]
        )
        self.compressor_hot_water_power_in_watt_steps += float(values[channels.compressor_hot_water_electrical_power_in_watt_index])
        self.total_heat_pump_power_in_watt_steps += float(values[channels.total_heat_pump_electrical_power_in_watt_index])
        self.delivered_heat_in_watt_steps += float(values[channels.heat_delivered_in_watt_index])
        if float(values[channels.indoor_air_temperature_in_celsius_index]) < self.ROOM_TEMPERATURE_THRESHOLD_IN_CELSIUS:
            self.hours_below_20_degrees_celsius += self.seconds_per_timestep / self.SECONDS_PER_HOUR
        mass_flow_in_kg_per_second = float(values[channels.distribution_mass_flow_in_kg_per_second_index])
        if mass_flow_in_kg_per_second > 0.0:
            self.supply_temperatures_in_celsius.append(float(values[channels.supply_temperature_in_celsius_index]))
            self.supply_mass_flows_in_kg_per_second.append(mass_flow_in_kg_per_second)

    def result(self, measurement: Measurement) -> MeasurementResult:
        """Return the measurement's energies, rod shares, supply temperatures and convergence figures."""
        conversion_in_kilowatt_hour_per_watt_step = self.seconds_per_timestep / self.WATT_SECONDS_PER_KILOWATT_HOUR
        heating_rod_electricity_in_kwh = self.heating_rod_power_in_watt_steps * conversion_in_kilowatt_hour_per_watt_step
        space_heating_heating_rod_electricity_in_kwh = (
            self.space_heating_heating_rod_power_in_watt_steps * conversion_in_kilowatt_hour_per_watt_step
        )
        heat_pump_heat_in_kwh = (
            self.thermal_power_space_heating_in_watt_steps + self.thermal_power_hot_water_in_watt_steps
        ) * conversion_in_kilowatt_hour_per_watt_step
        space_heating_heat_in_kwh = self.thermal_power_space_heating_in_watt_steps * conversion_in_kilowatt_hour_per_watt_step
        space_heating_compressor_electricity_in_kwh = (
            self.compressor_space_heating_power_in_watt_steps * conversion_in_kilowatt_hour_per_watt_step
        )
        compressor_electricity_in_kwh = space_heating_compressor_electricity_in_kwh + (
            self.compressor_hot_water_power_in_watt_steps * conversion_in_kilowatt_hour_per_watt_step
        )
        return MeasurementResult(
            case=measurement.case.value,
            window=measurement.window.value,
            target_rule=measurement.target_rule.value,
            seconds_per_timestep=measurement.seconds_per_timestep,
            steps=self.steps,
            heating_rod_electricity_in_kwh=heating_rod_electricity_in_kwh,
            space_heating_heating_rod_electricity_in_kwh=space_heating_heating_rod_electricity_in_kwh,
            rod_share_of_heat_pump_heat_in_percent=share_in_percent(heating_rod_electricity_in_kwh, heat_pump_heat_in_kwh),
            space_heating_rod_share_of_space_heating_heat_in_percent=share_in_percent(
                space_heating_heating_rod_electricity_in_kwh, space_heating_heat_in_kwh
            ),
            heat_pump_heat_in_kwh=heat_pump_heat_in_kwh,
            reached_supply_mean_in_celsius=weighted_mean_in_celsius(
                values_in_celsius=self.supply_temperatures_in_celsius,
                weights_in_kg_per_second=self.supply_mass_flows_in_kg_per_second,
            ),
            reached_supply_p99_in_celsius=weighted_percentile_in_celsius(
                values_in_celsius=self.supply_temperatures_in_celsius,
                weights_in_kg_per_second=self.supply_mass_flows_in_kg_per_second,
                quantile=self.P99_QUANTILE,
            ),
            delivered_heat_in_kwh=self.delivered_heat_in_watt_steps * conversion_in_kilowatt_hour_per_watt_step,
            space_heating_compressor_electricity_in_kwh=space_heating_compressor_electricity_in_kwh,
            compressor_electricity_in_kwh=compressor_electricity_in_kwh,
            space_heating_electricity_in_kwh=space_heating_compressor_electricity_in_kwh
            + space_heating_heating_rod_electricity_in_kwh,
            total_heat_pump_electricity_in_kwh=self.total_heat_pump_power_in_watt_steps
            * conversion_in_kilowatt_hour_per_watt_step,
            hours_below_20_degrees_celsius=self.hours_below_20_degrees_celsius,
            forced_steps=self.forced_steps,
            largest_pass_count=self.largest_pass_count,
        )


def share_in_percent(numerator_in_kwh: float, denominator_in_kwh: float) -> float:
    """Return one energy as a percentage of another, or zero where the denominator carries no energy."""
    return 100.0 * numerator_in_kwh / denominator_in_kwh if denominator_in_kwh > 0.0 else 0.0


class CaseBMeasurement:
    """Build and stream one measurement of case B or the floor-heated twin."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    TWIN: ClassVar[str] = "household_heatpump_building_sizer"
    CASE_B_BUILDING_CODE: ClassVar[str] = "DE.N.SFH.02.Gen.ReEx.001.001"
    #: The emitter design point of case B: the retrofit keeps the old radiators at 70/55 °C.
    CASE_B_EMITTER_DESIGN_SUPPLY_CLASS: ClassVar[DesignSupplyClass] = DesignSupplyClass.CONVENTIONAL
    DOCUMENT_NAMES: ClassVar[Dict[MeasurementCase, str]] = {
        MeasurementCase.CASE_B: "case_b_heat_pump_on_70_55_radiators",
        MeasurementCase.CASE_B_AUTO_EMITTERS: "case_b_heat_pump_on_radiators_sized_for_it",
    }
    HEAT_PUMP_NAME: ClassVar[str] = "MoreAdvancedHeatPumpHPLib"
    DISTRIBUTION_NAME: ClassVar[str] = "HeatDistributionSystem"
    BUILDING_NAME: ClassVar[str] = "Building"
    WINDOWS: ClassVar[Dict[MeasurementWindow, Tuple[str, str]]] = {
        MeasurementWindow.JANUARY_WEEK: ("2021-01-01T00:00:00", "2021-01-08T00:00:00"),
        MeasurementWindow.YEAR: ("2021-01-01T00:00:00", "2022-01-01T00:00:00"),
    }
    TARGET_STRATEGIES: ClassVar[Dict[TargetRule, SpaceHeatingChargeTargetStrategy]] = {
        TargetRule.END_HALF_OFFSET: SpaceHeatingEndTarget.at_half_offset_in_celsius,
        TargetRule.END_AT_SUPPLY: MeasuredChargeTargetStrategies.end_at_supply_in_celsius,
        TargetRule.MIDPOINT: MeasuredChargeTargetStrategies.midpoint_of_step_in_celsius,
    }

    @classmethod
    def energy_system_document(cls, case: MeasurementCase) -> dict:
        """Return the recorded twin as a document, with case B's building and radiators where asked for.

        Both case B variants get the unrenovated TABULA row and radiators; ``CASE_B`` also pins the radiators to the
        70/55 °C design point, ``CASE_B_AUTO_EMITTERS`` leaves it to sizing. The floor twin stays as recorded, apart
        from the predefined occupancy every case uses.
        """
        source = cls.ROOT / "energy_systems" / f"{cls.TWIN}.energy_system.yaml"
        text = source.read_text(encoding="utf-8").replace(
            LpgDataAcquisitionMode.USE_LOCAL_LPG.name, LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE.name
        )
        document = cast(dict, yaml.safe_load(text))
        if case in cls.DOCUMENT_NAMES:
            document["components"]["Building"].setdefault("config", {})["building_code"] = cls.CASE_B_BUILDING_CODE
            controller_config = document["components"]["HeatDistributionController"].setdefault("config", {})
            controller_config["heating_system"] = HeatDistributionSystemType.RADIATOR.name
            if case == MeasurementCase.CASE_B:
                controller_config["emitter_design_supply_class"] = cls.CASE_B_EMITTER_DESIGN_SUPPLY_CLASS.name
            document["name"] = cls.DOCUMENT_NAMES[case]
        return document

    @classmethod
    def select_target_rule(cls, rule: TargetRule) -> None:
        """Choose one charge-target law on the controller class before any component is built."""
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TARGET_TEMPERATURE_STRATEGY = cls.TARGET_STRATEGIES[rule]

    @classmethod
    def write_files(cls, measurement: Measurement, work: Path) -> Tuple[Path, Path, Path]:
        """Write the energy system and simulation parameters of one run under ``work``."""
        work.mkdir(parents=True, exist_ok=True)
        energy_system = work / "case.energy_system.yaml"
        parameters_path = work / "run.simulation.yaml"
        results = work / "results"
        start, end = cls.WINDOWS[measurement.window]
        energy_system.write_text(
            yaml.safe_dump(cls.energy_system_document(measurement.case), sort_keys=False), encoding="utf-8"
        )
        parameters_path.write_text(
            yaml.safe_dump(
                {
                    "start_date": start,
                    "end_date": end,
                    "seconds_per_timestep": measurement.seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 1,
                    "post_processing_options": [],
                    "result_directory": str(results),
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        return energy_system, parameters_path, results

    @staticmethod
    def output_index(outputs: Sequence[ComponentOutput], *, component_name: str, field_name: str) -> int:
        """Return the global index of the one output named by ``component_name`` and ``field_name``."""
        matches = [
            output.global_index
            for output in outputs
            if output.component_name == component_name and output.field_name == field_name
        ]
        if len(matches) != 1:
            raise ValueError(f"Expected one output {component_name} - {field_name}, found {len(matches)}.")
        return matches[0]

    @classmethod
    def metric_channels(cls, outputs: Sequence[ComponentOutput]) -> MetricChannels:
        """Return the indexes of every output the measurement reads, found through the components' field constants."""
        return MetricChannels(
            heating_rod_electrical_power_in_watt_index=cls.output_index(
                outputs, component_name=cls.HEAT_PUMP_NAME, field_name=MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod
            ),
            heat_pump_on_off_state_index=cls.output_index(
                outputs, component_name=cls.HEAT_PUMP_NAME, field_name=MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState
            ),
            thermal_power_space_heating_in_watt_index=cls.output_index(
                outputs, component_name=cls.HEAT_PUMP_NAME, field_name=MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH
            ),
            thermal_power_hot_water_in_watt_index=cls.output_index(
                outputs, component_name=cls.HEAT_PUMP_NAME, field_name=MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW
            ),
            compressor_space_heating_electrical_power_in_watt_index=cls.output_index(
                outputs, component_name=cls.HEAT_PUMP_NAME, field_name=MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH
            ),
            compressor_hot_water_electrical_power_in_watt_index=cls.output_index(
                outputs, component_name=cls.HEAT_PUMP_NAME, field_name=MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW
            ),
            total_heat_pump_electrical_power_in_watt_index=cls.output_index(
                outputs, component_name=cls.HEAT_PUMP_NAME, field_name=MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal
            ),
            heat_delivered_in_watt_index=cls.output_index(
                outputs, component_name=cls.DISTRIBUTION_NAME, field_name=HeatDistribution.HeatDeliveredInWatt
            ),
            supply_temperature_in_celsius_index=cls.output_index(
                outputs, component_name=cls.DISTRIBUTION_NAME, field_name=HeatDistribution.WaterTemperatureInlet
            ),
            distribution_mass_flow_in_kg_per_second_index=cls.output_index(
                outputs, component_name=cls.DISTRIBUTION_NAME, field_name=HeatDistribution.WaterMassFlowHDS
            ),
            indoor_air_temperature_in_celsius_index=cls.output_index(
                outputs, component_name=cls.BUILDING_NAME, field_name=Building.TemperatureIndoorAir
            ),
        )

    @classmethod
    def run(cls, measurement: Measurement, work: Path) -> MeasurementResult:
        """Run one measurement in its own calculation and return its streamed figures.

        The measurement's charge-target law is selected on the controller class for the run and the shipped law is
        put back afterwards, also when the run raises, so later runs in the same process start from the shipped law.
        """
        cls.select_target_rule(measurement.target_rule)
        try:
            energy_system, parameters_path, results = cls.write_files(measurement, work)
            with CalculationScope.open(label=measurement.label, run_directory=str(results)):
                parameters = SimulationParametersReader.read(parameters_path)
                parameters.result_directory = str(results)
                simulator: Simulator = build_energy_system(
                    energy_system, parameters, simulation_parameters_path=parameters_path, assembly_resolver=None
                ).simulator
                simulator.prepare_simulation_directory()
                log.logger.setup(str(results))
                simulator.prepare_calculation()
                simulator.connect_all_components()
                channels = cls.metric_channels(simulator.all_outputs)
                accumulator = RunAccumulator(seconds_per_timestep=parameters.seconds_per_timestep)
                step_values = SingleTimeStepValues(len(simulator.all_outputs))
                for timestep in range(parameters.timesteps):
                    next_values, passes, forced = simulator.process_one_timestep(timestep, step_values)
                    accumulator.add_step(next_values.values, channels, passes=passes, forced=forced)
                    step_values = next_values
        finally:
            cls.select_target_rule(TargetRule.END_HALF_OFFSET)
        return accumulator.result(measurement)
