"""The case B measurement rig builds the right house and books a step's figures without a result frame.

These tests pin the two measurement-only charge-target laws, the two pure supply-temperature statistics, the energy
conversion and rod split of one streamed step, and the two overrides that turn the recorded floor-heated twin into case
B. A mistake in any of them would make the owner's measurement table compare a different house, a different occupancy,
a different target law, or energies at the wrong step length.
"""

from typing import TypedDict

import pytest

from hisim.components.heat_distribution_system import HeatDistributionSystemType
from hisim.components.loadprofilegenerator_utsp_connector import LpgDataAcquisitionMode
from hisim.loadtypes import DesignSupplyClass
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    SpaceHeatingEndTarget,
)
from tests.case_b_heat_pump import (
    CaseBMeasurement,
    MeasuredChargeTargetStrategies,
    Measurement,
    MeasurementCase,
    MeasurementWindow,
    MetricChannels,
    RunAccumulator,
    TargetRule,
    weighted_mean_in_celsius,
    weighted_percentile_in_celsius,
)

pytestmark = pytest.mark.base


class ChargeTargetArguments(TypedDict):
    """The arguments of every charge-target strategy, with the units each physical quantity carries."""

    supply_temperature_set_in_celsius: float
    storage_temperature_modifier_in_kelvin: float
    upper_temperature_offset_in_kelvin: float
    start_temperature_in_celsius: float
    share_of_upper_offset: float
    part_load_is_active: bool


def test_the_measurement_only_target_rules_keep_the_shipped_law_and_apply_the_offset_to_the_mean() -> None:
    """The rig's +0 K target drops the offset; its midpoint target ends a coarse step with the wanted mean."""
    arguments: ChargeTargetArguments = {
        "supply_temperature_set_in_celsius": 35.0,
        "storage_temperature_modifier_in_kelvin": 2.0,
        "upper_temperature_offset_in_kelvin": 5.0,
        "start_temperature_in_celsius": 38.0,
        "share_of_upper_offset": 0.5,
        "part_load_is_active": True,
    }
    assert MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TARGET_TEMPERATURE_STRATEGY is (
        SpaceHeatingEndTarget.at_half_offset_in_celsius
    )
    assert CaseBMeasurement.TARGET_STRATEGIES[TargetRule.END_HALF_OFFSET] is (
        SpaceHeatingEndTarget.at_half_offset_in_celsius
    )
    assert CaseBMeasurement.TARGET_STRATEGIES[TargetRule.MIDPOINT] is MeasuredChargeTargetStrategies.midpoint_of_step_in_celsius
    assert CaseBMeasurement.TARGET_STRATEGIES[TargetRule.END_AT_SUPPLY] is MeasuredChargeTargetStrategies.end_at_supply_in_celsius
    assert MeasuredChargeTargetStrategies.end_at_supply_in_celsius(**arguments) == 37.0
    assert MeasuredChargeTargetStrategies.midpoint_of_step_in_celsius(**arguments) == 41.0
    arguments["start_temperature_in_celsius"] = 36.0
    assert MeasuredChargeTargetStrategies.midpoint_of_step_in_celsius(**arguments) == 42.0
    arguments["part_load_is_active"] = False
    assert MeasuredChargeTargetStrategies.midpoint_of_step_in_celsius(**arguments) == 39.5


def test_the_weighted_supply_statistics_follow_the_mass_flow() -> None:
    """One 60 °C step at 0.2 kg/s and one 70 °C step at 0.6 kg/s give a 67.5 °C mean and a 70 °C median."""
    values_in_celsius = [60.0, 70.0]
    weights_in_kg_per_second = [0.2, 0.6]
    assert weighted_mean_in_celsius(
        values_in_celsius=values_in_celsius, weights_in_kg_per_second=weights_in_kg_per_second
    ) == pytest.approx(67.5)
    assert weighted_percentile_in_celsius(
        values_in_celsius=values_in_celsius, weights_in_kg_per_second=weights_in_kg_per_second, quantile=0.5
    ) == 70.0
    assert weighted_percentile_in_celsius(
        values_in_celsius=values_in_celsius, weights_in_kg_per_second=weights_in_kg_per_second, quantile=0.2
    ) == 60.0


def test_the_weighted_supply_statistics_refuse_empty_or_mismatched_samples() -> None:
    """A percentile without one flow for every temperature, or outside [0, 1], cannot be reported as a percentile."""
    with pytest.raises(ValueError, match="one positive mass flow"):
        weighted_mean_in_celsius(values_in_celsius=[], weights_in_kg_per_second=[])
    with pytest.raises(ValueError, match="one positive mass flow"):
        weighted_percentile_in_celsius(
            values_in_celsius=[60.0], weights_in_kg_per_second=[], quantile=0.99
        )
    with pytest.raises(ValueError, match="fraction from 0 to 1"):
        weighted_percentile_in_celsius(
            values_in_celsius=[60.0], weights_in_kg_per_second=[0.2], quantile=1.1
        )


