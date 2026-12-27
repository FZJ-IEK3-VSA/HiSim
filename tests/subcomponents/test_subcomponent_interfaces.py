"""Interface compliance tests for the tagged subcomponents (bead hisim-repo-cleanup-o6a.33).

Verifies ``system_docs/component_design_principles.md`` section C (Interface) across the boiler burner
subcomponents (:class:`CombustionEfficiencyCurve`, :class:`BurnerModulation`, :class:`BurnerTimes`), the
heat-pump seasonal COP subcomponents (:class:`StandardizedSeasonalCop`, :class:`ScopCalibration`), the solar
collector curve (:class:`FlatPlateCollectorCurve`), and the shared emitter design (:class:`EmitterDesign`):
keyword-only plain-value arguments with units, ``__post_init__`` validation, immutable frozen dataclasses,
and classmethod factories.
"""

import dataclasses
import inspect
import math
from types import MappingProxyType
from typing import Any, Callable, Dict

import pytest

from hisim import loadtypes as lt
from hisim.components.generic_boiler_burner import BurnerModulation, BurnerTimes, CombustionEfficiencyCurve
from hisim.components.more_advanced_heat_pump.seasonal_cop import (
    ScopApplication,
    ScopCalibration,
    StandardizedSeasonalCop,
)
from hisim.components.solar_collector_node import FlatPlateCollectorCurve
from hisim.subcomponents.emitters import EmitterDesign

pytestmark = pytest.mark.base


def _non_self_parameters(func: Callable[..., Any]) -> Dict[str, inspect.Parameter]:
    """Return every parameter of a method except ``self`` or ``cls``."""
    return {
        name: param
        for name, param in inspect.signature(func).parameters.items()
        if name not in ("self", "cls")
    }


class TestCombustionEfficiencyCurveInterface:
    """``CombustionEfficiencyCurve`` validates its fields on build and requires keyword-only arguments."""

    @pytest.mark.parametrize(
        ("full_load", "part_load", "gain"),
        [
            (0.0, 0.9, 0.0),
            (-0.5, 0.9, 0.0),
            (math.nan, 0.9, 0.0),
            (math.inf, 0.9, 0.0),
            (0.9, 0.0, 0.0),
            (0.9, -0.1, 0.0),
            (0.9, math.nan, 0.0),
            (0.9, 0.95, -0.001),
            (0.9, 0.95, math.nan),
            (0.9, 0.95, math.inf),
        ],
    )
    def test_post_init_refuses_invalid_curve_parameters(self, full_load: float, part_load: float, gain: float) -> None:
        """Catches unphysical or non-finite curve efficiencies or negative condensing gain passing construction."""
        with pytest.raises(ValueError):
            CombustionEfficiencyCurve(
                efficiency_at_full_load=full_load,
                efficiency_at_part_load=part_load,
                condensing_gain_per_kelvin=gain,
            )

    def test_efficiency_at_and_scaled_are_keyword_only(self) -> None:
        """Catches positional arguments returning to CombustionEfficiencyCurve.efficiency_at or scaled."""
        for method in (CombustionEfficiencyCurve.efficiency_at, CombustionEfficiencyCurve.scaled):
            params = _non_self_parameters(method)
            assert params and all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in params.values())

    @pytest.mark.parametrize("factor", [0.0, -1.0, math.nan, math.inf])
    def test_scaled_refuses_non_positive_or_non_finite_factor(self, factor: float) -> None:
        """Catches CombustionEfficiencyCurve.scaled accepting a zero, negative or non-finite scaling factor."""
        curve = CombustionEfficiencyCurve(efficiency_at_full_load=0.9, efficiency_at_part_load=0.95)
        with pytest.raises(ValueError, match="factor"):
            curve.scaled(factor=factor)


