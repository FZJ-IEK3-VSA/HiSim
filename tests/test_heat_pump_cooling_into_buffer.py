"""A heat pump cooling through its buffer is bounded and its cooling reaches the electricity meter.

The space-heating controller's control mode 2 (heating, cooling, off) cools the space-heating buffer; the heat
distribution system cools the building when ``cooling_enabled`` is on. The controller commands the share of a coarse
step that ends the buffer at its cooling target, ``max(set - lower offset, 19 °C)``, or a little above it while the
house needs much cooling, through the lowering rule of :class:`hisim.part_load.StartOfStepPartLoadRule`, the same line
the heating charge's raising rule uses. It never starts
or continues cooling a buffer at or below the condensation floor, which it reads from the heating curve's output and
forwards to the heat pump as an L1 signal. The machine's cooling outlet, active and passive, is guarded by it, and the
cooling's electricity follows the heat its flow draws. A cooling step at ratio 0 is idle, as a heating step at ratio 0
is.

The unit tests step one controller or one heat pump on hand numbers. The week tests run the recorded heat-pump sizer
twin with mode 2 and cooling enabled over 1-8 July 2021 at 60, 900 and 3600 s, and read the balance report and the
exported columns: the cooling drawn from the buffer, its metered electricity, the building's cooling, the buffer's end
temperature and both supplies. No shipped setup uses mode 2, so no golden reference moves.
"""

import json
import math
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Tuple

import numpy as np
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.component_system import BuiltSystem
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpOperation, OperatingTrack
from hisim.config import ComponentID, SizingContext
from hisim.contracts.compressor_running_time import HeatPumpMode
from hisim.loadtypes import HeatDistributionSystemType
from hisim.part_load import PartLoadRule
from hisim.setup_rules.components import MandatoryInputConnected
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_energy_balance_building import result_column
from tests.test_energy_balance_generators import run_household
from tests.test_heat_pump_flow_booking import SingleStep
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE, RELAXED_TOLERANCES


class Expected:
    """The configuration of the July week, the floor and the bounds the run must hold."""

    #: The heat-pump sizer twin, with cooling in its space-heating controller's mode 2 and in the distribution valve. Its
    #: occupants keep the windows shut in this week, since the building knows that its heating device cools too.
    SETUP: ClassVar[str] = "household_heatpump_building_sizer"
    OVERRIDES: ClassVar[Mapping[str, Mapping[str, Any]]] = {
        "heating-ControllerSH": {"mode": 2},
        "HeatDistributionController": {"cooling_enabled": True},
        "Building": {"heating_device_also_cools": True},
    }
    WEEK: ClassVar[Tuple[str, str]] = ("2021-07-01", "2021-07-08")
    STEP_LENGTHS_IN_SECONDS: ClassVar[Tuple[int, ...]] = (60, 900, 3600)

    #: The condensation floor of the heating curve, in °C: the lowest water a floor-cooling circuit may carry.
    FLOOR_IN_CELSIUS: ClassVar[float] = HeatingCurveController.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS
    #: The lower offset of the controller's preset, in K: the cooling switch-off point is the set temperature less it.
    LOWER_OFFSET_IN_KELVIN: ClassVar[float] = 0.0
    #: How far a cooling step may end below its target, in K: the band the part-load rule itself accepts at coarse steps.
    TARGET_TOLERANCE_IN_KELVIN: ClassVar[float] = PartLoadRule.TARGET_BAND_IN_KELVIN
    #: Bound for a single whole-step 60 s cooling overshoot from just above target (measured 0.052 K, about 0.06 K/min).
    WHOLE_STEP_COOLING_OVERSHOOT_IN_KELVIN: ClassVar[float] = 0.07
    #: How far the cooling delivered to the building, drawn from the buffer, and its compressor electricity may lie from
    #: the 60 s reference, by step length in s: the 1 % baseline at 900 s, the registered exception at 3600 s.
    STEP_LENGTH_TOLERANCE: ClassVar[Dict[int, float]] = {
        900: COARSE_STEP_ENERGY_RELATIVE_TOLERANCE,
        3600: RELAXED_TOLERANCES["heat_pump_cooling_3600s"].tolerance,
    }


class CoolingControllerStep:
    """One pass of a floor-heated house's mode-2 space-heating controller, its inputs fake outputs."""

    #: A hot buffer in the cooling season: a whole cooling step ends it at 15 °C, without it at 25 °C.
    VALUES: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureInput: 25.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.SpaceHeatingSupplyTemperatureSetInCelsius: 20.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.HeatingSeason: 0.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.DailyAverageOutsideTemperature: 25.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: 15.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: (
            25.0
        ),
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.ActualPartLoadRatioSh: 1.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.CondensationFloorTemperatureInCelsius: Expected.FLOOR_IN_CELSIUS,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.MaximalSpaceHeatingSupplyTemperatureInCelsius: 60.0,
    }

    @staticmethod
    def outputs(
        *,
        state: HeatPumpSpaceHeatingMode = HeatPumpSpaceHeatingMode.COOLING,
        seconds_per_timestep: int = 900,
        lower_offset_in_kelvin: float = 0.0,
        upper_offset_in_kelvin: float = 5.0,
        buffer_start_in_celsius: float = 25.0,
        supply_set_in_celsius: float = 20.0,
        floor_in_celsius: float = Expected.FLOOR_IN_CELSIUS,
        buffer_end_in_celsius: float = 15.0,
        buffer_end_without_hp_in_celsius: float = 25.0,
        actual_ratio: float = 1.0,
    ) -> Dict[str, float]:
        """Return every output of one unforced pass, the controller starting in ``state``.

        Args:
            state: The mode at the start of the step.
            seconds_per_timestep: The step length, in s; part load acts above 600 s.
            lower_offset_in_kelvin: The band's lower offset, in K.
            upper_offset_in_kelvin: The band's upper offset, in K.
            buffer_start_in_celsius: The buffer's start-of-step temperature, in °C.
            supply_set_in_celsius: The heating curve's supply temperature, in °C.
            floor_in_celsius: The heating curve's condensation floor, in °C.
            buffer_end_in_celsius: The buffer's temperature at the end of the step, in °C.
            buffer_end_without_hp_in_celsius: The same if the heat pump had stood still, in °C.
            actual_ratio: The fraction of the step the heat pump reports it cooled.

        Returns:
            Every output of the controller by field name.
        """
        config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH")
        config.mode = 2
        config.lower_temperature_offset_for_state_conditions_in_celsius = lower_offset_in_kelvin
        config.upper_temperature_offset_for_state_conditions_in_celsius = upper_offset_in_kelvin
        controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            config=config.resolve(
                SizingContext(
                    set_heating_temperature_in_celsius=20.0,
                    heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
                )
            ),
            my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep),
        )
        controller.state_at_step_start = controller.state_at_step_start._replace(mode=state, mode_without_raise=state)
        fakes: List[cp.ComponentOutput] = []
        for component_input in controller.inputs:
            fake = cp.ComponentOutput(
                "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
            )
            component_input.source_output = fake
            fakes.append(fake)
        fft.add_global_index_of_components([*fakes, controller])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, controller]))
        inputs = {
            **CoolingControllerStep.VALUES,
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureInput: buffer_start_in_celsius,
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.SpaceHeatingSupplyTemperatureSetInCelsius: supply_set_in_celsius,
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.CondensationFloorTemperatureInCelsius: floor_in_celsius,
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: (
                buffer_end_in_celsius
            ),
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: (
                buffer_end_without_hp_in_celsius
            ),
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.ActualPartLoadRatioSh: actual_ratio,
        }
        for fake in fakes:
            stsv.values[fake.global_index] = inputs.get(fake.field_name, 0.0)
        controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
        return {output.field_name: stsv.values[output.global_index] for output in controller.outputs}