def test_one_streamed_step_books_its_energies_comfort_and_forcing() -> None:
    """A 60 s step with 3600 W of rod, 7200 W of SH heat and 6000 W delivered gives 0.06, 0.12 and 0.10 kWh."""
    values = [3600.0, 1.0, 7200.0, 0.0, 1800.0, 0.0, 5400.0, 6000.0, 65.0, 0.2, 19.5]
    channels = MetricChannels(*range(len(values)))
    accumulator = RunAccumulator(seconds_per_timestep=60)
    accumulator.add_step(values, channels, passes=3, forced=True)
    result = accumulator.result(
        Measurement(MeasurementCase.CASE_B, MeasurementWindow.JANUARY_WEEK, TargetRule.MIDPOINT, 60)
    )
    assert result.steps == 1
    assert result.heating_rod_electricity_in_kwh == pytest.approx(0.06)
    assert result.space_heating_heating_rod_electricity_in_kwh == pytest.approx(0.06)
    assert result.heat_pump_heat_in_kwh == pytest.approx(0.12)
    assert result.rod_share_of_heat_pump_heat_in_percent == pytest.approx(50.0)
    assert result.delivered_heat_in_kwh == pytest.approx(0.10)
    assert result.space_heating_electricity_in_kwh == pytest.approx(0.09)
    assert result.total_heat_pump_electricity_in_kwh == pytest.approx(0.09)
    assert result.reached_supply_mean_in_celsius == pytest.approx(65.0)
    assert result.hours_below_20_degrees_celsius == pytest.approx(1.0 / 60.0)
    assert result.forced_steps == 1
    assert result.largest_pass_count == 3


def test_a_hot_water_step_books_its_rod_outside_space_heating() -> None:
    """A 60 s hot-water step (state 2) with 3600 W of rod counts 0.06 kWh of rod, none of it for space heating."""
    values = [3600.0, 2.0, 0.0, 7200.0, 0.0, 1800.0, 5400.0, 0.0, 50.0, 0.0, 20.5]
    channels = MetricChannels(*range(len(values)))
    accumulator = RunAccumulator(seconds_per_timestep=60)
    accumulator.add_step(values, channels, passes=2, forced=False)
    accumulator.add_step([0.0, 1.0, 7200.0, 0.0, 1800.0, 0.0, 1800.0, 6000.0, 60.0, 0.2, 20.5], channels, passes=2, forced=False)
    result = accumulator.result(
        Measurement(MeasurementCase.CASE_B, MeasurementWindow.JANUARY_WEEK, TargetRule.END_HALF_OFFSET, 60)
    )
    assert result.heating_rod_electricity_in_kwh == pytest.approx(0.06)
    assert result.space_heating_heating_rod_electricity_in_kwh == 0.0
    assert result.space_heating_rod_share_of_space_heating_heat_in_percent == 0.0
    assert result.rod_share_of_heat_pump_heat_in_percent == pytest.approx(25.0)
    assert result.reached_supply_mean_in_celsius == pytest.approx(60.0)
    assert result.reached_supply_p99_in_celsius == pytest.approx(60.0)
    assert result.hours_below_20_degrees_celsius == 0.0


def test_the_case_b_document_changes_the_house_and_emitters_but_not_the_twin() -> None:
    """Case B uses the unrenovated TABULA row, 70/55 radiators and the predefined occupancy; the twin stays recorded."""
    case_b = CaseBMeasurement.energy_system_document(MeasurementCase.CASE_B)
    assert case_b["components"]["Building"]["config"]["building_code"] == CaseBMeasurement.CASE_B_BUILDING_CODE
    assert case_b["components"]["HeatDistributionController"]["config"]["heating_system"] == (
        HeatDistributionSystemType.RADIATOR.name
    )
    assert case_b["components"]["HeatDistributionController"]["config"]["emitter_design_supply_class"] == (
        DesignSupplyClass.CONVENTIONAL.name
    )
    sized = CaseBMeasurement.energy_system_document(MeasurementCase.CASE_B_AUTO_EMITTERS)
    assert sized["components"]["Building"]["config"]["building_code"] == CaseBMeasurement.CASE_B_BUILDING_CODE
    assert sized["components"]["HeatDistributionController"]["config"]["heating_system"] == (
        HeatDistributionSystemType.RADIATOR.name
    )
    assert "emitter_design_supply_class" not in sized["components"]["HeatDistributionController"]["config"]
    assert case_b["components"]["UTSPConnector"]["config"]["data_acquisition_mode"] == (
        LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE.name
    )
    twin = CaseBMeasurement.energy_system_document(MeasurementCase.FLOOR_TWIN)
    assert "building_code" not in twin["components"]["Building"].get("config", {})
    assert "heating_system" not in twin["components"]["HeatDistributionController"].get("config", {})
    assert "emitter_design_supply_class" not in twin["components"]["HeatDistributionController"].get("config", {})
    assert twin["components"]["UTSPConnector"]["config"]["data_acquisition_mode"] == (
        LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE.name
    )
