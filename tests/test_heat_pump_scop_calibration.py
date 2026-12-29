"""The heat pump's calibration to a stated EN 14825 SCOP (hisim-component-physics-4g9.15).

A datasheet rates a heat pump's seasonal COP by the bin method of EN 14825. The tests pin that
method on the simulated machine (the sourced capacity law with the Carnot-efficiency COP,
:class:`CarnotCopHeatPump`), then show that the machine calibrated to one or two stated ratings is
rated exactly at them, that a calibrated call keeps its thermal output and only changes the
electricity the compressor draws, and that the component refuses a configuration no datasheet
could state.
"""

import math
import re
from typing import Any, Dict

import pytest

from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CompressorResult
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, En14825Cycling, PartLoadRating
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpStepConditions
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopApplication, ScopCalibration, StandardizedSeasonalCop
from hisim.config import ConfigurationRefusedError
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


def generic(group_id: int = 1) -> CarnotCopHeatPump:
    """Return the pooled air/water (group 1) or brine/water (group 2) machine, 10 kW at A-7/W52."""
    return CarnotCopHeatPump(
        group_id=group_id,
        rated_thermal_power_in_watt=10000.0,
        rating_source_temperature_in_celsius=-7.0 if group_id == 1 else 0.0,
        rating_outlet_temperature_in_celsius=52.0,
    )


def group_default(heatpump: Any) -> PartLoadRating:
    """Return the cycling term of a bare machine: its hplib group's default compressor control, no configured minimum.

    Group 1 rates as an inverter, group 2 as an on/off unit, each with its full output in the bin as the minimum.
    The rating needs this stated, as the component states it from its configuration (``PartLoadRating.of_config``).
    """
    return PartLoadRating(En14825Cycling.control_of_group(int(heatpump.group_id)))


def heating_call(heatpump: CarnotCopHeatPump, outlet: float = 35.0, outdoor: float = 2.0) -> CompressorResult:
    """One heating call of the machine at an outlet temperature, as the component makes it."""
    return heatpump.heating(source_temperature_in_celsius=outdoor, outlet_temperature_in_celsius=outlet)


def conditions() -> "HeatPumpStepConditions":
    """Return one step's temperatures at A2 and a 30 °C space-heating return, in °C."""
    return HeatPumpStepConditions(
        source_temperature_in_celsius=2.0,
        ambient_temperature_in_celsius=2.0,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=0.0,
        space_heating_set_temperature_in_celsius=35.0,
        hot_water_supply_set_temperature_in_celsius=None,
        minimal_cooling_supply_temperature_in_celsius=19.0,
        space_heating_set_temperature_without_raise_in_celsius=35.0,
        hot_water_supply_set_temperature_without_raise_in_celsius=None,
    )