def passive_cooling_heat_pump(
    *, seconds_per_timestep: int = 60, with_domestic_hot_water_preparation: bool = False
) -> MoreAdvancedHeatPumpHPLib:
    """Return a 10 kW brine/water heat pump that cools passively through the brine, with a 100 W brine pump."""
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.set_thermal_output_power_in_watt = 10000.0
    config.heating_rod_rated_electrical_power_in_watt = 9000.0
    config.compressor_control = CompressorControl.INVERTER
    config.heating_reference_temperature_in_celsius = -7.0
    config.maximal_space_heating_supply_temperature_in_celsius = 75.0
    config.flow_temperature_in_celsius = 35.0
    config.cycling_mode = False
    config.minimum_thermal_output_power_in_watt = 1500.0
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.group_id = 2
    config.fluid_primary_side = "brine"
    config.specific_heat_capacity_of_primary_fluid = 3800.0
    config.electrical_input_power_brine_pump_in_watt = 100.0
    config.passive_cooling_with_brine = True
    config.with_domestic_hot_water_preparation = with_domestic_hot_water_preparation
    return MoreAdvancedHeatPumpHPLib(
        config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep)
    )


def cooling_step(
    heat_pump: MoreAdvancedHeatPumpHPLib,
    *,
    return_in_celsius: float,
    floor_in_celsius: float,
    set_temperature_in_celsius: float = 20.0,
    part_load_ratio: float = 1.0,
) -> Dict[str, float]:
    """Return every output of one active or passive cooling step of ``heat_pump``, which has cooled for a day; the floor is always sent."""
    return SingleStep.step(
        SingleStep.after_running(heat_pump, -1),
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 28.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 28.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_in_celsius,
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: set_temperature_in_celsius,
            MoreAdvancedHeatPumpHPLib.CoolingSupplyTemperatureFloorInCelsius: floor_in_celsius,
            MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: part_load_ratio,
        },
    )


def report_of(results: Path) -> Dict[str, Any]:
    """Return the run's balance report."""
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    return report


def cooling_link(report: Dict[str, Any], *, sender: str, receiver: str) -> Dict[str, Any]:
    """Return the balance report's cooling link from ``sender`` to ``receiver``."""
    links: List[Dict[str, Any]] = [
        link
        for link in report["links"]
        if (link["sender"], link["receiver"], link["carrier"]) == (sender, receiver, "cooling")
    ]
    assert len(links) == 1, report["links"]
    return links[0]


def electricity_read_by_the_meter(report: Dict[str, Any], *, output: str) -> float:
    """Return the cooling electricity the electricity meter reads from ``output``, in kWh."""
    reads = [
        read["total_kwh"]
        for meter in report["meters"]
        for read in meter["reads"]
        if read["component"] == "heating-HeatPump" and read["output"] == output
    ]
    assert len(reads) == 1, report["meters"]
    return float(reads[0])


def energy_in_kilowatt_hour(results: Path, component: str, output: str, seconds_per_timestep: int) -> float:
    """Return one power column's sum over the week, in kWh."""
    return float(result_column(results, component, output).sum() * seconds_per_timestep / 3600.0 / 1000.0)


def report_port_total(report: Dict[str, Any], component: str, output: str) -> float:
    """Return one component port's total over the run from the balance report, in kWh."""
    entries = [entry for entry in report["components"] if entry["component"] == component]
    assert len(entries) == 1, report["components"]
    ports = {port["output"]: port["total_kwh"] for port in entries[0]["ports"]}
    return float(ports[output])


@pytest.mark.base
def test_the_cooling_target_is_the_switch_off_temperature_raised_to_the_condensation_floor() -> None:
    """A 20 °C set with a 5 K lower offset would end cooling at 15 °C; the floor raises that target to 19 °C."""
    target = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.cooling_target_temperature_in_celsius
    floor = Expected.FLOOR_IN_CELSIUS
    assert target(cooling_set_temperature_in_celsius=20.0, lower_temperature_offset_in_kelvin=5.0, condensation_floor_in_celsius=floor) == floor
    assert target(cooling_set_temperature_in_celsius=20.0, lower_temperature_offset_in_kelvin=0.0, condensation_floor_in_celsius=floor) == 20.0
    assert target(cooling_set_temperature_in_celsius=18.0, lower_temperature_offset_in_kelvin=0.0, condensation_floor_in_celsius=floor) == floor


@pytest.mark.base
@pytest.mark.parametrize("state", [HeatPumpSpaceHeatingMode.OFF, HeatPumpSpaceHeatingMode.COOLING])
def test_the_controller_never_starts_or_continues_cooling_a_buffer_at_or_below_the_floor(
    state: HeatPumpSpaceHeatingMode,
) -> None:
    """Catches cooling that starts or continues below 19 °C: a 16 °C set and a 2 K band would start at 18.5 °C.

    A 5 K lower offset would let a running charge continue down to 11 °C; the raised target ends it at 19 °C.
    """
    controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
    at_the_floor = CoolingControllerStep.outputs(
        state=state,
        buffer_start_in_celsius=18.5,
        supply_set_in_celsius=16.0,
        lower_offset_in_kelvin=5.0,
        upper_offset_in_kelvin=2.0,
    )
    assert at_the_floor[controller.State_SH] == HeatPumpSpaceHeatingMode.OFF.value
    assert at_the_floor[controller.RequestedPartLoadRatioSh] == 0.0
    warm = CoolingControllerStep.outputs(
        state=HeatPumpSpaceHeatingMode.OFF,
        buffer_start_in_celsius=25.0,
        supply_set_in_celsius=16.0,
        upper_offset_in_kelvin=2.0,
    )
    assert warm[controller.State_SH] == HeatPumpSpaceHeatingMode.COOLING.value