class TestBurnerModulationInterface:
    """``BurnerModulation`` validates its power band on build and requires keyword-only method arguments."""

    @pytest.mark.parametrize(
        ("minimal_w", "maximal_w"),
        [
            (-1.0, 10000.0),
            (math.nan, 10000.0),
            (math.inf, 10000.0),
            (0.0, 0.0),
            (0.0, -5000.0),
            (0.0, math.nan),
            (0.0, math.inf),
            (12000.0, 10000.0),
        ],
    )
    def test_post_init_refuses_invalid_power_band(self, minimal_w: float, maximal_w: float) -> None:
        """Catches a negative minimal power, non-positive maximal power, or inverted power band passing construction."""
        curve = CombustionEfficiencyCurve(efficiency_at_full_load=0.9, efficiency_at_part_load=0.95)
        with pytest.raises(ValueError):
            BurnerModulation(
                minimal_power_in_watt=minimal_w,
                maximal_power_in_watt=maximal_w,
                efficiency_curve=curve,
            )

    @pytest.mark.parametrize("ratio", [0.0, -1.1, math.nan, math.inf])
    def test_on_reported_basis_refuses_invalid_basis_ratio(self, ratio: float) -> None:
        """Catches BurnerModulation.on_reported_basis accepting a non-positive or non-finite basis conversion ratio."""
        curve = CombustionEfficiencyCurve(efficiency_at_full_load=0.9, efficiency_at_part_load=0.95)
        with pytest.raises(ValueError, match="reported_over_curve_basis"):
            BurnerModulation.on_reported_basis(
                minimal_power_in_watt=2000.0,
                maximal_power_in_watt=20000.0,
                curve_on_curve_basis=curve,
                reported_over_curve_basis=ratio,
            )

    def test_modulation_methods_are_keyword_only(self) -> None:
        """Catches positional arguments returning to BurnerModulation methods."""
        for method in (
            BurnerModulation.commanded_power_in_watt,
            BurnerModulation.efficiency_at,
            BurnerModulation.heat_power_in_watt,
            BurnerModulation.part_load_power_in_watt,
            BurnerModulation.run_time_fraction_in_step,
            BurnerModulation.fuel_power_for_heat_in_watt,
            BurnerModulation.fired_on_distribution_flow_to_setpoint,
        ):
            params = _non_self_parameters(method)
            assert params and all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in params.values())


class TestBurnerTimesInterface:
    """``BurnerTimes`` validates its minimum times on build and takes plain keyword-only values with units."""

    @pytest.mark.parametrize(
        ("firing_s", "pause_s"),
        [(-1.0, 0.0), (math.nan, 0.0), (math.inf, 0.0), (0.0, -1.0), (0.0, math.nan), (0.0, math.inf)],
    )
    def test_post_init_refuses_negative_or_non_finite_times(self, firing_s: float, pause_s: float) -> None:
        """Catches negative or non-finite minimum firing or pause times passing construction."""
        with pytest.raises(ValueError):
            BurnerTimes(minimum_firing_time_in_seconds=firing_s, minimum_pause_in_seconds=pause_s)

    def test_step_helpers_and_burner_is_lit_are_keyword_only_with_plain_values(self) -> None:
        """Catches positional arguments or a BurnerState object returning to BurnerTimes methods."""
        for method in (
            BurnerTimes.whole_steps,
            BurnerTimes.whole_steps_in_seconds,
            BurnerTimes.times_shorter_than_a_step,
            BurnerTimes.burner_is_lit,
        ):
            params = _non_self_parameters(method)
            assert params and all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in params.values())
        assert list(_non_self_parameters(BurnerTimes.burner_is_lit)) == [
            "asked_to_burn",
            "was_lit",
            "time_in_state_in_seconds",
            "seconds_per_timestep",
        ]

    @pytest.mark.parametrize(
        ("duration_s", "step_s"),
        [(-60.0, 900.0), (math.nan, 900.0), (math.inf, 900.0), (900.0, 0.0), (900.0, -60.0), (900.0, math.nan)],
    )
    def test_whole_steps_refuses_invalid_durations_or_timestep(self, duration_s: float, step_s: float) -> None:
        """Catches negative duration or non-positive step length silently producing bogus whole steps."""
        with pytest.raises(ValueError):
            BurnerTimes.whole_steps(duration_in_seconds=duration_s, seconds_per_timestep=step_s)

    def test_burner_is_lit_enforces_minimum_firing_and_pause_from_plain_values(self) -> None:
        """Catches BurnerTimes.burner_is_lit breaking minimum firing or pause enforcement after taking plain values."""
        times = BurnerTimes.of_fuel(lt.LoadTypes.PELLETS)
        # Lit for 900 s (< 1800 s min firing time): stays lit even when asked to stop
        assert times.burner_is_lit(
            asked_to_burn=False, was_lit=True, time_in_state_in_seconds=900.0, seconds_per_timestep=900.0
        )
        # Lit for 1800 s: stops when asked
        assert not times.burner_is_lit(
            asked_to_burn=False, was_lit=True, time_in_state_in_seconds=1800.0, seconds_per_timestep=900.0
        )
        # Out for 0 s (< 900 s min pause): stays out even when asked to burn
        assert not times.burner_is_lit(
            asked_to_burn=True, was_lit=False, time_in_state_in_seconds=0.0, seconds_per_timestep=900.0
        )
        # Out for 900 s: lights when asked
        assert times.burner_is_lit(
            asked_to_burn=True, was_lit=False, time_in_state_in_seconds=900.0, seconds_per_timestep=900.0
        )


