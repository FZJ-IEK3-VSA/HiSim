"""The subcomponents of the boiler, the heat pump's rating, the solar collector and the emitters refuse bad settings.

A subcomponent checks its settings when it is built, so a wrong one fails with the component and not in the first step,
and it takes every value by name, so two numbers of the same kind cannot be swapped unnoticed. The checks of
:class:`ScopCalibration` are tested in ``tests/test_heat_pump_scop_calibration.py`` and those of :class:`EmitterDesign`
in ``tests/subcomponents/test_emitter_design.py``, beside what the two calculate.
"""

import math
from typing import Any, Callable, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.generic_boiler.burner import BurnerModulation, BurnerState, BurnerTimes, CombustionEfficiencyCurve
from hisim.components.more_advanced_heat_pump.carnot_cop import HeatSourceType
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopApplication, ScopCalibration, StandardizedSeasonalCop
from hisim.components.solar_thermal_system.solar_collector_node import FlatPlateCollectorCurve
from hisim.subcomponents.emitters import EmitterDesign

pytestmark = pytest.mark.base


class Examples:
    """One valid instance of each subcomponent the tests ask."""

    @staticmethod
    def curve() -> CombustionEfficiencyCurve:
        """Return the curve of a current condensing gas boiler."""
        return CombustionEfficiencyCurve(
            efficiency_at_full_load=0.877, efficiency_at_part_load=0.978, condensing_gain_per_kelvin=0.0030
        )

    @classmethod
    def burner(cls) -> BurnerModulation:
        """Return a 2-20 kW burner on that curve."""
        return BurnerModulation(minimal_power_in_watt=2000.0, maximal_power_in_watt=20000.0, efficiency_curve=cls.curve())

    @staticmethod
    def pellet_times() -> BurnerTimes:
        """Return a pellet burner's times: 1800 s of minimum firing time and 900 s of minimum pause."""
        return BurnerTimes.of_fuel(energy_carrier=lt.LoadTypes.PELLETS)

    @staticmethod
    def emitter() -> EmitterDesign:
        """Return floor heating at 35/28 °C."""
        return EmitterDesign(
            maximal_supply_temperature_in_celsius=35.0, maximal_return_temperature_in_celsius=28.0, exponent=1.1
        )


class TestCombustionEfficiencyCurve:
    """The curve is possible everywhere, not only at its two test points."""

    @pytest.mark.parametrize(
        ("full_load", "part_load", "gain", "message"),
        [
            (0.0, 0.9, 0.0, "must stay above 0"),
            (-0.5, 0.9, 0.0, "must stay above 0"),
            (math.nan, 0.9, 0.0, "must stay above 0"),
            (math.inf, 0.9, 0.0, "must stay above 0"),
            (0.9, 0.0, 0.0, "must stay above 0"),
            (0.9, math.nan, 0.0, "must stay above 0"),
            (0.9, 0.95, -0.001, "condensing_gain_per_kelvin must be finite and at least 0"),
            (0.9, 0.95, math.nan, "condensing_gain_per_kelvin must be finite and at least 0"),
            (0.9, 0.95, math.inf, "condensing_gain_per_kelvin must be finite and at least 0"),
            # each value is plausible alone, but the curve gives -1.1 at 30 % load on a 60 °C return
            (0.9, 0.4, 0.05, r"efficiency is -1\.\d+ at a load ratio of 0.3 on a 60.0 °C return"),
            # and here 1.5 at full load on a 30 °C return
            (0.9, 0.95, 0.02, r"efficiency is 1\.\d+ at a load ratio of 1.0 on a 30.0 °C return"),
            # an efficiency in percent
            (90.0, 95.0, 0.0, "at most 1.2"),
        ],
    )
    def test_a_curve_with_an_impossible_efficiency_is_refused(
        self, full_load: float, part_load: float, gain: float, message: str
    ) -> None:
        """Catches a curve that burns a negative amount of fuel, or makes more heat than any fuel holds."""
        with pytest.raises(ValueError, match=message):
            CombustionEfficiencyCurve(
                efficiency_at_full_load=full_load, efficiency_at_part_load=part_load, condensing_gain_per_kelvin=gain
            )

    def test_the_corners_are_the_two_test_points_and_the_two_beside_them(self) -> None:
        """Catches a corner left out of the check: 0.978 less 30 K of gain is 0.888, 0.877 plus 30 K of it is 0.967."""
        assert Examples.curve().corner_efficiencies() == pytest.approx(
            {(0.3, 30.0): 0.978, (0.3, 60.0): 0.888, (1.0, 30.0): 0.967, (1.0, 60.0): 0.877}, rel=1e-12
        )

    @pytest.mark.parametrize("factor", [0.0, -1.0, math.nan, math.inf])
    def test_a_curve_is_not_scaled_by_an_impossible_factor(self, factor: float) -> None:
        """Catches an error that blames the scaled curve's efficiency for a wrong factor."""
        with pytest.raises(ValueError, match="scaled needs a finite factor above 0"):
            Examples.curve().scaled(factor=factor)