@pytest.mark.base
def test_the_cooling_ratio_is_the_lowering_rule_at_a_coarse_step_and_whole_at_a_fine_step() -> None:
    """A band from 20 to 25 °C holds 20.75 °C under much load and drops to 20 °C under little; at 60 s steps stay whole."""
    controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
    pulldown = CoolingControllerStep.outputs(seconds_per_timestep=900)
    assert pulldown[controller.State_SH] == HeatPumpSpaceHeatingMode.COOLING.value
    assert pulldown[controller.RequestedPartLoadRatioSh] == pytest.approx((25.0 - 20.75) / 10.0)
    assert pulldown[controller.CoolingSupplyTemperatureFloorInCelsius] == Expected.FLOOR_IN_CELSIUS
    little_load = CoolingControllerStep.outputs(
        buffer_start_in_celsius=20.75, buffer_end_without_hp_in_celsius=20.75, buffer_end_in_celsius=15.75
    )
    assert little_load[controller.RequestedPartLoadRatioSh] == pytest.approx(0.75 / 5.0)
    much_load = CoolingControllerStep.outputs(
        seconds_per_timestep=3600, buffer_start_in_celsius=20.75, buffer_end_without_hp_in_celsius=25.25, buffer_end_in_celsius=20.0
    )
    assert much_load[controller.RequestedPartLoadRatioSh] == pytest.approx(4.5 / 5.25)
    assert CoolingControllerStep.outputs(seconds_per_timestep=60)[controller.RequestedPartLoadRatioSh] == 1.0


@pytest.mark.base
@pytest.mark.parametrize(
    ("start_in_celsius", "end_in_celsius", "end_without_heat_pump_in_celsius", "actual_ratio", "expected_in_celsius"),
    [
        (25.0, 15.0, 25.0, 1.0, 20.75),  # a warm buffer
        (20.75, 20.0, 25.25, 1.0, 20.75),  # 0.86 of the step holds it
        (20.75, 22.625, 25.25, 0.5, 20.75),  # the same step after half of it ran
        (20.75, 16.25, 21.5, 1.0, 20.0),  # 0.14 of the step holds it
        (20.75, 18.875, 21.5, 0.5, 20.0),  # the same step after half of it ran
        (20.75, 21.5, 21.5, 0.0, 20.75),  # the heat pump stood still, so its share is unknown
        (20.5, 20.5, 20.6, 1.0, 20.0),  # it stays below 20.75 °C by itself
    ],
)
def test_a_coarse_charge_holds_the_buffer_only_while_the_house_needs_much_cooling(
    start_in_celsius: float, end_in_celsius: float, end_without_heat_pump_in_celsius: float, actual_ratio: float, expected_in_celsius: float
) -> None:
    """The aim depends on the share of the step that would hold the buffer, whatever share the last pass ran."""
    assert MoreAdvancedHeatPumpHPLibControllerSpaceHeating.coarse_step_cooling_floor_in_celsius(
        cooling_target_in_celsius=20.0,
        cooling_switch_on_in_celsius=25.0,
        buffer_start_in_celsius=start_in_celsius,
        buffer_end_in_celsius=end_in_celsius,
        buffer_end_without_heat_pump_in_celsius=end_without_heat_pump_in_celsius,
        actual_part_load_ratio=actual_ratio,
    ) == pytest.approx(expected_in_celsius)


@pytest.mark.base
@pytest.mark.parametrize(
    ("start_in_celsius", "end_without_heat_pump_in_celsius", "fall_of_a_whole_step_in_kelvin", "expected_ratio"),
    [
        (20.524, 20.600, 0.104, 1.0),  # a large buffer with a weak pump, just below 20.75 °C
        (21.498, 21.609, 0.085, 1.0),  # the same above it: the house warms it faster than the heat pump cools
        (20.75, 21.50, 5.25, 1.50 / 5.25),
        (20.75, 25.25, 5.25, 4.50 / 5.25),
        (25.50, 26.50, 17.0, 5.75 / 17.0),
    ],
)
@pytest.mark.parametrize("first_ratio", [0.0, 0.3, 1.0])
def test_the_cooling_request_settles_when_the_buffer_answers_it(
    start_in_celsius: float, end_without_heat_pump_in_celsius: float, fall_of_a_whole_step_in_kelvin: float, expected_ratio: float, first_ratio: float
) -> None:
    """Fed back through a buffer that falls in proportion to the ratio, the request stands still from the second pass on.

    Catches an aim above the temperature the buffer reaches without the heat pump: it asks for 0, a heat pump at rest
    then asks for 1, and the step alternates until the simulator forces it.
    """
    ratio = first_ratio
    requests = []
    for _ in range(5):
        outputs = CoolingControllerStep.outputs(
            buffer_start_in_celsius=start_in_celsius,
            buffer_end_without_hp_in_celsius=end_without_heat_pump_in_celsius,
            buffer_end_in_celsius=end_without_heat_pump_in_celsius - ratio * fall_of_a_whole_step_in_kelvin,
            actual_ratio=ratio,
        )
        ratio = outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh]
        requests.append(ratio)
    assert requests[1:] == pytest.approx([expected_ratio] * 4)


@pytest.mark.base
def test_a_wide_hysteresis_band_cools_only_to_the_floor_and_not_below_it() -> None:
    """With a 5 K lower offset the switch-off point is 15 °C, but the charge aims at 19.9 °C first and at the 19 °C floor last."""
    controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
    pulldown = CoolingControllerStep.outputs(lower_offset_in_kelvin=5.0)
    assert pulldown[controller.RequestedPartLoadRatioSh] == pytest.approx((25.0 - 19.9) / 10.0)
    finish = CoolingControllerStep.outputs(
        lower_offset_in_kelvin=5.0, buffer_start_in_celsius=19.9, buffer_end_without_hp_in_celsius=19.9, buffer_end_in_celsius=14.9
    )
    assert finish[controller.RequestedPartLoadRatioSh] == pytest.approx(0.9 / 5.0)