class TestSeasonalCopAndScopCalibrationInterface:
    """``StandardizedSeasonalCop`` and ``ScopCalibration`` enforce immutability, validation, and keyword-only units."""

    def test_scop_calibration_is_frozen_dataclass_with_immutable_mapping(self) -> None:
        """Catches ScopCalibration reverting to a mutable class or exposing a mutable factors dict."""
        assert dataclasses.is_dataclass(ScopCalibration)
        calibration = ScopCalibration.from_factors(factors={ScopApplication.W35: 1.05, ScopApplication.W55: 0.95})
        assert isinstance(calibration.factors, MappingProxyType)
        with pytest.raises(TypeError):
            calibration.factors[ScopApplication.W35] = 2.0  # type: ignore[index]  # verifying read-only proxy
        with pytest.raises(dataclasses.FrozenInstanceError):
            calibration.factors = MappingProxyType({})  # type: ignore[misc]  # verifying frozen dataclass

    def test_scop_calibration_uncalibrated_factory_returns_unit_factor(self) -> None:
        """Catches ScopCalibration.uncalibrated returning non-empty factors or a factor different from 1."""
        calibration = ScopCalibration.uncalibrated()
        assert isinstance(calibration.factors, MappingProxyType)
        assert not calibration.factors
        assert calibration.factor(outlet_temperature_in_celsius=35.0) == 1.0

    @pytest.mark.parametrize("bad_factor", [0.0, -0.5, math.nan, math.inf])
    def test_scop_calibration_post_init_refuses_invalid_factors(self, bad_factor: float) -> None:
        """Catches ScopCalibration accepting a non-positive or non-finite calibration factor."""
        with pytest.raises(ValueError, match="W55"):
            ScopCalibration.from_factors(factors={ScopApplication.W55: bad_factor})

    def test_scop_calibration_post_init_refuses_non_application_key(self) -> None:
        """Catches ScopCalibration accepting a string or arbitrary key instead of ScopApplication."""
        with pytest.raises(ValueError, match="ScopApplication"):
            ScopCalibration.from_factors(factors={"W55": 1.0})  # type: ignore[dict-item]  # verifying runtime guard

    def test_seasonal_cop_and_calibration_methods_are_keyword_only_with_units(self) -> None:
        """Catches positional or unit-less arguments returning to StandardizedSeasonalCop or ScopCalibration."""
        for method in (
            StandardizedSeasonalCop.flow_temperature_in_celsius,
            StandardizedSeasonalCop.part_load_ratio,
            StandardizedSeasonalCop.mean_outlet_temperature_in_celsius,
            StandardizedSeasonalCop.cycling_cop,
            StandardizedSeasonalCop.of,
            ScopCalibration.from_factors,
            ScopCalibration.of,
            ScopCalibration.factor,
            ScopCalibration.apply,
        ):
            params = _non_self_parameters(method)
            assert params and all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in params.values())