class TestBurnerModulation:
    """The burner's power band is ``0 <= minimal <= maximal`` with a maximal power above 0."""

    @pytest.mark.parametrize(
        ("minimal_power_in_watt", "maximal_power_in_watt", "message"),
        [
            (-1.0, 10000.0, "minimal_power_in_watt must lie from 0 W"),
            (math.nan, 10000.0, "minimal_power_in_watt must lie from 0 W"),
            (math.inf, 10000.0, "minimal_power_in_watt must lie from 0 W"),
            (12000.0, 10000.0, "minimal_power_in_watt must lie from 0 W"),
            (0.0, 0.0, "finite power above 0 W"),
            (0.0, -5000.0, "finite power above 0 W"),
            (0.0, math.nan, "finite power above 0 W"),
            (0.0, math.inf, "finite power above 0 W"),
        ],
    )
    def test_an_impossible_power_band_is_refused(
        self, minimal_power_in_watt: float, maximal_power_in_watt: float, message: str
    ) -> None:
        """Catches a burner without power, with a negative one, or with a band turned upside down."""
        with pytest.raises(ValueError, match=message):
            BurnerModulation(
                minimal_power_in_watt=minimal_power_in_watt,
                maximal_power_in_watt=maximal_power_in_watt,
                efficiency_curve=Examples.curve(),
            )

    @pytest.mark.parametrize("ratio", [0.0, -1.1, math.nan, math.inf])
    def test_an_impossible_basis_ratio_is_refused(self, ratio: float) -> None:
        """Catches an error that blames the power or the curve for a wrong ratio of the two calorific bases."""
        with pytest.raises(ValueError, match="needs a finite reported_over_curve_basis above 0"):
            BurnerModulation.on_reported_basis(
                minimal_power_in_watt=2000.0,
                maximal_power_in_watt=20000.0,
                curve_on_curve_basis=Examples.curve(),
                reported_over_curve_basis=ratio,
            )


class TestBurnerTimes:
    """The minimum times are finite, and a burner keeps them from plain values."""

    @pytest.mark.parametrize("name", ["minimum_firing_time_in_seconds", "minimum_pause_in_seconds"])
    @pytest.mark.parametrize("time_in_seconds", [-1.0, math.nan, math.inf, True])
    def test_an_impossible_minimum_time_is_refused(self, name: str, time_in_seconds: float) -> None:
        """Catches a burner that would never go out, or never light again, or a switch taken for 1 s."""
        times = {"minimum_firing_time_in_seconds": 0.0, "minimum_pause_in_seconds": 0.0, name: time_in_seconds}
        with pytest.raises(ValueError, match=f"{name} must be finite and at least 0 s"):
            BurnerTimes(**times, pause_holds_back_hot_water=True)

    @pytest.mark.parametrize("seconds_per_timestep", [0.0, -900.0, math.nan, math.inf])
    def test_an_impossible_step_length_is_refused_when_the_boiler_asks_for_its_warnings(self, seconds_per_timestep: float) -> None:
        """Catches a NaN step that passes as one without a short minimum time: no warning, and no error either."""
        with pytest.raises(ValueError, match="step length must be finite and above 0 s"):
            Examples.pellet_times().times_shorter_than_a_step(seconds_per_timestep=seconds_per_timestep)

    @pytest.mark.parametrize(
        ("asked_to_burn", "was_lit", "time_in_state_in_seconds", "expected"),
        [
            (False, True, 900.0, True),  # lit for less than 1800 s: burns on although asked to stop
            (False, True, 1800.0, False),  # lit long enough: stops when asked
            (True, False, 0.0, False),  # out for less than 900 s: stays out although asked to burn
            (True, False, 900.0, True),  # out long enough: lights when asked
        ],
    )
    def test_a_burner_keeps_its_minimum_firing_time_and_pause(
        self, asked_to_burn: bool, was_lit: bool, time_in_state_in_seconds: float, expected: bool
    ) -> None:
        """Catches a held burner that follows its controller, or one held longer than its minimum time."""
        is_lit = Examples.pellet_times().burner_is_lit(
            committed=BurnerState(is_lit=was_lit, seconds_in_state=time_in_state_in_seconds),
            asked_to_burn=asked_to_burn,
            asked_for_hot_water=False,
            seconds_per_timestep=900.0,
        )
        assert is_lit is expected