@pytest.mark.base
def test_the_heat_pump_reads_the_floor_from_its_space_heating_controller_by_default() -> None:
    """Catches a floor that reaches physics as an import of the heating curve instead of an L1 signal."""
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    connections = heat_pump.get_default_connections_from_heat_pump_controller_space_heating()
    assert (
        MoreAdvancedHeatPumpHPLib.CoolingSupplyTemperatureFloorInCelsius,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname(),
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.CoolingSupplyTemperatureFloorInCelsius,
    ) in [(c.target_input_name, c.source_class_name, c.source_output_name) for c in connections]


@pytest.mark.base
@pytest.mark.parametrize(
    ("return_in_celsius", "unguarded_outlet_in_celsius", "floor_in_celsius", "expected_in_celsius"),
    [
        (25.0, 20.0, 19.0, 20.0),  # above the floor: the machine's own answer stands
        (25.0, 10.0, 19.0, 19.0),  # below it: less cooling at the floor
        (18.0, 13.0, 19.0, 18.0),  # a return below the floor: no lift, and no heating
    ],
)
def test_the_cooling_outlet_is_guarded_by_the_floor_and_never_warmer_than_the_return(
    return_in_celsius: float, unguarded_outlet_in_celsius: float, floor_in_celsius: float, expected_in_celsius: float
) -> None:
    """Catches a clamp that heats a cold circuit, or an outlet the dew-point floor cannot hold."""
    assert MoreAdvancedHeatPumpHPLib.cooling_outlet_temperature_in_celsius(
        return_temperature_in_celsius=return_in_celsius,
        unguarded_outlet_temperature_in_celsius=unguarded_outlet_in_celsius,
        minimal_cooling_supply_temperature_in_celsius=floor_in_celsius,
    ) == expected_in_celsius


@pytest.mark.base
def test_active_cooling_at_the_floor_books_the_heat_its_flow_draws_and_its_electricity_at_the_eer() -> None:
    """A 21 °C return with a 19 °C floor is supplied at 19 °C, not hplib's 16 °C, and books less electricity."""
    hp = MoreAdvancedHeatPumpHPLib
    guarded = cooling_step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        return_in_celsius=21.0,
        floor_in_celsius=Expected.FLOOR_IN_CELSIUS,
    )
    unguarded = cooling_step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        return_in_celsius=21.0,
        floor_in_celsius=0.0,  # a floor below every water temperature: hplib's own outlet
    )
    assert guarded[hp.TemperatureOutputSH] == Expected.FLOOR_IN_CELSIUS
    assert unguarded[hp.TemperatureOutputSH] == pytest.approx(16.0)
    heat_from_flow_in_watt = guarded[hp.MassFlowOutputSH] * 4180.0 * (guarded[hp.TemperatureOutputSH] - 21.0)
    assert guarded[hp.ThermalOutputPowerSH] == pytest.approx(heat_from_flow_in_watt)
    assert guarded[hp.ElectricalInputPowerForCooling] == pytest.approx(
        -heat_from_flow_in_watt / guarded[hp.EER]
    )
    assert guarded[hp.ElectricalInputPowerForCooling] < unguarded[hp.ElectricalInputPowerForCooling]
    assert guarded[hp.ThermalPowerDrawnForCooling] == pytest.approx(-guarded[hp.ThermalOutputPowerSH])


@pytest.mark.base
def test_a_cooling_step_runs_the_requested_ratio_of_its_flow_heat_and_electricity() -> None:
    """Catches a cooling charge that keeps running whole steps against its controller's lowering ratio."""
    hp = MoreAdvancedHeatPumpHPLib
    whole = cooling_step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        return_in_celsius=21.0,
        floor_in_celsius=Expected.FLOOR_IN_CELSIUS,
    )
    part = cooling_step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        return_in_celsius=21.0,
        floor_in_celsius=Expected.FLOOR_IN_CELSIUS,
        part_load_ratio=0.4,
    )
    assert part[hp.ActualPartLoadRatioSh] == 0.4
    assert part[hp.MassFlowOutputSH] == pytest.approx(0.4 * whole[hp.MassFlowOutputSH])
    assert part[hp.ThermalOutputPowerSH] == pytest.approx(0.4 * whole[hp.ThermalOutputPowerSH])
    assert part[hp.ElectricalInputPowerForCooling] == pytest.approx(0.4 * whole[hp.ElectricalInputPowerForCooling])
    assert part[hp.TemperatureOutputSH] == whole[hp.TemperatureOutputSH]


@pytest.mark.base
def test_the_passive_branch_cannot_heat_a_return_below_the_floor() -> None:
    """A 18 °C return against a 19 °C floor gets no lift instead of the negative lift that would heat it."""
    hp = MoreAdvancedHeatPumpHPLib
    outputs = cooling_step(passive_cooling_heat_pump(), return_in_celsius=18.0, floor_in_celsius=Expected.FLOOR_IN_CELSIUS)
    assert outputs[hp.TemperatureOutputSH] == 18.0
    assert outputs[hp.ThermalOutputPowerSH] == 0.0
    assert outputs[hp.ElectricalInputPowerForCooling] == 0.0


@pytest.mark.base
def test_the_passive_branch_cools_by_5_kelvin_whatever_the_set_temperature() -> None:
    """A 25 °C return is supplied at 20 °C, also when the space-heating target lies above that."""
    hp = MoreAdvancedHeatPumpHPLib
    for set_temperature_in_celsius in (20.0, 22.5, 30.0):
        outputs = cooling_step(
            passive_cooling_heat_pump(),
            return_in_celsius=25.0,
            set_temperature_in_celsius=set_temperature_in_celsius,
            floor_in_celsius=Expected.FLOOR_IN_CELSIUS,
        )
        assert outputs[hp.TemperatureOutputSH] == 20.0
        assert outputs[hp.ThermalOutputPowerSH] == pytest.approx(0.333 * 4180.0 * -5.0)