class TestTheBinMethod:
    """The EN 14825 rating of the uncalibrated machines: the pooled Keymark unit of each source type."""

    def test_the_air_water_machine_rates_3_32_at_w55_and_4_46_at_w35(self) -> None:
        """The two numbers the calibration factors are made of for an air/water machine.

        Close to the Keymark population's medians (W35 4.60, W55 3.39), which the law was fitted to.
        The relative capacity law moves the W55 rating by +0.02 against the former capacity surface.
        """
        heatpump = generic(1)
        assert StandardizedSeasonalCop.of(
            heatpump=heatpump, application=ScopApplication.W55, part_load=group_default(heatpump)
        ) == pytest.approx(3.34, abs=0.02)
        assert StandardizedSeasonalCop.of(
            heatpump=heatpump, application=ScopApplication.W35, part_load=group_default(heatpump)
        ) == pytest.approx(4.45, abs=0.02)

    def test_the_brine_water_machine_rates_with_cycling_and_capacity_law(self) -> None:
        """The on/off brine machine with EN 14825 Cdh 0.9 and the relative capacity law."""
        heatpump = generic(2)
        assert StandardizedSeasonalCop.of(
            heatpump=heatpump, application=ScopApplication.W55, part_load=group_default(heatpump)
        ) == pytest.approx(3.54, abs=0.01)
        assert StandardizedSeasonalCop.of(
            heatpump=heatpump, application=ScopApplication.W35, part_load=group_default(heatpump)
        ) == pytest.approx(4.57, abs=0.01)

    def test_a_brine_machine_rates_better_at_the_lower_outlet(self) -> None:
        """Brine enters at 0 °C in every bin; the lower outlet still wins."""
        heatpump = generic(2)
        w35 = StandardizedSeasonalCop.of(
            heatpump=heatpump, application=ScopApplication.W35, part_load=group_default(heatpump)
        )
        w55 = StandardizedSeasonalCop.of(
            heatpump=heatpump, application=ScopApplication.W55, part_load=group_default(heatpump)
        )
        assert w35 > w55 > 1

    def test_the_anchors_are_the_heat_weighted_mean_outlets(self) -> None:
        """28.9 °C for the W35 line and 40.7 °C for the W55 line (decision of 2026-09-23)."""
        assert StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(
            application=ScopApplication.W35
        ) == pytest.approx(28.9, abs=0.05)
        assert StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(
            application=ScopApplication.W55
        ) == pytest.approx(40.7, abs=0.05)
        assert ScopCalibration.ANCHORS == (
            StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(application=ScopApplication.W35),
            StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(application=ScopApplication.W55),
        )

    def test_a_machine_of_another_group_is_refused_by_name(self) -> None:
        """The bins' source temperature is defined for air/water and brine/water only."""
        heatpump = CarnotCopHeatPump(
            group_id=3,
            rated_thermal_power_in_watt=10000.0,
            rating_source_temperature_in_celsius=10.0,
            rating_outlet_temperature_in_celsius=52.0,
        )
        with pytest.raises(ValueError, match="this one is group 3"):
            StandardizedSeasonalCop.of(
                heatpump=heatpump, application=ScopApplication.W35, part_load=group_default(heatpump)
            )


class OneBinRating(StandardizedSeasonalCop):
    """The EN 14825 rating of one mild bin, so the cycling term can be checked on hand numbers."""

    BINS = ((12, 1),)


class ConstantMachine:
    """A heat pump of group 2 with one full-load COP and one output at every temperature."""

    group_id = 2
    FULL_LOAD_THERMAL_POWER_IN_WATT = 10000.0
    FULL_LOAD_COP = 4.0

    def heating(self, *, source_temperature_in_celsius: float, outlet_temperature_in_celsius: float) -> CompressorResult:
        """Return the same full-load answer at every temperature."""
        del source_temperature_in_celsius
        return CompressorResult(
            outlet_temperature_in_celsius=outlet_temperature_in_celsius,
            mass_flow_in_kg_per_second=0.478,
            thermal_power_in_watt=self.FULL_LOAD_THERMAL_POWER_IN_WATT,
            electrical_power_in_watt=self.FULL_LOAD_THERMAL_POWER_IN_WATT / self.FULL_LOAD_COP,
            cop=self.FULL_LOAD_COP,
            eer=0.0,
        )


class LowCopMachine(ConstantMachine):
    """The constant machine with a full-load COP of 1.2, which cycling degrades below 1."""

    FULL_LOAD_COP = 1.2