class TestFlatPlateCollectorCurve:
    """The collector's optical efficiency lies in (0, 1] and its losses are finite."""

    @pytest.mark.parametrize(
        ("eta_0", "a_1", "a_2", "message"),
        [
            (0.0, 3.2, 0.015, "eta_0 must be above 0 and at most 1"),
            (-0.1, 3.2, 0.015, "eta_0 must be above 0 and at most 1"),
            (1.01, 3.2, 0.015, "eta_0 must be above 0 and at most 1"),
            (math.nan, 3.2, 0.015, "eta_0 must be above 0 and at most 1"),
            (0.78, 0.0, 0.015, "a_1_in_watt_per_m2_per_kelvin must be finite and above 0"),
            (0.78, -1.0, 0.015, "a_1_in_watt_per_m2_per_kelvin must be finite and above 0"),
            (0.78, math.nan, 0.015, "a_1_in_watt_per_m2_per_kelvin must be finite and above 0"),
            (0.78, math.inf, 0.015, "a_1_in_watt_per_m2_per_kelvin must be finite and above 0"),
            (0.78, 3.2, -0.001, "a_2_in_watt_per_m2_per_kelvin_squared must be finite and at least 0"),
            (0.78, 3.2, math.nan, "a_2_in_watt_per_m2_per_kelvin_squared must be finite and at least 0"),
            (0.78, 3.2, math.inf, "a_2_in_watt_per_m2_per_kelvin_squared must be finite and at least 0"),
        ],
    )
    def test_an_impossible_collector_is_refused(self, eta_0: float, a_1: float, a_2: float, message: str) -> None:
        """Catches a collector that gives more heat than sun, or gains heat from colder air."""
        with pytest.raises(ValueError, match=message):
            FlatPlateCollectorCurve(
                eta_0=eta_0, a_1_in_watt_per_m2_per_kelvin=a_1, a_2_in_watt_per_m2_per_kelvin_squared=a_2
            )

    def test_the_best_collector_the_range_allows_is_built(self) -> None:
        """Catches a check that refuses the ends of the range: all 500 W/m² less 3.2 W/(m² K) over 10 K are 468 W/m²."""
        curve = FlatPlateCollectorCurve(
            eta_0=1.0, a_1_in_watt_per_m2_per_kelvin=3.2, a_2_in_watt_per_m2_per_kelvin_squared=0.0
        )
        assert curve.heat_in_watt_per_m2(
            inlet_temperature_in_celsius=30.0,
            inlet_to_mean_temperature_difference_in_kelvin=0.0,
            ambient_temperature_in_celsius=20.0,
            irradiance_in_watt_per_m2=500.0,
        ) == pytest.approx(468.0, rel=1e-12)


@pytest.mark.parametrize(
    ("call", "arguments"),
    [
        (CombustionEfficiencyCurve, (0.877, 0.978, 0.0030)),
        (Examples.curve().efficiency_at, (0.5, 40.0)),
        (Examples.curve().scaled, (0.9,)),
        (BurnerModulation, (2000.0, 20000.0, Examples.curve())),
        (Examples.burner().commanded_power_in_watt, (0.5,)),
        (Examples.burner().efficiency_at, (10000.0, 40.0)),
        (Examples.burner().heat_power_in_watt, (10000.0, 40.0)),
        (BurnerTimes, (1800.0, 900.0, True)),
        (BurnerTimes.of_fuel, (lt.LoadTypes.PELLETS,)),
        (BurnerTimes.resolved, (lt.LoadTypes.PELLETS,)),
        (BurnerTimes.whole_steps, (1800.0, 900.0)),
        (BurnerTimes.whole_steps_in_seconds, (1800.0, 900.0)),
        (Examples.pellet_times().times_shorter_than_a_step, (900.0,)),
        (Examples.pellet_times().limits_at_step_length, (900.0,)),
        (Examples.pellet_times().burner_is_lit, (BurnerState(is_lit=False, seconds_in_state=900.0), True, False, 900.0)),
        (StandardizedSeasonalCop.flow_temperature_in_celsius, (ScopApplication.W35, 2.0)),
        (StandardizedSeasonalCop.part_load_ratio, (2.0,)),
        (StandardizedSeasonalCop.mean_outlet_temperature_in_celsius, (ScopApplication.W35,)),
        (StandardizedSeasonalCop.cycling_cop, (4.0, 0.5, 0.9)),
        (ScopCalibration, (1.1, 0.9)),
        (ScopCalibration.uncalibrated().factor, (35.0,)),
        (ScopCalibration.uncalibrated().cop_while_the_tank_warms, (HeatSourceType.AIR, 2.0, 40.0, 50.0, 5.0, 60.0)),
        (FlatPlateCollectorCurve, (0.78, 3.2, 0.015)),
        (EmitterDesign, (35.0, 28.0, 1.1)),
        (EmitterDesign.exponent_of, (lt.HeatDistributionSystemType.RADIATOR,)),
        (EmitterDesign.at, (lt.HeatDistributionSystemType.RADIATOR, 55.0, 45.0)),
        (EmitterDesign.for_type_and_class, (lt.HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL)),
        (Examples.emitter().log_mean_excess_in_kelvin, (20.0,)),
        (Examples.emitter().rating_for_room_in_watt, (7000.0, 20.0, 22.0)),
    ],
    ids=lambda value: getattr(value, "__qualname__", ""),
)
def test_values_are_taken_by_name_only(call: Callable[..., Any], arguments: Tuple[Any, ...]) -> None:
    """Catches a call that takes its values by position, where 1800 s of fire and 900 s of pause can be swapped unnoticed.

    Every tuple holds all the values the call needs, in the order they are declared, so the call would succeed if it
    took them by position.
    """
    with pytest.raises(TypeError, match="positional argument"):
        call(*arguments)