class TestFlatPlateCollectorCurveInterface:
    """``FlatPlateCollectorCurve`` validates its optical and heat-loss parameters on keyword-only build."""

    @pytest.mark.parametrize(
        ("eta_0", "a_1", "a_2"),
        [
            (0.0, 3.2, 0.015),
            (-0.1, 3.2, 0.015),
            (1.01, 3.2, 0.015),
            (math.nan, 3.2, 0.015),
            (0.78, 0.0, 0.015),
            (0.78, -1.0, 0.015),
            (0.78, math.nan, 0.015),
            (0.78, math.inf, 0.015),
            (0.78, 3.2, -0.001),
            (0.78, 3.2, math.nan),
            (0.78, 3.2, math.inf),
        ],
    )
    def test_post_init_refuses_invalid_collector_curve_parameters(
        self, eta_0: float, a_1: float, a_2: float
    ) -> None:
        """Catches unphysical or non-finite optical efficiency or heat-loss coefficients passing construction."""
        with pytest.raises(ValueError):
            FlatPlateCollectorCurve(
                eta_0=eta_0,
                a_1_in_watt_per_m2_per_kelvin=a_1,
                a_2_in_watt_per_m2_per_kelvin_squared=a_2,
            )

    def test_constructor_and_methods_are_keyword_only(self) -> None:
        """Catches positional construction or positional method calls returning to FlatPlateCollectorCurve."""
        for callable_obj in (
            FlatPlateCollectorCurve,
            FlatPlateCollectorCurve.heat_in_watt_per_m2,
            FlatPlateCollectorCurve.lift_at_mass_flow_in_kelvin,
            FlatPlateCollectorCurve.stagnation_temperature_in_celsius,
        ):
            params = _non_self_parameters(callable_obj)
            assert params and all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in params.values())


class TestEmitterDesignInterface:
    """``EmitterDesign`` validates its fields on build and exposes classmethod factories and keyword-only methods."""

    @pytest.mark.parametrize(
        ("supply_c", "return_c", "exponent"),
        [
            (math.nan, 28.0, 1.1),
            (35.0, math.nan, 1.1),
            (math.inf, 28.0, 1.1),
            (35.0, 35.0, 1.1),
            (28.0, 35.0, 1.1),
            (35.0, 28.0, 0.0),
            (35.0, 28.0, -1.1),
            (35.0, 28.0, math.nan),
            (35.0, 28.0, math.inf),
        ],
    )
    def test_post_init_refuses_invalid_design_point(self, supply_c: float, return_c: float, exponent: float) -> None:
        """Catches non-finite temperatures, return >= supply, or non-positive exponent passing construction."""
        with pytest.raises(ValueError):
            EmitterDesign(
                maximal_supply_temperature_in_celsius=supply_c,
                maximal_return_temperature_in_celsius=return_c,
                exponent=exponent,
            )

    def test_at_and_for_type_and_class_are_classmethods(self) -> None:
        """Catches EmitterDesign.at or for_type_and_class reverting to @staticmethod instead of @classmethod."""
        assert isinstance(EmitterDesign.__dict__["at"], classmethod)
        assert isinstance(EmitterDesign.__dict__["for_type_and_class"], classmethod)
        assert getattr(EmitterDesign.at, "__self__", None) is EmitterDesign
        assert getattr(EmitterDesign.for_type_and_class, "__self__", None) is EmitterDesign

    def test_methods_and_at_temperatures_are_keyword_only(self) -> None:
        """Catches positional temperature arguments returning to EmitterDesign.at or log_mean_excess_in_kelvin."""
        at_params = _non_self_parameters(EmitterDesign.at)
        assert at_params["maximal_supply_temperature_in_celsius"].kind is inspect.Parameter.KEYWORD_ONLY
        assert at_params["maximal_return_temperature_in_celsius"].kind is inspect.Parameter.KEYWORD_ONLY
        for method in (EmitterDesign.log_mean_excess_in_kelvin, EmitterDesign.rating_for_room_in_watt):
            params = _non_self_parameters(method)
            assert params and all(param.kind is inspect.Parameter.KEYWORD_ONLY for param in params.values())