class TestTheCyclingTerm:
    """EN 14825's Cdh in a bin below the minimum output, and what it does to the calibration."""

    @pytest.mark.parametrize(
        ("full_load_cop", "capacity_ratio", "cdh", "expected"),
        [(4.0, 0.5, 0.9, 4.0 * 0.5 / (0.9 * 0.5 + 0.1)), (4.0, 0.5, 1.0, 4.0), (4.0, 1.0, 0.9, 4.0), (3.0, 0.1, 0.9, 3.0 * 0.1 / (0.9 * 0.1 + 0.1))],
    )
    def test_the_bin_formula_on_hand_numbers(self, full_load_cop: float, capacity_ratio: float, cdh: float, expected: float) -> None:
        """A bin's COP is COP_full * CR / (Cdh * CR + 1 - Cdh); an inverter and a full-load bin keep COP_full."""
        assert StandardizedSeasonalCop.cycling_cop(
            full_load_cop=full_load_cop, capacity_ratio=capacity_ratio, cycling_degradation_coefficient=cdh
        ) == pytest.approx(expected)

    @pytest.mark.parametrize(
        ("full_load_cop", "capacity_ratio", "cdh", "message"),
        [
            (0.0, 0.5, 0.9, "full-load COP is above 0"),
            (4.0, 1.1, 0.9, "capacity ratio lies in"),
            (4.0, 0.0, 1.0, re.escape("capacity ratio lies in (0, 1]")),
            (4.0, 0.0, 0.9, re.escape("capacity ratio lies in (0, 1]")),
            (4.0, 0.5, 0.0, "Cdh lies in"),
        ],
    )
    def test_the_bin_formula_refuses_impossible_arguments(
        self, full_load_cop: float, capacity_ratio: float, cdh: float, message: str
    ) -> None:
        """A non-positive COP, a capacity ratio outside (0, 1] or a Cdh outside (0, 1] would rate a wrong bin.

        Catches a capacity ratio of 0 let through: with the inverter's Cdh of 1.0 it divides by zero, with 0.9 it
        rates a COP of 0.
        """
        with pytest.raises(ValueError, match=message):
            StandardizedSeasonalCop.cycling_cop(
                full_load_cop=full_load_cop, capacity_ratio=capacity_ratio, cycling_degradation_coefficient=cdh
            )

    @pytest.mark.parametrize("minimum_output_in_watt", [1000.0, 2500.0])
    def test_an_inverter_is_unchanged_above_and_below_its_minimum_output(self, minimum_output_in_watt: float) -> None:
        """Cdh is 1.0 for an inverter: a bin above or below its minimum output keeps the full-load COP of 4.0."""
        rating = OneBinRating.of(
            heatpump=ConstantMachine(),
            application=ScopApplication.W55,
            part_load=PartLoadRating(CompressorControl.INVERTER, minimum_output_in_watt),
        )
        assert rating == pytest.approx(4.0)

    def test_an_on_off_machine_rates_2_711_in_the_mild_bin(self) -> None:
        """One mild bin at A12/W30: 1739 W of demand, a 10 kW output, CR 0.1739, Cdh 0.9, COP 2.711.

        With no cycling the bin rates 4.0; the whole 32 % drop is the standard's cycling term. Without Cdh in the
        rating, a calibration factor would have to absorb it instead.
        """
        rating = OneBinRating.of(
            heatpump=ConstantMachine(),
            application=ScopApplication.W55,
            part_load=PartLoadRating(CompressorControl.ON_OFF),
        )
        demand = (
            ConstantMachine.FULL_LOAD_THERMAL_POWER_IN_WATT
            / StandardizedSeasonalCop.DESIGN_SIZING_PART_LOAD
            * OneBinRating.part_load_ratio(outdoor_temperature_in_celsius=12.0)
        )
        capacity_ratio = demand / ConstantMachine.FULL_LOAD_THERMAL_POWER_IN_WATT
        expected = ConstantMachine.FULL_LOAD_COP * capacity_ratio / (0.9 * capacity_ratio + 0.1)
        assert rating == pytest.approx(expected)
        assert rating == pytest.approx(2.711, abs=0.001)

    def test_a_bin_whose_cycling_cop_falls_to_1_runs_the_back_up_heater(self) -> None:
        """A full-load COP of 1.2 cycling at A12/W30 (CR 0.1739, Cdh 0.9) degrades to 0.814: the heater runs at COP 1.

        Catches the COP-1 rule applied before the cycling term only: the compressor would be billed at 0.814, below
        the heater it is meant to hand over to, and a rating would no longer rise with its calibration factor.
        """
        machine = LowCopMachine()
        demand = (
            ConstantMachine.FULL_LOAD_THERMAL_POWER_IN_WATT
            / StandardizedSeasonalCop.DESIGN_SIZING_PART_LOAD
            * OneBinRating.part_load_ratio(outdoor_temperature_in_celsius=12.0)
        )
        capacity_ratio = demand / ConstantMachine.FULL_LOAD_THERMAL_POWER_IN_WATT
        assert StandardizedSeasonalCop.cycling_cop(
            full_load_cop=1.2, capacity_ratio=capacity_ratio, cycling_degradation_coefficient=0.9
        ) == pytest.approx(0.814, abs=0.001)
        rating = OneBinRating.of(
            heatpump=machine,
            application=ScopApplication.W55,
            part_load=PartLoadRating(CompressorControl.ON_OFF),
        )
        assert rating == pytest.approx(1.0)

    @pytest.mark.parametrize(
        ("group_id", "control", "w35", "w55"),
        [
            (1, CompressorControl.INVERTER, 4.6, 3.4),
            (1, CompressorControl.INVERTER, 5.5, 3.0),
            (2, CompressorControl.ON_OFF, 5.0, 3.8),
            (2, CompressorControl.ON_OFF, None, 3.4),
        ],
    )
    def test_the_exact_rating_holds_with_the_cycling_term(
        self, group_id: int, control: CompressorControl, w35: Any, w55: Any
    ) -> None:
        """Air and brine, one and two stated SCOPs: a solve that applies Cdh rates back exactly at its stated pair."""
        heatpump = generic(group_id)
        part_load = PartLoadRating(control, 2500.0 if control is CompressorControl.INVERTER else None)
        calibration = ScopCalibration.of(heatpump=heatpump, scop_w35=w35, scop_w55=w55, part_load=part_load)
        for application, stated in ((ScopApplication.W35, w35), (ScopApplication.W55, w55)):
            if stated is not None:
                assert StandardizedSeasonalCop.of(
                    heatpump=heatpump, application=application, calibration=calibration, part_load=part_load
                ) == pytest.approx(stated, abs=ScopCalibration.TOLERANCE)


