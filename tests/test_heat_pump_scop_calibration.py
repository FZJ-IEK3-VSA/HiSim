"""The heat pump's calibration to a stated EN 14825 SCOP (hisim-component-physics-4g9.15).

A datasheet rates a heat pump's seasonal COP by the bin method of EN 14825. The tests pin that
method on the simulated machine (the sourced capacity law with the Carnot-efficiency COP,
:class:`CarnotCopHeatPump`), then show that the machine calibrated to one or two stated ratings is
rated exactly at them, that a calibrated call keeps its thermal output and only changes the
electricity the compressor draws, and that the component refuses a configuration no datasheet
could state.
"""

import re
from typing import Any, Dict

import pytest

from hisim.components.more_advanced_heat_pump.heat_pump import (
    CompressorControl,
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
)
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpStepConditions
from hisim.components.more_advanced_heat_pump.seasonal_cop import (
    ScopApplication,
    ScopCalibration,
    StandardizedSeasonalCop,
)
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


def heating_call(heatpump: Any, outlet: float = 35.0, outdoor: float = 2.0, p_th_min: float = 0.0) -> Dict[str, Any]:
    """One heating call of the machine at an outlet temperature, as the component makes it."""
    result: Dict[str, Any] = heatpump.simulate(
        t_in_primary=outdoor, t_in_secondary=outlet - 5.0, t_amb=outdoor, mode=1, p_th_min=p_th_min
    )
    return result


def conditions() -> "HeatPumpStepConditions":
    """Return one step's temperatures at A2 and a 30 °C space-heating return, in °C."""
    return HeatPumpStepConditions(
        source_temperature_in_celsius=2.0,
        ambient_temperature_in_celsius=2.0,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=0.0,
        space_heating_set_temperature_in_celsius=35.0,
        hot_water_supply_set_temperature_in_celsius=None,
    )