@pytest.mark.base
def test_the_passive_branch_holds_the_same_condensation_floor() -> None:
    """A 21.5 °C return that the brine would supply at 16.5 °C is supplied at 19 °C instead."""
    hp = MoreAdvancedHeatPumpHPLib
    outputs = cooling_step(
        passive_cooling_heat_pump(),
        return_in_celsius=21.5,
        set_temperature_in_celsius=15.0,
        floor_in_celsius=Expected.FLOOR_IN_CELSIUS,
    )
    assert outputs[hp.TemperatureOutputSH] == Expected.FLOOR_IN_CELSIUS
    assert outputs[hp.ThermalOutputPowerSH] == pytest.approx(0.333 * 4180.0 * (19.0 - 21.5))
    assert outputs[hp.MassFlowOutputSH] == pytest.approx(0.333)


@pytest.mark.base
def test_the_passive_branch_runs_the_requested_ratio_of_its_flow_heat_and_brine_pump() -> None:
    """A passive cooling charge at ratio 0.4 averages its flow, heat and brine pump electricity."""
    hp = MoreAdvancedHeatPumpHPLib
    floor = Expected.FLOOR_IN_CELSIUS
    whole = cooling_step(passive_cooling_heat_pump(), return_in_celsius=25.0, floor_in_celsius=floor)
    part = cooling_step(passive_cooling_heat_pump(), return_in_celsius=25.0, floor_in_celsius=floor, part_load_ratio=0.4)
    assert part[hp.ActualPartLoadRatioSh] == 0.4
    assert part[hp.MassFlowOutputSH] == pytest.approx(0.4 * whole[hp.MassFlowOutputSH])
    assert part[hp.ThermalOutputPowerSH] == pytest.approx(0.4 * whole[hp.ThermalOutputPowerSH])
    assert part[hp.ElectricalInputPowerBrinePump] == pytest.approx(0.4 * whole[hp.ElectricalInputPowerBrinePump])
    assert part[hp.ElectricalPowerBrinePumpForCoolingInWatt] == pytest.approx(
        part[hp.ElectricalInputPowerBrinePump]
    )
    assert whole[hp.StartUpLossPowerForCoolingInWatt] == 0.0


@pytest.mark.base
def test_the_controller_reads_the_floor_from_the_heating_curve_by_default() -> None:
    """Catches a controller that takes the floor from the heating curve's constant instead of its published output."""
    connections = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_default_connections_from_heating_curve()
    assert (
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.CondensationFloorTemperatureInCelsius,
        HeatingCurveController.get_classname(),
        HeatingCurveController.CondensationFloorTemperatureInCelsius,
    ) in [(c.target_input_name, c.source_class_name, c.source_output_name) for c in connections]


@pytest.mark.base
def test_the_controller_cools_to_and_forwards_the_floor_it_reads() -> None:
    """A curve that publishes 21 °C raises the cooling target to 21 °C and the heat pump receives 21 °C."""
    controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
    outputs = CoolingControllerStep.outputs(floor_in_celsius=21.0)
    assert outputs[controller.State_SH] == HeatPumpSpaceHeatingMode.COOLING.value
    assert outputs[controller.RequestedPartLoadRatioSh] == pytest.approx((25.0 - 21.6) / 10.0)
    assert outputs[controller.CoolingSupplyTemperatureFloorInCelsius] == 21.0
    finish = CoolingControllerStep.outputs(
        floor_in_celsius=21.0, buffer_start_in_celsius=21.6, buffer_end_without_hp_in_celsius=21.6, buffer_end_in_celsius=17.6
    )
    assert finish[controller.RequestedPartLoadRatioSh] == pytest.approx(0.6 / 4.0)


@pytest.mark.base
def test_a_heat_pump_without_its_cooling_floor_wired_is_refused() -> None:
    """Catches a floor input that may stay open and read 0 °C, which would switch the dew-point guard off unseen."""
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    floor_input = next(
        component_input
        for component_input in heat_pump.inputs
        if component_input.field_name == MoreAdvancedHeatPumpHPLib.CoolingSupplyTemperatureFloorInCelsius
    )
    assert floor_input.is_mandatory and not floor_input.allow_unconnected_mandatory
    faults = MandatoryInputConnected().check(BuiltSystem(components=(heat_pump,), outputs=()))
    assert MoreAdvancedHeatPumpHPLib.CoolingSupplyTemperatureFloorInCelsius in [fault.port for fault in faults]


@pytest.mark.base
@pytest.mark.parametrize("passive", [False, True])
def test_a_cooling_step_at_ratio_0_is_published_idle(passive: bool) -> None:
    """Catches a cooling step that runs nothing but is booked as running: state -1, cooling time, a 19 °C outlet.

    A step at ratio 0 has no flow, so its outlet is its return, it publishes off and its cooling time does not grow,
    as a heating step at ratio 0 does.
    """
    hp = MoreAdvancedHeatPumpHPLib
    heat_pump = passive_cooling_heat_pump() if passive else SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    outputs = cooling_step(heat_pump, return_in_celsius=21.0, floor_in_celsius=Expected.FLOOR_IN_CELSIUS, part_load_ratio=0.0)
    assert outputs[hp.ActualPartLoadRatioSh] == 0.0
    assert outputs[hp.HeatPumpOnOffState] == 0
    assert outputs[hp.TimeOnCooling] == 0
    assert outputs[hp.TimeOff] == 60
    assert outputs[hp.MassFlowOutputSH] == 0.0
    assert outputs[hp.TemperatureOutputSH] == 21.0
    assert outputs[hp.ThermalOutputPowerSH] == 0.0
    assert outputs[hp.ElectricalInputPowerForCooling] == 0.0
    assert outputs[hp.ElectricalInputPowerBrinePump] == 0.0


@pytest.mark.base
def test_a_cooling_step_held_by_the_minimum_running_time_runs_the_whole_step() -> None:
    """A machine that cooled for 900 s of its 3600 s minimum running time keeps cooling the whole step when switched off.

    Its controller sends off and a ratio of 0; the machine runs ratio 1 at the floor. Catches a held step that books
    nothing while it publishes cooling.
    """
    hp = MoreAdvancedHeatPumpHPLib
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=900, cycling_mode=True)
    cooling_track = OperatingTrack(HeatPumpMode.COOLING, 900)
    heat_pump.state.control = cooling_track
    heat_pump.state.published = cooling_track
    outputs = SingleStep.step(
        heat_pump,
        {
            hp.OnOffSwitchSH: 0,
            hp.TemperatureInputPrimary: 28.0,
            hp.TemperatureAmbient: 28.0,
            hp.TemperatureInputSecondarySH: 21.0,
            hp.SetHeatingTemperatureSH: 20.0,
            hp.CoolingSupplyTemperatureFloorInCelsius: Expected.FLOOR_IN_CELSIUS,
            hp.RequestedPartLoadRatioSh: 0.0,
        },
    )
    assert outputs[hp.ActualPartLoadRatioSh] == 1.0
    assert outputs[hp.HeatPumpOnOffState] == -1
    assert outputs[hp.TimeOnCooling] == 1800
    assert outputs[hp.ThermalPowerDrawnForCooling] > 0.0
    assert outputs[hp.ElectricalInputPowerForCooling] > 0.0
    started_up_share = 1.0 - math.exp(-7.5) * (1.0 - math.exp(-7.5)) / 7.5  # 99.99 % in the second 900 s of a run
    assert outputs[hp.TemperatureOutputSH] == pytest.approx(21.0 - started_up_share * (21.0 - Expected.FLOOR_IN_CELSIUS), abs=1e-9)