class TestTheCalibration:
    """The calibrated fit is rated at the stated SCOPs, and only the compressor's electricity moves."""

    @pytest.mark.parametrize(
        "group_id, w35, w55",
        [(1, None, 3.0), (1, 4.6, None), (1, 4.6, 3.4), (1, 5.5, 3.0), (2, 5.0, 3.8), (2, None, 3.4)],
    )
    def test_the_calibrated_fit_is_rated_at_the_stated_scops(self, group_id: int, w35: Any, w55: Any) -> None:
        """One rating, two ratings, a wide pair, a brine machine: each rates back exactly."""
        heatpump = generic(group_id)
        calibration = ScopCalibration.of(heatpump=heatpump, scop_w35=w35, scop_w55=w55, part_load=group_default(heatpump))
        for application, stated in ((ScopApplication.W35, w35), (ScopApplication.W55, w55)):
            if stated is not None:
                assert StandardizedSeasonalCop.of(
                    heatpump=heatpump, application=application, calibration=calibration, part_load=group_default(heatpump)
                ) == pytest.approx(stated, abs=ScopCalibration.TOLERANCE)

    @pytest.mark.parametrize(
        "group_id, w35, w55",
        [(1, 8.0, 1.5), (1, 3.0, 1.2), (2, 10.0, 1.5), (1, None, 1.1), (1, 10.0, 10.0), (2, None, 1.1)],
    )
    def test_the_pairs_the_fixed_point_iteration_missed_are_rated_exactly(
        self, group_id: int, w35: Any, w55: Any
    ) -> None:
        """8.0 / 1.5 was slow, 3.0 / 1.2 and the brine 10 / 1.5 stalled; they and the extremes are met exactly."""
        heatpump = generic(group_id)
        calibration = ScopCalibration.of(heatpump=heatpump, scop_w35=w35, scop_w55=w55, part_load=group_default(heatpump))
        for application, stated in ((ScopApplication.W35, w35), (ScopApplication.W55, w55)):
            if stated is not None:
                assert StandardizedSeasonalCop.of(
                    heatpump=heatpump, application=application, calibration=calibration, part_load=group_default(heatpump)
                ) == pytest.approx(stated, abs=ScopCalibration.TOLERANCE)

    def test_a_pair_beyond_the_machines_reach_is_refused_with_the_limit(self) -> None:
        """With W35 at 6.0 the air/water machine cannot rate W55 below 1.28, whatever the factors."""
        with pytest.raises(
            ValueError, match=re.escape("with W35 at 6.0, the Carnot-efficiency COP cannot rate below W55 1.28")
        ):
            ScopCalibration.of(
                heatpump=generic(1), scop_w35=6.0, scop_w55=1.1, part_load=PartLoadRating(CompressorControl.INVERTER)
            )

    def test_the_factors_stay_moderate_for_a_wide_pair(self) -> None:
        """The reason for the mean-outlet anchors: 5.5 / 3.0 does not drive a factor to 0.46 (now 1.29 / 0.85)."""
        calibration = ScopCalibration.of(
            heatpump=generic(1), scop_w35=5.5, scop_w55=3.0, part_load=PartLoadRating(CompressorControl.INVERTER)
        )
        assert calibration.factor_at_w35_anchor == pytest.approx(1.2884, abs=1e-3)
        assert calibration.factor_at_w55_anchor == pytest.approx(0.85, abs=0.005)

    @pytest.mark.parametrize("scops", [{"scop_w35": 4.6, "scop_w55": None}, {"scop_w35": None, "scop_w55": 3.0}])
    def test_one_stated_rating_gives_one_factor_at_every_outlet(self, scops: Dict[str, Any]) -> None:
        """Catches a single rating that leaves the other anchor at 1, so that the factor would slope between them."""
        calibration = ScopCalibration.of(heatpump=generic(1), part_load=group_default(generic(1)), **scops)
        assert calibration.factor_at_w35_anchor == calibration.factor_at_w55_anchor != 1.0
        for outlet_temperature_in_celsius in (20.0, 35.0, 60.0):
            assert calibration.factor(outlet_temperature_in_celsius=outlet_temperature_in_celsius) == calibration.factor_at_w55_anchor

    @pytest.mark.parametrize("scop", [math.nan, math.inf, -3.0, 1.0, 10.5])
    @pytest.mark.parametrize("rating", ["scop_w35", "scop_w55"])
    def test_a_scop_no_datasheet_states_is_refused_before_the_solve(self, rating: str, scop: float) -> None:
        """Catches a NaN that runs through all rounds of the solve, and a range checked by only one of the callers."""
        scops: Dict[str, Any] = {"scop_w35": None, "scop_w55": None, rating: scop}
        with pytest.raises(ValueError, match="above 1 and at most 10"):
            ScopCalibration.of(heatpump=generic(1), part_load=group_default(generic(1)), **scops)

    @pytest.mark.parametrize("name", ["factor_at_w35_anchor", "factor_at_w55_anchor"])
    @pytest.mark.parametrize("factor", [0.0, -0.5, math.nan, math.inf])
    def test_a_factor_no_cop_can_be_multiplied_by_is_refused(self, name: str, factor: float) -> None:
        """Catches a calibration that would stop, invert or blur the compressor's electricity."""
        with pytest.raises(ValueError, match=f"{name} must be finite and above 0"):
            ScopCalibration(**{"factor_at_w35_anchor": 1.0, "factor_at_w55_anchor": 1.0, name: factor})

    def test_an_uncalibrated_machine_answers_as_the_compressor_does(self) -> None:
        """Catches a neutral calibration that moves the operating point by a rounding."""
        for outlet in (25.0, 35.0, 65.0):
            raw = heating_call(generic(1), outlet=outlet)
            assert ScopCalibration.uncalibrated().apply(result=raw) == raw

    def test_a_calibrated_call_keeps_its_heat_and_scales_the_electricity(self) -> None:
        """P_th is unchanged; P_el is divided and the COP multiplied by the factor."""
        heatpump = generic(1)
        calibration = ScopCalibration.of(heatpump=heatpump, scop_w35=None, scop_w55=3.0, part_load=group_default(heatpump))
        factor = calibration.factor_at_w55_anchor
        raw = heating_call(heatpump)
        calibrated = calibration.apply(result=raw)
        assert calibrated.thermal_power_in_watt == pytest.approx(raw.thermal_power_in_watt)
        assert calibrated.electrical_power_in_watt == pytest.approx(raw.electrical_power_in_watt / factor)
        assert calibrated.cop == pytest.approx(raw.cop * factor)

    def test_the_factor_is_linear_between_the_anchors_and_constant_outside(self) -> None:
        """Two ratings: the W35 factor below 28.9 °C, the W55 factor above 40.7 °C, a line between."""
        calibration = ScopCalibration(factor_at_w35_anchor=0.9, factor_at_w55_anchor=1.2)
        low = StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(application=ScopApplication.W35)
        high = StandardizedSeasonalCop.mean_outlet_temperature_in_celsius(application=ScopApplication.W55)
        assert calibration.factor(outlet_temperature_in_celsius=20.0) == pytest.approx(0.9)
        assert calibration.factor(outlet_temperature_in_celsius=60.0) == pytest.approx(1.2)
        assert calibration.factor(outlet_temperature_in_celsius=(low + high) / 2) == pytest.approx(1.05)

    def test_a_cooling_call_is_left_alone(self) -> None:
        """Cooling is out of scope: the Carnot-efficiency EER and its electricity are not calibrated."""
        calibration = ScopCalibration(factor_at_w35_anchor=0.8, factor_at_w55_anchor=0.8)
        cooling = CompressorResult(
            outlet_temperature_in_celsius=18.0,
            mass_flow_in_kg_per_second=0.38,
            thermal_power_in_watt=-4000.0,
            electrical_power_in_watt=1300.0,
            cop=0.0,
            eer=3.0,
        )
        assert calibration.apply(result=cooling) == cooling

    def test_a_call_above_the_former_rod_switch_is_calibrated_as_the_compressor(self) -> None:
        """At A-7/W65 the old COP plane ran the rod alone (COP 1); the machine runs the compressor, and is scaled.

        Catches the calibration skipping a call it takes for a rod's: the compressor has no rod of its own.
        """
        heatpump = generic(1)
        calibration = ScopCalibration(factor_at_w35_anchor=0.8, factor_at_w55_anchor=0.8)
        raw = heating_call(heatpump, outlet=65.0, outdoor=-7.0)
        assert raw.cop > 1.5
        calibrated = calibration.apply(result=raw)
        assert calibrated.cop == pytest.approx(raw.cop * 0.8)
        assert calibrated.thermal_power_in_watt == pytest.approx(raw.thermal_power_in_watt)