class TestTheBinMethod:
    """The EN 14825 rating of the uncalibrated machines: the pooled Keymark unit of each source type."""

    def test_the_air_water_machine_rates_3_32_at_w55_and_4_46_at_w35(self) -> None:
        """The two numbers the calibration factors are made of for an air/water machine.

        Close to the Keymark population's medians (W35 4.60, W55 3.39), which the law was fitted to.
        The relative capacity law moves the W55 rating by +0.02 against the former capacity surface.
        """
        heatpump = generic(1)
        assert StandardizedSeasonalCop.of(heatpump, ScopApplication.W55) == pytest.approx(3.34, abs=0.01)
        assert StandardizedSeasonalCop.of(heatpump, ScopApplication.W35) == pytest.approx(4.45, abs=0.01)

    def test_the_brine_water_machine_rates_3_94_at_w55_and_4_74_at_w35(self) -> None:
        """The brine/water machine, brine at 0 °C in every bin (Keymark medians W35 5.20, W55 3.90).

        The W35 rating rises from 4.74 to 5.14: the capacity law gives a liquid-source machine more capacity at
        the low outlets of the mild bins, so the compressor covers a larger share of the season's heat.
        """
        heatpump = generic(2)
        assert StandardizedSeasonalCop.of(heatpump, ScopApplication.W55) == pytest.approx(3.93, abs=0.01)
        assert StandardizedSeasonalCop.of(heatpump, ScopApplication.W35) == pytest.approx(5.14, abs=0.01)

    def test_a_brine_machine_rates_better_at_the_lower_outlet(self) -> None:
        """Brine enters at 0 °C in every bin; the lower outlet still wins."""
        heatpump = generic(2)
        w35 = StandardizedSeasonalCop.of(heatpump, ScopApplication.W35)
        w55 = StandardizedSeasonalCop.of(heatpump, ScopApplication.W55)
        assert w35 > w55 > 1

    def test_the_anchors_are_the_heat_weighted_mean_outlets(self) -> None:
        """28.9 °C for the W35 line and 40.7 °C for the W55 line (decision of 2026-09-23)."""
        assert StandardizedSeasonalCop.mean_outlet_temperature(ScopApplication.W35) == pytest.approx(28.9, abs=0.05)
        assert StandardizedSeasonalCop.mean_outlet_temperature(ScopApplication.W55) == pytest.approx(40.7, abs=0.05)
        assert ScopCalibration.ANCHORS == (
            StandardizedSeasonalCop.mean_outlet_temperature(ScopApplication.W35),
            StandardizedSeasonalCop.mean_outlet_temperature(ScopApplication.W55),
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
            StandardizedSeasonalCop.of(heatpump, ScopApplication.W35)


class TestTheCalibration:
    """The calibrated fit is rated at the stated SCOPs, and only the compressor's electricity moves."""

    @pytest.mark.parametrize(
        "group_id, w35, w55",
        [(1, None, 3.0), (1, 4.6, None), (1, 4.6, 3.4), (1, 5.5, 3.0), (2, 5.0, 3.8), (2, None, 3.4)],
    )
    def test_the_calibrated_fit_is_rated_at_the_stated_scops(self, group_id: int, w35: Any, w55: Any) -> None:
        """One rating, two ratings, a wide pair, a brine machine: each rates back exactly."""
        heatpump = generic(group_id)
        calibration = ScopCalibration.of(heatpump, w35, w55)
        for application, stated in ((ScopApplication.W35, w35), (ScopApplication.W55, w55)):
            if stated is not None:
                assert StandardizedSeasonalCop.of(heatpump, application, calibration) == pytest.approx(
                    stated, abs=ScopCalibration.TOLERANCE
                )

    @pytest.mark.parametrize(
        "group_id, w35, w55",
        [(1, 8.0, 1.5), (1, 3.0, 1.2), (2, 10.0, 1.5), (1, None, 1.1), (1, 10.0, 10.0), (2, None, 1.1)],
    )
    def test_the_pairs_the_fixed_point_iteration_missed_are_rated_exactly(
        self, group_id: int, w35: Any, w55: Any
    ) -> None:
        """8.0 / 1.5 was slow, 3.0 / 1.2 and the brine 10 / 1.5 stalled; they and the extremes are met exactly."""
        heatpump = generic(group_id)
        calibration = ScopCalibration.of(heatpump, w35, w55)
        for application, stated in ((ScopApplication.W35, w35), (ScopApplication.W55, w55)):
            if stated is not None:
                assert StandardizedSeasonalCop.of(heatpump, application, calibration) == pytest.approx(
                    stated, abs=ScopCalibration.TOLERANCE
                )

    def test_a_pair_beyond_the_machines_reach_is_refused_with_the_limit(self) -> None:
        """With W35 at 6.0 the air/water machine cannot rate W55 below 1.28, whatever the factors."""
        with pytest.raises(
            ValueError, match=re.escape("with W35 at 6.0, the Carnot-efficiency COP cannot rate below W55 1.28")
        ):
            ScopCalibration.of(generic(1), 6.0, 1.1)

    def test_the_factors_stay_moderate_for_a_wide_pair(self) -> None:
        """The reason for the mean-outlet anchors: 5.5 / 3.0 does not drive a factor to 0.46 (now 1.28 / 0.85)."""
        factors = ScopCalibration.of(generic(1), 5.5, 3.0).factors
        assert all(0.6 < factor < 1.3 for factor in factors.values())

    def test_a_calibrated_call_keeps_its_heat_and_scales_the_electricity(self) -> None:
        """P_th is unchanged; P_el is divided and the COP multiplied by the factor."""
        heatpump = generic(1)
        calibration = ScopCalibration.of(heatpump, None, 3.0)
        factor = calibration.factors[ScopApplication.W55]
        raw = heating_call(heatpump)
        calibrated = calibration.apply(raw, mode=1)
        assert float(calibrated["P_th"]) == pytest.approx(float(raw["P_th"]))
        assert float(calibrated["P_el"]) == pytest.approx(float(raw["P_el"]) / factor)
        assert float(calibrated["COP"]) == pytest.approx(float(raw["COP"]) * factor)

    def test_the_factor_is_linear_between_the_anchors_and_constant_outside(self) -> None:
        """Two ratings: the W35 factor below 28.9 °C, the W55 factor above 40.7 °C, a line between."""
        calibration = ScopCalibration({ScopApplication.W35: 0.9, ScopApplication.W55: 1.2})
        low = StandardizedSeasonalCop.mean_outlet_temperature(ScopApplication.W35)
        high = StandardizedSeasonalCop.mean_outlet_temperature(ScopApplication.W55)
        assert calibration.factor(20.0) == pytest.approx(0.9)
        assert calibration.factor(60.0) == pytest.approx(1.2)
        assert calibration.factor((low + high) / 2) == pytest.approx(1.05)

    def test_a_cooling_call_is_left_alone(self) -> None:
        """Cooling is out of scope: the Carnot-efficiency EER and its electricity are not calibrated."""
        calibration = ScopCalibration({ScopApplication.W55: 0.8})
        cooling = {"COP": 0.0, "EER": 3.0, "P_th": -4000.0, "P_el": 1300.0, "T_out": 18.0}
        assert calibration.apply(cooling, mode=2) == cooling

    def test_a_call_above_the_former_rod_switch_is_calibrated_as_the_compressor(self) -> None:
        """At A-7/W65 the old COP plane ran the rod alone (COP 1); the machine runs the compressor, and is scaled.

        Catches the calibration skipping a call it takes for a rod's: the compressor has no rod of its own.
        """
        heatpump = generic(1)
        calibration = ScopCalibration({ScopApplication.W55: 0.8})
        raw = heating_call(heatpump, outlet=65.0, outdoor=-7.0)
        assert float(raw["COP"]) > 1.5
        calibrated = calibration.apply(raw, mode=1)
        assert float(calibrated["COP"]) == pytest.approx(float(raw["COP"]) * 0.8)
        assert float(calibrated["P_th"]) == pytest.approx(float(raw["P_th"]))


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
        assert not component.scop_calibration.factors
        answer = component.compressor_result(conditions(), outlet_temperature_in_celsius=35.0, mode=1)
        raw = component.heatpump.simulate(t_in_primary=2.0, t_in_secondary=30.0, t_amb=2.0, mode=1)
        assert answer.electrical_power_in_watt == pytest.approx(float(raw["P_el"]))

    def test_a_stated_pair_calibrates_every_heating_call(self) -> None:
        """The component's answer carries the calibrated electricity, and the report names the factors."""
        component = self.build(
            self.config(standardized_scop_en14825_w35=4.6, standardized_scop_en14825_w55=3.4)
        )
        assert set(component.scop_calibration.factors) == {ScopApplication.W35, ScopApplication.W55}
        answer = component.compressor_result(conditions(), outlet_temperature_in_celsius=35.0, mode=1)
        raw = component.heatpump.simulate(t_in_primary=2.0, t_in_secondary=30.0, t_amb=2.0, mode=1)
        factor = component.scop_calibration.factor(float(raw["T_out"]))
        assert answer.electrical_power_in_watt == pytest.approx(float(raw["P_el"]) / factor)
        assert any("SCOP calibration factor W55" in line for line in component.write_to_report())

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