@pytest.fixture(name="cooling_weeks", scope="module")
def fixture_cooling_weeks(tmp_path_factory: pytest.TempPathFactory) -> Dict[int, Path]:
    """Run the heat-pump sizer twin's first July week at 60, 900 and 3600 s once each, with cooling on.

    Returns:
        The result directory per step length, in s.
    """
    return {
        seconds_per_timestep: run_household(
            tmp_path_factory.mktemp(f"cooling_week_{seconds_per_timestep}"),
            Expected.SETUP,
            start=Expected.WEEK[0],
            end=Expected.WEEK[1],
            seconds_per_timestep=seconds_per_timestep,
            post_processing_options=("EXPORT_ENERGY_BALANCE", "EXPORT_TO_CSV"),
            config_overrides=Expected.OVERRIDES,
        )
        for seconds_per_timestep in Expected.STEP_LENGTHS_IN_SECONDS
    }


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", Expected.STEP_LENGTHS_IN_SECONDS)
def test_the_cooling_charge_is_booked_and_metered_and_every_balance_closes(
    seconds_per_timestep: int, cooling_weeks: Dict[int, Path]
) -> None:
    """Catches cooling that never reaches the buffer, its electricity meter or the balance at any step length."""
    results = cooling_weeks[seconds_per_timestep]
    report = report_of(results)
    assert report["verdict"] == "closes" and not report["loop_faults"]
    for entry in report["components"]:
        assert entry["verdict"] == "closes" and entry["failing_steps"] == 0 and entry["worst_step"] is None, entry
        assert abs(entry["residual_kwh"]) <= 1e-6 * max(1.0, entry["throughput_kwh"]), entry
    for meter in report["meters"]:
        assert meter["verdict"] == "agrees", meter

    drawn = cooling_link(report, sender="heating-Buffer", receiver="heating-HeatPump")
    assert drawn["sent_kwh"] > 0.0 and drawn["sent_kwh"] == drawn["received_kwh"]
    assert drawn["verdict"] == "closes"
    assert energy_in_kilowatt_hour(
        results, "heating-HeatPump", "ThermalPowerDrawnForCooling", seconds_per_timestep
    ) > 0.0
    cooling_electricity_in_kilowatt_hour = energy_in_kilowatt_hour(
        results, "heating-HeatPump", "ElectricalInputPowerForCooling", seconds_per_timestep
    )
    assert cooling_electricity_in_kilowatt_hour > 0.0
    assert electricity_read_by_the_meter(
        report, output=MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling
    ) == pytest.approx(cooling_electricity_in_kilowatt_hour, rel=1e-9)
    assert cooling_link(report, sender="Building", receiver="HeatDistributionSystem")["sent_kwh"] > 0.0


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", Expected.STEP_LENGTHS_IN_SECONDS)
def test_the_buffer_the_cooling_outlet_and_the_distribution_supply_hold_the_condensation_floor(
    seconds_per_timestep: int, cooling_weeks: Dict[int, Path]
) -> None:
    """Catches a cooling charge that overshoots its target or water colder than 19 °C at any step length.

    At 60 s the machine runs whole steps. One that begins just above the target may end below it by what the step cools the
    buffer, about 0.06 K, so there a step may also end lower than the tolerance if it began at or above its target.
    """
    results = cooling_weeks[seconds_per_timestep]
    floor_in_celsius = np.asarray(
        result_column(
            results,
            "heating-ControllerSH",
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.CoolingSupplyTemperatureFloorInCelsius,
        )
    )
    assert np.all(floor_in_celsius == Expected.FLOOR_IN_CELSIUS)
    set_temperature_in_celsius = result_column(
        results, "HeatingCurveController", HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius
    )
    target_in_celsius = np.maximum(
        set_temperature_in_celsius - Expected.LOWER_OFFSET_IN_KELVIN, Expected.FLOOR_IN_CELSIUS
    )
    buffer_end_in_celsius = result_column(
        results, "heating-Buffer", "WaterTemperatureAtEndOfStepInCelsius"
    )
    cooling = result_column(results, "heating-HeatPump", "ThermalPowerDrawnForCooling") > 0.0
    outlet_in_celsius = result_column(results, "heating-HeatPump", "TemperatureOutputSH")
    distribution_supply_in_celsius = result_column(results, "HeatDistributionSystem", "WaterTemperatureInlet")
    assert cooling.any()
    assert buffer_end_in_celsius.min() >= Expected.FLOOR_IN_CELSIUS
    holds_its_target = buffer_end_in_celsius >= target_in_celsius - Expected.TARGET_TOLERANCE_IN_KELVIN
    if seconds_per_timestep == Expected.STEP_LENGTHS_IN_SECONDS[0]:
        holds_its_target[1:] |= (buffer_end_in_celsius[:-1] >= target_in_celsius[1:]) & (
            buffer_end_in_celsius[1:] >= target_in_celsius[1:] - Expected.WHOLE_STEP_COOLING_OVERSHOOT_IN_KELVIN
        )
    assert np.all(holds_its_target[cooling])
    assert outlet_in_celsius.min() >= Expected.FLOOR_IN_CELSIUS
    assert distribution_supply_in_celsius.min() >= Expected.FLOOR_IN_CELSIUS


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", Expected.STEP_LENGTHS_IN_SECONDS)
def test_the_cooling_subsystem_view_closes_and_shows_the_cooling_electricity_and_eer(
    seconds_per_timestep: int, cooling_weeks: Dict[int, Path]
) -> None:
    """The cooling heat-pump fixture writes the cooling_subsystem view with its cooling electricity and EER.

    The view keeps the COOLING links from the building through the distribution system and buffer to the heat pump,
    the cooling electricity the meter feeds it (active cooling plus the brine pump's cooling share) and its ambient
    rejection and cooling start-up loss, so the heat-pump node closes within tolerance; the seasonal EER is the
    cooling width over that cooling electricity width. The pure ``cooling`` key stays the COOLING-carrier filter. Catches
    a view that repurposes ``cooling``, includes all the device's space-heating and hot-water electricity, or shows a
    wrong EER on the recorded fixture.
    """
    results = cooling_weeks[seconds_per_timestep]
    hp = MoreAdvancedHeatPumpHPLib
    report = report_of(results)
    diagrams = json.loads((results / "energy_sankeys" / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "cooling" in diagrams and "cooling_subsystem" in diagrams
    assert all(link["carrier"] == "cooling" for link in diagrams["cooling"]["links"])
    names = [node["name"] for node in diagrams["cooling_subsystem"]["nodes"]]
    links = [
        (names[link["source"]], names[link["target"]], link["carrier"], link["value_kwh"])
        for link in diagrams["cooling_subsystem"]["links"]
    ]
    component = "heating-HeatPump"
    inflow = sum(value for source, target, _, value in links if target == component)
    outflow = sum(value for source, _, _, value in links if source == component)
    throughput = inflow + outflow
    assert abs(inflow - outflow) <= max(1e-6, 1e-3 * throughput)
    cooling = sum(
        value
        for source, target, carrier, value in links
        if carrier == "cooling" and target == component and source == "heating-Buffer"
    )
    electricity = sum(
        value
        for source, target, carrier, value in links
        if carrier == "electricity" and target == component and source == "grid-ElectricityMeter"
    )
    rejected = sum(
        value
        for source, target, carrier, value in links
        if carrier == "ambient_heat" and source == component and target == "ambient heat sink"
    )
    expected_electricity = energy_in_kilowatt_hour(
        results, component, hp.ElectricalInputPowerForCooling, seconds_per_timestep
    ) + energy_in_kilowatt_hour(
        results, component, hp.ElectricalPowerBrinePumpForCoolingInWatt, seconds_per_timestep
    )
    assert cooling > 0.0
    assert rejected > cooling
    assert electricity > 0.0
    assert electricity == pytest.approx(expected_electricity, rel=1e-9)
    assert report_port_total(report, component, hp.ElectricalInputPowerDHW) > 0.0
    assert 1.0 < cooling / electricity < 15.0


class HotWaterAndCooling:
    """A 3600 s step that charges hot water for 0.4 of its length and cools for the 0.6 that remain of a request of 0.8."""

    #: The inputs of the step at 28 °C outdoor air: a 24 °C buffer, a 45 °C hot-water tank.
    INPUTS: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 28.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 28.0,
        MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius: 28.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 24.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 22.5,
        MoreAdvancedHeatPumpHPLib.CoolingSupplyTemperatureFloorInCelsius: Expected.FLOOR_IN_CELSIUS,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 0.4,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 0.8,
    }
    #: The outdoor air of a hot-water charge that defrosts: 2 °C and 84 % relative humidity.
    FROST: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius: 2.0,
        MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent: 84.0,
        MoreAdvancedHeatPumpHPLib.PressureOutsideInPascal: 101325.0,
    }
    BRINE: ClassVar[Dict[str, float]] = {MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 10.0}

    @staticmethod
    def outputs(
        *, passive: bool, inputs: Mapping[str, float], seconds_per_timestep: int = 3600, on_off_before: int = 2
    ) -> Dict[str, float]:
        """Return every output of one step of an air/water heat pump, or of a brine heat pump that cools passively.

        The machine has run for a day in the mode ``on_off_before``, 2 hot water or -1 cooling.
        """
        heat_pump = (
            passive_cooling_heat_pump(seconds_per_timestep=seconds_per_timestep, with_domestic_hot_water_preparation=True)
            if passive
            else SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=seconds_per_timestep)
        )
        return SingleStep.step(SingleStep.after_running(heat_pump, on_off_before), {**HotWaterAndCooling.INPUTS, **inputs})