class TestTheComponent:
    """The configuration's two fields reach the component, and an impossible one is refused."""

    @staticmethod
    def config(**fields: Any) -> MoreAdvancedHeatPumpHPLibConfig:
        """An 8 kW air/water machine with the given SCOP fields."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        config.set_thermal_output_power_in_watt = 8000.0
        config.heating_rod_rated_electrical_power_in_watt = 8000.0
        config.compressor_control = CompressorControl.INVERTER
        config.minimum_thermal_output_power_in_watt = 1800.0
        config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
        config.heating_reference_temperature_in_celsius = -7.0
        config.maximal_space_heating_supply_temperature_in_celsius = 75.0
        for name, value in fields.items():
            setattr(config, name, value)
        return config

    @staticmethod
    def build(config: MoreAdvancedHeatPumpHPLibConfig) -> MoreAdvancedHeatPumpHPLib:
        """The component on a one-day simulation."""
        return MoreAdvancedHeatPumpHPLib(SimulationParameters.one_day_only(2021, 900), config)

    def test_without_a_scop_nothing_is_calibrated(self) -> None:
        """The uncalibrated machine: no factor, and the component's answer is the machine's own."""
        component = self.build(self.config())
        assert component.scop_calibration == ScopCalibration.uncalibrated()
        assert not any("SCOP calibration factor" in line for line in component.write_to_report())
        answer = component.compressor_result(conditions(), outlet_temperature_in_celsius=35.0, mode=1)
        raw = component.heatpump.heating(source_temperature_in_celsius=2.0, outlet_temperature_in_celsius=35.0)
        assert answer.electrical_power_in_watt == pytest.approx(raw.electrical_power_in_watt)

    def test_a_stated_pair_is_solved_with_the_configured_compressor_control(self) -> None:
        """A component's ON_OFF machine is rated with Cdh 0.9, so its factors differ from the inverter's.

        Catches the solve ignoring ``compressor_control``: the ON_OFF machine calibrated with the inverter's
        factors would be rated below its stated W55 SCOP.
        """
        fields = {"standardized_scop_en14825_w35": 4.6, "standardized_scop_en14825_w55": 3.4}
        on_off = self.build(self.config(**fields, compressor_control=CompressorControl.ON_OFF))
        inverter = self.build(self.config(**fields, compressor_control=CompressorControl.INVERTER))
        assert on_off.scop_calibration != inverter.scop_calibration
        part_load = PartLoadRating(CompressorControl.ON_OFF)
        for application, stated in ((ScopApplication.W35, 4.6), (ScopApplication.W55, 3.4)):
            assert StandardizedSeasonalCop.of(
                heatpump=on_off.heatpump,
                application=application,
                calibration=on_off.scop_calibration,
                part_load=part_load,
            ) == pytest.approx(stated, abs=ScopCalibration.TOLERANCE)
        assert (
            StandardizedSeasonalCop.of(
                heatpump=on_off.heatpump,
                application=ScopApplication.W55,
                calibration=inverter.scop_calibration,
                part_load=part_load,
            )
            < 3.4
        )

    def test_a_group_1_machine_configured_on_off_rates_as_on_off(self) -> None:
        """An air/water (hplib group 1) machine configured ``ON_OFF`` is rated as an on/off unit, not as its group's inverter.

        ``PartLoadRating.of_config`` is the one place the configuration becomes the rating's input. Calibrated to
        4.6 / 3.4 with it, the machine rates W55 3.400; rated with its group's default, an inverter, the same
        calibration gives 3.677. Catches a rating that falls back to the hplib group's default control.
        """
        config = self.config(
            standardized_scop_en14825_w35=4.6, standardized_scop_en14825_w55=3.4, compressor_control=CompressorControl.ON_OFF
        )
        component = self.build(config)
        part_load = PartLoadRating.of_config(config)
        assert int(component.heatpump.group_id) == 1
        assert part_load == PartLoadRating(CompressorControl.ON_OFF, 1800.0)
        assert StandardizedSeasonalCop.of(
            heatpump=component.heatpump,
            application=ScopApplication.W55,
            calibration=component.scop_calibration,
            part_load=part_load,
        ) == pytest.approx(3.4, abs=ScopCalibration.TOLERANCE)
        assert StandardizedSeasonalCop.of(
            heatpump=component.heatpump,
            application=ScopApplication.W55,
            calibration=component.scop_calibration,
            part_load=group_default(component.heatpump),
        ) == pytest.approx(3.824, abs=0.002)

    def test_a_stated_pair_calibrates_every_heating_call(self) -> None:
        """The component's answer carries the calibrated electricity, and the report names the factors."""
        component = self.build(
            self.config(standardized_scop_en14825_w35=4.6, standardized_scop_en14825_w55=3.4)
        )
        answer = component.compressor_result(conditions(), outlet_temperature_in_celsius=35.0, mode=1)
        raw = component.heatpump.heating(source_temperature_in_celsius=2.0, outlet_temperature_in_celsius=35.0)
        factor = component.scop_calibration.factor(outlet_temperature_in_celsius=raw.outlet_temperature_in_celsius)
        assert answer.electrical_power_in_watt == pytest.approx(raw.electrical_power_in_watt / factor)
        calibration = component.scop_calibration
        assert component.write_to_report()[-2:] == [
            f"SCOP calibration factor W35: {calibration.factor_at_w35_anchor:.4f}",
            f"SCOP calibration factor W55: {calibration.factor_at_w55_anchor:.4f}",
        ]

    @pytest.mark.parametrize(
        "fields, message",
        [
            ({"standardized_scop_en14825_w55": 1.0}, "above 1"),
            ({"standardized_scop_en14825_w35": 11.0}, "at most"),
            ({"standardized_scop_en14825_w35": 3.4, "standardized_scop_en14825_w55": 4.6}, "cannot outperform"),
            (
                {"standardized_scop_en14825_w35": 6.0, "standardized_scop_en14825_w55": 1.1},
                "HeatPump.*: "
                + re.escape(
                    "the stated SCOPs W35 6.0 and W55 1.1 cannot be met: with W35 at 6.0, the air/water "
                    "Carnot-efficiency COP cannot rate below W55 1.28; a lower W55 rating would need a factor "
                    "below 0.001 at the W55 anchor (40.7 °C)."
                ),
            ),
        ],
    )
    def test_an_impossible_scop_is_refused_by_name(self, fields: Dict[str, float], message: str) -> None:
        """A SCOP of 1 or less, above 10, a W55 rating above W35, or a pair the fit cannot reach fails the build."""
        with pytest.raises(ValueError, match=message):
            self.build(self.config(**fields))

    def test_any_compressor_with_a_group_and_operating_points_is_calibrated(self) -> None:
        """Catches a calibration that reads more of a machine than its group and its heating operating points."""
        config = self.config(standardized_scop_en14825_w55=3.0)
        calibration = MoreAdvancedHeatPumpHPLib.calibration_of(config, ConstantMachine())
        assert StandardizedSeasonalCop.of(
            heatpump=ConstantMachine(),
            application=ScopApplication.W55,
            calibration=calibration,
            part_load=PartLoadRating.of_config(config),
        ) == pytest.approx(3.0, abs=1e-4)

    def test_a_w55_rating_above_w35_is_a_configuration_refusal_and_a_scop_out_of_range_is_not(self) -> None:
        """Catches the W55-above-W35 refusal losing its type, which the assembly test harness counts as handled.

        Each SCOP lies in its own range, their combination does not exist: ``ConfigurationRefusedError``.
        A SCOP outside the component's own bounds stays a plain ``ValueError``: an assembly's ``range``
        can and must exclude it, so the harness must keep failing on it.
        """
        with pytest.raises(ConfigurationRefusedError, match="the W55 SCOP 4.6 is above the W35 SCOP 3.4"):
            self.build(self.config(standardized_scop_en14825_w35=3.4, standardized_scop_en14825_w55=4.6))
        with pytest.raises(ValueError, match="at most") as caught:
            self.build(self.config(standardized_scop_en14825_w35=11.0))
        assert not isinstance(caught.value, ConfigurationRefusedError)
        self.build(self.config(standardized_scop_en14825_w35=4.5, standardized_scop_en14825_w55=4.5))