@pytest.mark.base
@pytest.mark.parametrize(
    ("passive", "weather"),
    [(False, {}), (False, HotWaterAndCooling.FROST), (True, HotWaterAndCooling.BRINE)],
    ids=["air", "air-defrosting", "brine"],
)
def test_a_step_that_charges_hot_water_and_cools_is_the_sum_of_both_charges(passive: bool, weather: Mapping[str, float]) -> None:
    """A 3600 s step with 0.4 of hot water and 0.6 of cooling books what two steps with one charge each book, both past their start.

    The single cooling step comes after a day of cooling, because cooling beside a hot-water charge has no start-up of its own.

    Catches a cooling that a defrost of the hot-water charge derates, a defrost whose heat counts as cooling or whose
    electricity is missing in the balance, and a brine pump whose electricity lands on the wrong charge.
    """
    hp = MoreAdvancedHeatPumpHPLib
    both = HotWaterAndCooling.outputs(passive=passive, inputs=weather)
    hot_water = HotWaterAndCooling.outputs(passive=passive, inputs={**weather, hp.OnOffSwitchSH: 0})
    cooling = HotWaterAndCooling.outputs(passive=passive, inputs={**weather, hp.OnOffSwitchDHW: 0, hp.RequestedPartLoadRatioSh: 0.6}, on_off_before=-1)
    assert (both[hp.ActualPartLoadRatioDhw], both[hp.ActualPartLoadRatioSh]) == pytest.approx((0.4, 0.6))
    assert hot_water[hp.ThermalOutputPowerDHW] > 0.0 and cooling[hp.ThermalPowerDrawnForCooling] > 0.0
    assert (hot_water[hp.DefrostHeatFromCircuitInWatt] > 0.0) == (weather is HotWaterAndCooling.FROST)
    for output in (
        hp.ThermalOutputPowerSH, hp.ThermalOutputPowerDHW, hp.ThermalPowerDrawnForCooling, hp.MassFlowOutputSH, hp.MassFlowOutputDHW,
        hp.ElectricalInputPowerSH, hp.ElectricalInputPowerDHW, hp.ElectricalInputPowerForCooling, hp.ElectricalInputPowerBrinePump,
        hp.ElectricalPowerBrinePumpForCoolingInWatt, hp.ElectricalInputPowerHeatingRod, hp.ElectricalInputPowerTotal,
        hp.HeatFromAmbientInWatt, hp.HeatToAmbientInWatt, hp.ElectricityLostInWatt, hp.ThermalPowerFromEnvironment,
        hp.DefrostHeatToAmbientInWatt, hp.DefrostHeatFromCircuitInWatt, hp.DefrostTimeInSeconds,
    ):
        assert both[output] == pytest.approx(hot_water[output] + cooling[output], rel=1e-12, abs=1e-9), output
    assert both[hp.COP] == pytest.approx(hot_water[hp.COP])
    assert both[hp.EER] == pytest.approx(cooling[hp.EER])
    assert both[hp.HeatPumpOnOffState] == 2 and both[hp.TimeOnCooling] == 0
    heat_and_electricity_in_watt = (
        both[hp.ElectricalInputPowerTotal] + both[hp.HeatFromAmbientInWatt] + both[hp.ThermalPowerDrawnForCooling] + both[hp.DefrostHeatFromCircuitInWatt]
    )
    assert heat_and_electricity_in_watt == pytest.approx(
        both[hp.ThermalOutputPowerDHW] + both[hp.HeatToAmbientInWatt] + both[hp.DefrostHeatToAmbientInWatt]
        + both[hp.ElectricityLostInWatt] + both[hp.StartUpLossPowerInWatt],
        rel=1e-12,
    )


@pytest.mark.base
def test_the_running_totals_of_a_step_with_hot_water_and_cooling_add_the_size_of_both() -> None:
    """The step's own heat is the hot water less the cooling; its running total grows by both."""
    hp = MoreAdvancedHeatPumpHPLib
    outputs = HotWaterAndCooling.outputs(passive=False, inputs={})
    hot_water, cooling = outputs[hp.ThermalOutputPowerDHW], outputs[hp.ThermalPowerDrawnForCooling]
    assert outputs[hp.ThermalEnergyTotal] == pytest.approx(hot_water - cooling)
    assert outputs[hp.CumulativeThermalEnergyTotal] == pytest.approx(hot_water + cooling)
    assert outputs[hp.CumulativeThermalEnergySH] == pytest.approx(cooling)
    assert outputs[hp.CumulativeThermalEnergyDHW] == pytest.approx(hot_water)


@pytest.mark.base
def test_a_step_with_hot_water_and_cooling_keeps_the_running_share_of_the_hot_water() -> None:
    """The compressor's share of heating is the hot-water charge's, from which the defrost and the ice follow."""
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=3600)
    operations = []
    operation_in_mode = heat_pump.operation_in_mode

    def recorded(*args: Any, **kwargs: Any) -> HeatPumpOperation:
        operations.append(operation_in_mode(*args, **kwargs))
        return operations[-1]

    heat_pump.operation_in_mode = recorded  # type: ignore[method-assign]
    SingleStep.step(heat_pump, HotWaterAndCooling.INPUTS)
    SingleStep.step(heat_pump, {**HotWaterAndCooling.INPUTS, MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 0})
    assert len(operations) == 2
    both, hot_water = operations[0], operations[1]
    assert both.cools and not hot_water.cools
    assert both.compressor_running_share == pytest.approx(hot_water.compressor_running_share)
    assert both.compressor_running_share == pytest.approx(0.4)


@pytest.mark.base
def test_at_60_s_a_hot_water_step_never_cools() -> None:
    """A fine step keeps the whole step for the hot water although its charge asks for 0.4 of it."""
    hp = MoreAdvancedHeatPumpHPLib
    fine = HotWaterAndCooling.outputs(passive=False, inputs={}, seconds_per_timestep=60)
    assert fine[hp.ActualPartLoadRatioDhw] == pytest.approx(0.4)
    assert fine[hp.ActualPartLoadRatioSh] == 0.0
    assert fine[hp.ThermalPowerDrawnForCooling] == 0.0


@pytest.mark.base
@pytest.mark.parametrize("hot_water_signal", [0, 2])
def test_the_brine_flow_is_never_negative_and_leaves_warmer_while_the_step_rejects_heat(hot_water_signal: int) -> None:
    """The brine carries the net heat of the step: 5 K warmer at the outlet where the cooling rejects more than the hot water takes."""
    hp = MoreAdvancedHeatPumpHPLib
    outputs = HotWaterAndCooling.outputs(passive=True, inputs={**HotWaterAndCooling.BRINE, hp.OnOffSwitchDHW: hot_water_signal})
    assert outputs[hp.ThermalPowerFromEnvironment] < 0.0
    assert outputs[hp.MassflowPrimarySide] > 0.0
    assert outputs[hp.BrineTemperaturePrimaryOut] == 15.0
    assert outputs[hp.MassflowPrimarySide] * 3800.0 * (10.0 - 15.0) == pytest.approx(outputs[hp.ThermalPowerFromEnvironment])


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", (900, 3600))
def test_the_building_s_cooling_at_coarse_steps_is_within_tolerance_of_its_60_s_reference(
    seconds_per_timestep: int, cooling_weeks: Dict[int, Path]
) -> None:
    """Catches a coarse step (900 s or 3600 s) whose cooling or electricity diverges from 60 s beyond ``STEP_LENGTH_TOLERANCE``."""
    report_60 = report_of(cooling_weeks[60])
    report_coarse = report_of(cooling_weeks[seconds_per_timestep])
    delivered_60 = cooling_link(report_60, sender="Building", receiver="HeatDistributionSystem")["sent_kwh"]
    delivered_coarse = cooling_link(report_coarse, sender="Building", receiver="HeatDistributionSystem")["sent_kwh"]
    assert delivered_coarse == pytest.approx(delivered_60, rel=Expected.STEP_LENGTH_TOLERANCE[seconds_per_timestep])
    buffer_60 = cooling_link(report_60, sender="heating-Buffer", receiver="heating-HeatPump")["sent_kwh"]
    buffer_coarse = cooling_link(report_coarse, sender="heating-Buffer", receiver="heating-HeatPump")["sent_kwh"]
    assert buffer_coarse == pytest.approx(buffer_60, rel=Expected.STEP_LENGTH_TOLERANCE[seconds_per_timestep])
    el_60 = energy_in_kilowatt_hour(
        cooling_weeks[60], "heating-HeatPump", MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling, 60
    )
    el_coarse = energy_in_kilowatt_hour(
        cooling_weeks[seconds_per_timestep],
        "heating-HeatPump",
        MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling,
        seconds_per_timestep,
    )
    assert el_coarse == pytest.approx(el_60, rel=Expected.STEP_LENGTH_TOLERANCE[seconds_per_timestep])
