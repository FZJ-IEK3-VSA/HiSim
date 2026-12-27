"""ISO 13790 thermal mass derivation from per-element kappa values and explicit verification-style building assembly.

Verifies the pure ISO 13790 formulas ``C_m = sum(kappa_j * A_j)``, ``A_m = C_m^2 / sum(A_j * kappa_j^2)`` and
``A_tot = sum(A_j)`` (EN ISO 13790:2008 12.3.1.1 Eq. 68, 12.2.2 Eq. 66, 7.2.2.2), element aggregation, input validation
and edge cases, and end-to-end wiring of an explicit box-cell building (matching the worked geometry and areal heat
capacities of ASHRAE 140 Case 600 and Case 900) through ``BuildingDescription``, ``BuildingConfig.for_description``,
``BuildingModelParameters`` and ``Building``.
"""

import dataclasses
import math
from typing import Any, Mapping, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.building import (
    Building,
    BuildingConfig,
    BuildingModelParameters,
    ElementDescription,
    ExplicitBuildingElements,
    Iso13790ThermalMass,
    OpaqueElementDescription,
    OpaqueElementWithHeatCapacity,
    SkyFacingSurfaceDescription,
    WindowDescription,
    ZoneSurfaceHeatCapacity,
    aggregate_opaque_elements,
    derive_iso_13790_thermal_mass,
)
from hisim.simulationparameters import SimulationParameters

#: Worked geometry and areal heat capacities of a lightweight 8 m x 6 m x 2.7 m test cell (ASHRAE 140 Case 600 geometry).
CASE_600_WALL_KAPPA_IN_JOULE_PER_M2_PER_KELVIN = 9_576.0
CASE_600_ROOF_KAPPA_IN_JOULE_PER_M2_PER_KELVIN = 7_980.0
CASE_600_FLOOR_KAPPA_IN_JOULE_PER_M2_PER_KELVIN = 19_500.0
#: Heavyweight cell areal heat capacities (Case 900 with half-thickness cap and without half-thickness cap).
CASE_900_WALL_KAPPA_HALF_THICKNESS_IN_JOULE_PER_M2_PER_KELVIN = 119_350.0
CASE_900_WALL_KAPPA_FULL_LAYER_IN_JOULE_PER_M2_PER_KELVIN = 140_000.0
CASE_900_FLOOR_KAPPA_IN_JOULE_PER_M2_PER_KELVIN = 112_000.0


def _case_600_box_elements(
    *,
    wall_u_in_watt_per_m2_per_kelvin: float = 0.5,
    roof_u_in_watt_per_m2_per_kelvin: float = 0.3,
    floor_u_in_watt_per_m2_per_kelvin: float = 0.04,
    window_u_in_watt_per_m2_per_kelvin: float = 2.1,
    infiltration_ach: float = 0.5,
) -> ExplicitBuildingElements:
    """Return an explicit 8 m x 6 m x 2.7 m box building with Case 600 geometry, kappa values and illustrative U-values."""
    wall_kappa = CASE_600_WALL_KAPPA_IN_JOULE_PER_M2_PER_KELVIN
    roof_kappa = CASE_600_ROOF_KAPPA_IN_JOULE_PER_M2_PER_KELVIN
    floor_kappa = CASE_600_FLOOR_KAPPA_IN_JOULE_PER_M2_PER_KELVIN
    walls = (
        OpaqueElementWithHeatCapacity(
            area_in_m2=21.6,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            internal_heat_capacity_in_joule_per_m2_per_kelvin=wall_kappa,
        ),
        OpaqueElementWithHeatCapacity(
            area_in_m2=9.6,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            internal_heat_capacity_in_joule_per_m2_per_kelvin=wall_kappa,
        ),
        OpaqueElementWithHeatCapacity(
            area_in_m2=16.2,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            internal_heat_capacity_in_joule_per_m2_per_kelvin=wall_kappa,
        ),
        OpaqueElementWithHeatCapacity(
            area_in_m2=16.2,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            internal_heat_capacity_in_joule_per_m2_per_kelvin=wall_kappa,
        ),
    )
    sky_surfaces = (
        SkyFacingSurfaceDescription(
            area_in_m2=21.6,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            tilt_angle_in_degrees=90.0,
            azimuth_angle_in_degrees=0.0,
            external_shading_reduction_factor=1.0,
            sky_view_reduction_factor=1.0,
            solar_absorptance=0.6,
        ),
        SkyFacingSurfaceDescription(
            area_in_m2=9.6,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            tilt_angle_in_degrees=90.0,
            azimuth_angle_in_degrees=180.0,
            external_shading_reduction_factor=1.0,
            sky_view_reduction_factor=1.0,
            solar_absorptance=0.6,
        ),
        SkyFacingSurfaceDescription(
            area_in_m2=16.2,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            tilt_angle_in_degrees=90.0,
            azimuth_angle_in_degrees=90.0,
            external_shading_reduction_factor=1.0,
            sky_view_reduction_factor=1.0,
            solar_absorptance=0.6,
        ),
        SkyFacingSurfaceDescription(
            area_in_m2=16.2,
            u_value_in_watt_per_m2_per_kelvin=wall_u_in_watt_per_m2_per_kelvin,
            tilt_angle_in_degrees=90.0,
            azimuth_angle_in_degrees=270.0,
            external_shading_reduction_factor=1.0,
            sky_view_reduction_factor=1.0,
            solar_absorptance=0.6,
        ),
        SkyFacingSurfaceDescription(
            area_in_m2=48.0,
            u_value_in_watt_per_m2_per_kelvin=roof_u_in_watt_per_m2_per_kelvin,
            tilt_angle_in_degrees=0.0,
            azimuth_angle_in_degrees=None,
            external_shading_reduction_factor=1.0,
            sky_view_reduction_factor=1.0,
            solar_absorptance=0.6,
        ),
    )
    south_windows = (
        WindowDescription(
            area_in_m2=6.0,
            tilt_angle_in_degrees=90.0,
            azimuth_angle_in_degrees=180.0,
            frame_area_fraction_reduction_factor=0.0,
            glass_solar_transmittance=0.769,
            nonperpendicular_reduction_factor=0.871,
            external_shading_vertical_reduction_factor=1.0,
        ),
        WindowDescription(
            area_in_m2=6.0,
            tilt_angle_in_degrees=90.0,
            azimuth_angle_in_degrees=180.0,
            frame_area_fraction_reduction_factor=0.0,
            glass_solar_transmittance=0.769,
            nonperpendicular_reduction_factor=0.871,
            external_shading_vertical_reduction_factor=1.0,
        ),
    )
    return ExplicitBuildingElements(
        source="Explicit 8m x 6m x 2.7m test cell with ISO 13790 kappa derivation",
        conditioned_floor_area_in_m2=48.0,
        conditioned_air_volume_in_m3=129.6,
        floors=(
            OpaqueElementWithHeatCapacity(
                area_in_m2=48.0,
                u_value_in_watt_per_m2_per_kelvin=floor_u_in_watt_per_m2_per_kelvin,
                internal_heat_capacity_in_joule_per_m2_per_kelvin=floor_kappa,
            ),
        ),
        walls=walls,
        roofs=(
            OpaqueElementWithHeatCapacity(
                area_in_m2=48.0,
                u_value_in_watt_per_m2_per_kelvin=roof_u_in_watt_per_m2_per_kelvin,
                internal_heat_capacity_in_joule_per_m2_per_kelvin=roof_kappa,
            ),
        ),
        window=ElementDescription(area_in_m2=12.0, u_value_in_watt_per_m2_per_kelvin=window_u_in_watt_per_m2_per_kelvin),
        door=ElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.0),
        solar_windows=south_windows,
        sky_facing_surfaces=sky_surfaces,
        infiltration_air_change_rate_per_hour=infiltration_ach,
    )


@pytest.mark.base
class TestValidationOfValueObjects:
    """Every thermal-mass value object refuses wrong types, non-finite values and out-of-range numbers by name."""

    @pytest.mark.parametrize(
        ("field_name", "value", "error"),
        [
            ("area_in_m2", -0.1, ValueError),
            ("area_in_m2", math.nan, ValueError),
            ("area_in_m2", math.inf, ValueError),
            ("area_in_m2", True, TypeError),
            ("area_in_m2", "10", TypeError),
            ("internal_heat_capacity_in_joule_per_m2_per_kelvin", -1.0, ValueError),
            ("internal_heat_capacity_in_joule_per_m2_per_kelvin", None, TypeError),
        ],
    )
    def test_zone_surface_refuses_invalid_values(self, field_name: str, value: Any, error: type) -> None:
        """Fails if an invalid area or kappa passes validation on ZoneSurfaceHeatCapacity."""
        valid = ZoneSurfaceHeatCapacity(area_in_m2=10.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=5_000.0)
        with pytest.raises(error, match=rf"ZoneSurfaceHeatCapacity\.{field_name} must be"):
            dataclasses.replace(valid, **{field_name: value})

    @pytest.mark.parametrize(
        ("field_name", "value", "error"),
        [
            ("area_in_m2", -1.0, ValueError),
            ("u_value_in_watt_per_m2_per_kelvin", -0.01, ValueError),
            ("internal_heat_capacity_in_joule_per_m2_per_kelvin", -10.0, ValueError),
            ("adjustment_factor", -0.1, ValueError),
            ("adjustment_factor", 1.01, ValueError),
            ("adjustment_factor", False, TypeError),
        ],
    )
    def test_opaque_element_with_heat_capacity_refuses_invalid_values(self, field_name: str, value: Any, error: type) -> None:
        """Fails if an invalid area, U-value, kappa or adjustment factor passes validation on OpaqueElementWithHeatCapacity."""
        valid = OpaqueElementWithHeatCapacity(
            area_in_m2=20.0,
            u_value_in_watt_per_m2_per_kelvin=0.5,
            internal_heat_capacity_in_joule_per_m2_per_kelvin=10_000.0,
        )
        with pytest.raises(error, match=rf"OpaqueElementWithHeatCapacity\.{field_name} must be"):
            dataclasses.replace(valid, **{field_name: value})

    def test_integers_are_stored_as_floats_and_default_adjustment_factor_is_one(self) -> None:
        """Fails if integer inputs are not normalized to float or the default adjustment factor differs from 1.0."""
        element = OpaqueElementWithHeatCapacity(
            area_in_m2=10, u_value_in_watt_per_m2_per_kelvin=1, internal_heat_capacity_in_joule_per_m2_per_kelvin=5000
        )
        assert element.adjustment_factor == 1.0
        assert {type(v) for v in vars(element).values()} == {float}

    @pytest.mark.parametrize(
        ("field_name", "value"),
        [
            ("thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin", 0.0),
            ("effective_mass_area_in_m2", 0.0),
            ("total_internal_surface_area_in_m2", 0.0),
        ],
    )
    def test_iso_13790_thermal_mass_refuses_non_positive_fields(self, field_name: str, value: float) -> None:
        """Fails if C_m, A_m or A_tot accepts 0 or negative numbers."""
        valid = Iso13790ThermalMass(
            thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=1.0e6,
            effective_mass_area_in_m2=100.0,
            total_internal_surface_area_in_m2=150.0,
        )
        with pytest.raises(ValueError, match=rf"Iso13790ThermalMass\.{field_name} must be > 0"):
            dataclasses.replace(valid, **{field_name: value})

    def test_iso_13790_thermal_mass_refuses_effective_mass_area_above_total_area(self) -> None:
        """Fails if Iso13790ThermalMass accepts A_m > A_tot."""
        with pytest.raises(ValueError, match=r"Iso13790ThermalMass\.effective_mass_area_in_m2 must be at most"):
            Iso13790ThermalMass(
                thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=1.0e6,
                effective_mass_area_in_m2=160.0,
                total_internal_surface_area_in_m2=150.0,
            )

    @pytest.mark.parametrize(
        "table",
        [ZoneSurfaceHeatCapacity.RANGES, OpaqueElementWithHeatCapacity.RANGES, Iso13790ThermalMass.RANGES],
    )
    def test_range_tables_are_immutable(self, table: Mapping) -> None:
        """Fails if a class range table can be mutated at run time."""
        with pytest.raises(TypeError):
            table["area_in_m2"] = None  # type: ignore[index]  # intentional mutation attempt under test


@pytest.mark.base
class TestDeriveIso13790ThermalMass:
    """Pure ISO 13790 derivation of C_m, A_m and A_tot from surface areas and areal heat capacities."""

    def test_single_uniform_surface_gives_effective_mass_area_equal_to_its_area(self) -> None:
        """Fails if a single surface of area A and kappa gives anything other than C_m = A * kappa and A_m = A_tot = A."""
        result = derive_iso_13790_thermal_mass((ZoneSurfaceHeatCapacity(area_in_m2=50.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=12_000.0),))
        assert result.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == pytest.approx(600_000.0, rel=1e-12)
        assert result.effective_mass_area_in_m2 == pytest.approx(50.0, rel=1e-12)
        assert result.total_internal_surface_area_in_m2 == pytest.approx(50.0, rel=1e-12)

    def test_multiple_surfaces_with_identical_kappa_satisfy_cauchy_schwarz_equality(self) -> None:
        """Fails if identical kappa across surfaces produces A_m != A_tot or overshoots A_tot via floating-point rounding."""
        surfaces = tuple(
            ZoneSurfaceHeatCapacity(area_in_m2=0.1, internal_heat_capacity_in_joule_per_m2_per_kelvin=7_980.0)
            for _ in range(3)
        )
        result = derive_iso_13790_thermal_mass(surfaces)
        assert result.total_internal_surface_area_in_m2 == pytest.approx(0.3, rel=1e-15)
        assert result.effective_mass_area_in_m2 == pytest.approx(0.3, rel=1e-15)
        assert result.effective_mass_area_in_m2 <= result.total_internal_surface_area_in_m2

    def test_zero_kappa_surfaces_contribute_only_to_total_internal_surface_area(self) -> None:
        """Fails if a massless window changes C_m or A_m, or fails to add its area to A_tot."""
        opaque = ZoneSurfaceHeatCapacity(area_in_m2=40.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=10_000.0)
        window = ZoneSurfaceHeatCapacity(area_in_m2=10.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0)
        zero_area = ZoneSurfaceHeatCapacity(area_in_m2=0.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=50_000.0)
        result = derive_iso_13790_thermal_mass((opaque, window, zero_area))
        assert result.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == pytest.approx(400_000.0, rel=1e-12)
        assert result.effective_mass_area_in_m2 == pytest.approx(40.0, rel=1e-12)
        assert result.total_internal_surface_area_in_m2 == pytest.approx(50.0, rel=1e-12)

    def test_case_600_worked_values_match_iso_13790_hand_calculation(self) -> None:
        """Fails if the worked Case 600 surfaces do not produce C_m = 1.9280736 MJ/K, A_m = 136.97 m² and A_tot = 171.6 m²."""
        surfaces = (
            ZoneSurfaceHeatCapacity(area_in_m2=63.6, internal_heat_capacity_in_joule_per_m2_per_kelvin=CASE_600_WALL_KAPPA_IN_JOULE_PER_M2_PER_KELVIN),
            ZoneSurfaceHeatCapacity(area_in_m2=48.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=CASE_600_ROOF_KAPPA_IN_JOULE_PER_M2_PER_KELVIN),
            ZoneSurfaceHeatCapacity(area_in_m2=48.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=CASE_600_FLOOR_KAPPA_IN_JOULE_PER_M2_PER_KELVIN),
            ZoneSurfaceHeatCapacity(area_in_m2=12.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0),
        )
        result = derive_iso_13790_thermal_mass(surfaces)

        expected_c_m = 63.6 * 9_576.0 + 48.0 * 7_980.0 + 48.0 * 19_500.0
        expected_sum_a_kappa_sq = 63.6 * (9_576.0**2) + 48.0 * (7_980.0**2) + 48.0 * (19_500.0**2)
        expected_a_m = (expected_c_m**2) / expected_sum_a_kappa_sq

        assert result.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == pytest.approx(1_928_073.6, rel=1e-12)
        assert result.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin / 48.0 == pytest.approx(40_168.2, rel=1e-12)
        assert result.effective_mass_area_in_m2 == pytest.approx(expected_a_m, rel=1e-12)
        assert round(result.effective_mass_area_in_m2, 1) == 137.0
        assert result.total_internal_surface_area_in_m2 == pytest.approx(171.6, rel=1e-12)
        # Coupling conductances h_is * A_tot and h_ms * A_m (ISO 13790 7.2.2.2 and 12.2.2).
        assert 3.45 * result.total_internal_surface_area_in_m2 == pytest.approx(592.02, rel=1e-12)
        assert 9.1 * result.effective_mass_area_in_m2 == pytest.approx(1_246.4260717, rel=1e-7)

    @pytest.mark.parametrize(
        ("wall_kappa", "expected_c_m_in_j_per_k", "expected_a_m_rounded"),
        [
            (CASE_900_WALL_KAPPA_HALF_THICKNESS_IN_JOULE_PER_M2_PER_KELVIN, 13_349_700.0, 117.9),
            (CASE_900_WALL_KAPPA_FULL_LAYER_IN_JOULE_PER_M2_PER_KELVIN, 14_663_040.0, 116.1),
        ],
        ids=["with_half_thickness_cap", "without_half_thickness_cap"],
    )
    def test_case_900_worked_values_match_iso_13790_hand_calculation(
        self, wall_kappa: float, expected_c_m_in_j_per_k: float, expected_a_m_rounded: float
    ) -> None:
        """Fails if the worked Case 900 heavyweight surfaces do not match the hand-derived C_m, A_m and A_tot."""
        surfaces = (
            ZoneSurfaceHeatCapacity(area_in_m2=63.6, internal_heat_capacity_in_joule_per_m2_per_kelvin=wall_kappa),
            ZoneSurfaceHeatCapacity(area_in_m2=48.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=CASE_600_ROOF_KAPPA_IN_JOULE_PER_M2_PER_KELVIN),
            ZoneSurfaceHeatCapacity(area_in_m2=48.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=CASE_900_FLOOR_KAPPA_IN_JOULE_PER_M2_PER_KELVIN),
            ZoneSurfaceHeatCapacity(area_in_m2=12.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0),
        )
        result = derive_iso_13790_thermal_mass(surfaces)

        assert result.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == pytest.approx(expected_c_m_in_j_per_k, rel=1e-12)
        assert round(result.effective_mass_area_in_m2, 1) == expected_a_m_rounded
        assert result.total_internal_surface_area_in_m2 == pytest.approx(171.6, rel=1e-12)

    @pytest.mark.parametrize("kappa", [1e200, 1e-200], ids=["very_large_kappa", "very_small_kappa"])
    def test_extreme_kappa_magnitudes_do_not_overflow_or_underflow_effective_mass_area(self, kappa: float) -> None:
        """Fails if squaring kappa directly overflows to inf or underflows to 0 when computing A_m."""
        surfaces = (
            ZoneSurfaceHeatCapacity(area_in_m2=10.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=kappa),
            ZoneSurfaceHeatCapacity(area_in_m2=20.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=kappa),
        )
        result = derive_iso_13790_thermal_mass(surfaces)
        assert result.effective_mass_area_in_m2 == pytest.approx(30.0, rel=1e-12)
        assert result.total_internal_surface_area_in_m2 == pytest.approx(30.0, rel=1e-12)

    def test_empty_surfaces_are_refused(self) -> None:
        """Fails if an empty surface collection does not raise ValueError."""
        with pytest.raises(ValueError, match="at least one zone-facing surface"):
            derive_iso_13790_thermal_mass(())

    def test_wrong_surface_type_is_refused(self) -> None:
        """Fails if a plain tuple or dictionary passes as a surface entry."""
        with pytest.raises(TypeError, match=r"surfaces\[0\] must be a ZoneSurfaceHeatCapacity or OpaqueElementWithHeatCapacity"):
            derive_iso_13790_thermal_mass(((10.0, 5_000.0),))  # type: ignore[arg-type]  # wrong type is under test

    def test_all_zero_areas_are_refused(self) -> None:
        """Fails if surfaces with zero total area pass validation."""
        with pytest.raises(ValueError, match=r"total internal surface area A_tot"):
            derive_iso_13790_thermal_mass((ZoneSurfaceHeatCapacity(area_in_m2=0.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=10_000.0),))

    def test_all_zero_kappa_or_mass_only_on_zero_area_is_refused(self) -> None:
        """Fails if zero C_m (undefined 0/0 for A_m) is not refused with a clear ValueError."""
        with pytest.raises(ValueError, match="positive area_in_m2 and positive internal_heat_capacity"):
            derive_iso_13790_thermal_mass(
                (
                    ZoneSurfaceHeatCapacity(area_in_m2=20.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0),
                    ZoneSurfaceHeatCapacity(area_in_m2=0.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=10_000.0),
                )
            )

    def test_overflowing_thermal_capacity_is_refused(self) -> None:
        """Fails if C_m = sum(kappa_j * A_j) overflowing to inf is not refused."""
        with pytest.raises(ValueError, match="must be a finite number"):
            derive_iso_13790_thermal_mass((ZoneSurfaceHeatCapacity(area_in_m2=1e200, internal_heat_capacity_in_joule_per_m2_per_kelvin=1e200),))


@pytest.mark.base
class TestAggregateOpaqueElements:
    """Aggregation of opaque elements preserves total area and total transmission conductance U * A * b."""

    def test_empty_returns_zero_area_element(self) -> None:
        """Fails if an empty category does not aggregate to zero area, zero U-value and adjustment factor 1.0."""
        assert aggregate_opaque_elements(()) == OpaqueElementDescription(
            area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.0, adjustment_factor=1.0
        )

    def test_single_element_is_preserved_exactly(self) -> None:
        """Fails if a single opaque element loses precision or alters its adjustment factor."""
        element = OpaqueElementWithHeatCapacity(
            area_in_m2=48.0, u_value_in_watt_per_m2_per_kelvin=0.04, internal_heat_capacity_in_joule_per_m2_per_kelvin=19_500.0, adjustment_factor=0.5
        )
        assert aggregate_opaque_elements((element,)) == OpaqueElementDescription(
            area_in_m2=48.0, u_value_in_watt_per_m2_per_kelvin=0.04, adjustment_factor=0.5
        )

    def test_multiple_elements_preserve_total_area_and_conductance(self) -> None:
        """Fails if elements with differing areas, U-values and adjustment factors do not preserve sum(U_i * A_i * b_i)."""
        first = OpaqueElementWithHeatCapacity(
            area_in_m2=20.0, u_value_in_watt_per_m2_per_kelvin=0.5, internal_heat_capacity_in_joule_per_m2_per_kelvin=10_000.0, adjustment_factor=1.0
        )
        second = OpaqueElementWithHeatCapacity(
            area_in_m2=30.0, u_value_in_watt_per_m2_per_kelvin=0.2, internal_heat_capacity_in_joule_per_m2_per_kelvin=80_000.0, adjustment_factor=0.5
        )
        combined = aggregate_opaque_elements((first, second))

        assert combined.area_in_m2 == pytest.approx(50.0, rel=1e-12)
        assert combined.u_value_in_watt_per_m2_per_kelvin == pytest.approx((20.0 * 0.5 + 30.0 * 0.2) / 50.0, rel=1e-12)
        assert combined.adjustment_factor == pytest.approx((10.0 + 3.0) / 16.0, rel=1e-12)
        assert (
            combined.u_value_in_watt_per_m2_per_kelvin * combined.area_in_m2 * combined.adjustment_factor
            == pytest.approx(13.0, rel=1e-12)
        )

    def test_multiple_zero_u_elements_aggregate_cleanly_without_division_by_zero(self) -> None:
        """Fails if aggregating elements with U = 0 divides by zero."""
        elements = (
            OpaqueElementWithHeatCapacity(
                area_in_m2=10.0,
                u_value_in_watt_per_m2_per_kelvin=0.0,
                internal_heat_capacity_in_joule_per_m2_per_kelvin=5_000.0,
                adjustment_factor=0.5,
            ),
            OpaqueElementWithHeatCapacity(
                area_in_m2=30.0,
                u_value_in_watt_per_m2_per_kelvin=0.0,
                internal_heat_capacity_in_joule_per_m2_per_kelvin=5_000.0,
                adjustment_factor=1.0,
            ),
        )
        combined = aggregate_opaque_elements(elements)
        assert combined == OpaqueElementDescription(area_in_m2=40.0, u_value_in_watt_per_m2_per_kelvin=0.0, adjustment_factor=0.875)

    def test_multiple_zero_area_elements_aggregate_to_zero_area(self) -> None:
        """Fails if multiple zero-area elements divide by zero."""
        elements = (
            OpaqueElementWithHeatCapacity(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.5, internal_heat_capacity_in_joule_per_m2_per_kelvin=5_000.0),
            OpaqueElementWithHeatCapacity(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.3, internal_heat_capacity_in_joule_per_m2_per_kelvin=5_000.0),
        )
        assert aggregate_opaque_elements(elements) == OpaqueElementDescription(
            area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.0, adjustment_factor=1.0
        )

    def test_wrong_element_type_is_refused(self) -> None:
        """Fails if an OpaqueElementDescription (lacking kappa) passes where OpaqueElementWithHeatCapacity is required."""
        wrong = OpaqueElementDescription(area_in_m2=10.0, u_value_in_watt_per_m2_per_kelvin=0.5, adjustment_factor=1.0)
        with pytest.raises(TypeError, match=r"elements\[0\] must be an OpaqueElementWithHeatCapacity"):
            aggregate_opaque_elements((wrong,))  # type: ignore[arg-type]  # wrong type is under test


@pytest.mark.base
class TestExplicitBuildingElementsAndStep2bIntegration:
    """ExplicitBuildingElements connects per-element (area, U, kappa) constructions cleanly to BuildingDescription and Building."""

    def test_case_600_box_reaches_exact_5r1c_conductances_and_capacities_in_building_model_parameters(self) -> None:
        """Fails if the explicit Case 600 box loses precision or diverges from hand-computed 5R1C parameters."""
        elements = _case_600_box_elements()
        description = elements.to_building_description()
        config = BuildingConfig.for_description(
            name="Case600Box",
            description=description,
            technical_room_location=lt.InstallationLocation.HEATED_ZONE,
        )
        config.heating_reference_temperature_in_celsius = -15.0
        parameters = BuildingModelParameters(config)

        expected_h_tr_op = 48.0 * 0.04 + 63.6 * 0.5 + 48.0 * 0.3
        expected_h_tr_w = 12.0 * 2.1
        expected_h_ve = 0.34 * 0.5 * 129.6
        expected_c_m = 63.6 * 9_576.0 + 48.0 * 7_980.0 + 48.0 * 19_500.0
        expected_a_m = (expected_c_m**2) / (63.6 * (9_576.0**2) + 48.0 * (7_980.0**2) + 48.0 * (19_500.0**2))

        assert parameters.heat_conductance_floor_in_watt_per_kelvin == pytest.approx(1.92, rel=1e-12)
        assert parameters.heat_conductance_facade_in_watt_per_kelvin == pytest.approx(31.8, rel=1e-12)
        assert parameters.heat_conductance_roof_in_watt_per_kelvin == pytest.approx(14.4, rel=1e-12)
        assert parameters.heat_conductance_window_in_watt_per_kelvin == pytest.approx(expected_h_tr_w, rel=1e-12)
        assert parameters.heat_conductance_door_in_watt_per_kelvin == 0.0
        assert parameters.heat_conductance_thermal_bridging_in_watt_per_kelvin == 0.0
        assert parameters.total_heat_conductance_transmission == pytest.approx(expected_h_tr_op + expected_h_tr_w, rel=1e-12)
        assert parameters.heat_conductance_ventilation_in_watt_per_kelvin == pytest.approx(expected_h_ve, rel=1e-12)
        assert parameters.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == pytest.approx(expected_c_m, rel=1e-12)
        assert parameters.effective_mass_area_in_m2 == pytest.approx(expected_a_m, rel=1e-12)
        assert parameters.total_internal_surface_area_in_m2 == pytest.approx(171.6, rel=1e-12)
        assert parameters.conditioned_air_volume_in_m3 == pytest.approx(129.6, rel=1e-12)
        assert parameters.building_heat_capacity_class is None
        assert not hasattr(parameters, "buildingdata_ref")
        assert all(
            parameters.element_values()[name].adjustment_factor == 1.0
            for name in ("floor", "wall", "roof", "window", "door")
        )

        # Explicit solar window list is passed through unchanged to the solar-gains geometries.
        geometries = parameters.window_geometries()
        assert len(geometries) == 2
        assert all(
            (
                g.area_in_m2,
                g.tilt_angle_in_degrees,
                g.azimuth_angle_in_degrees,
                g.frame_area_fraction_reduction_factor,
                g.glass_solar_transmittance,
                g.nonperpendicular_reduction_factor,
                g.external_shading_vertical_reduction_factor,
            )
            == (6.0, 90.0, 180.0, 0.0, 0.769, 0.871, 1.0)
            for g in geometries
        )

    def test_distinct_wall_kappas_are_preserved_in_effective_mass_area_before_wall_aggregation(self) -> None:
        """Fails if walls are averaged before computing sum(A_j * kappa_j^2), which would overestimate A_m."""
        base = _case_600_box_elements()
        mixed_walls: Tuple[OpaqueElementWithHeatCapacity, ...] = (
            OpaqueElementWithHeatCapacity(area_in_m2=21.6, u_value_in_watt_per_m2_per_kelvin=0.5, internal_heat_capacity_in_joule_per_m2_per_kelvin=100_000.0),
            OpaqueElementWithHeatCapacity(area_in_m2=42.0, u_value_in_watt_per_m2_per_kelvin=0.5, internal_heat_capacity_in_joule_per_m2_per_kelvin=10_000.0),
        )
        mixed = dataclasses.replace(base, walls=mixed_walls)
        description = mixed.to_building_description()

        expected = derive_iso_13790_thermal_mass(
            (
                *mixed.floors,
                *mixed.walls,
                *mixed.roofs,
                ZoneSurfaceHeatCapacity(area_in_m2=12.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0),
            )
        )
        averaged_kappa = (21.6 * 100_000.0 + 42.0 * 10_000.0) / 63.6
        wrong_averaged = derive_iso_13790_thermal_mass(
            (
                *mixed.floors,
                ZoneSurfaceHeatCapacity(area_in_m2=63.6, internal_heat_capacity_in_joule_per_m2_per_kelvin=averaged_kappa),
                *mixed.roofs,
                ZoneSurfaceHeatCapacity(area_in_m2=12.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0),
            )
        )
        assert description.effective_mass_area_in_m2 == pytest.approx(expected.effective_mass_area_in_m2, rel=1e-12)
        assert description.effective_mass_area_in_m2 < wrong_averaged.effective_mass_area_in_m2

    def test_internal_surfaces_add_to_thermal_mass_and_total_area_without_changing_exterior_conductance(self) -> None:
        """Fails if interior partition walls alter exterior H_tr_op or are omitted from C_m, A_m and A_tot."""
        base = _case_600_box_elements()
        partition = ZoneSurfaceHeatCapacity(area_in_m2=25.0, internal_heat_capacity_in_joule_per_m2_per_kelvin=80_000.0)
        with_partition = dataclasses.replace(base, internal_surfaces=(partition,))

        base_desc = base.to_building_description()
        part_desc = with_partition.to_building_description()

        assert part_desc.wall == base_desc.wall
        assert part_desc.floor == base_desc.floor
        assert part_desc.roof == base_desc.roof
        assert part_desc.total_internal_surface_area_in_m2 == pytest.approx(base_desc.total_internal_surface_area_in_m2 + 25.0, rel=1e-12)
        assert part_desc.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == pytest.approx(
            base_desc.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin + 25.0 * 80_000.0, rel=1e-12
        )

    def test_building_component_computes_exact_5r1c_conductances_and_free_float_decay(self) -> None:
        """Fails if Building does not wire the derived C_m, A_m and A_tot into its 5R1C network and Crank-Nicolson step."""
        description = _case_600_box_elements().to_building_description()
        config = BuildingConfig.for_description(
            name="Case600Building",
            description=description,
            technical_room_location=lt.InstallationLocation.HEATED_ZONE,
            initial_internal_temperature_in_celsius=20.0,
        )
        config.heating_reference_temperature_in_celsius = -15.0
        config.opaque_solar_absorptance = 0.0
        config.sky_temperature_difference_in_kelvin = 0.0
        sim_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        building = Building(
            my_simulation_parameters=sim_params,
            config=config,
        )

        h_tr_w, h_tr_ms, h_tr_op, h_tr_em, h_tr_is, h_ve = building.get_conductances()
        expected_h_tr_op = 48.0 * 0.04 + 63.6 * 0.5 + 48.0 * 0.3
        expected_h_tr_is = 3.45 * 171.6
        expected_h_tr_ms = 9.1 * description.effective_mass_area_in_m2
        expected_h_tr_em = 1.0 / (1.0 / expected_h_tr_op - 1.0 / expected_h_tr_ms)

        assert h_tr_w == pytest.approx(25.2, rel=1e-12)
        assert h_tr_op == pytest.approx(expected_h_tr_op, rel=1e-12)
        assert h_tr_is == pytest.approx(expected_h_tr_is, rel=1e-12)
        assert h_tr_ms == pytest.approx(expected_h_tr_ms, rel=1e-12)
        assert h_tr_em == pytest.approx(expected_h_tr_em, rel=1e-12)
        assert h_ve == pytest.approx(0.34 * 0.5 * 129.6, rel=1e-12)

        # Free-float step with outside temperature 0 C and zero gains cools the 20 C thermal mass node strictly downward,
        # matching the exact ISO 13790 Crank-Nicolson equation (C.4) using the derived C_m.
        (
            t_m_avg,
            t_s,
            t_air,
            _phi_m,
            _phi_st,
            t_m_next,
            _phi_ia,
            _phi_m_tot,
        ) = building.calc_crank_nicolson(
            internal_heat_gains_in_watt=0.0,
            solar_heat_gains_in_watt=0.0,
            outside_temperature_in_celsius=0.0,
            thermal_mass_temperature_prev_in_celsius=20.0,
            thermal_power_delivered_in_watt=0.0,
            ventilation_conductance_in_watt_per_kelvin=h_ve,
        )
        h_tr_1 = 1.0 / (1.0 / h_ve + 1.0 / expected_h_tr_is)
        h_tr_2 = h_tr_1 + 25.2
        h_tr_3 = 1.0 / (1.0 / h_tr_2 + 1.0 / expected_h_tr_ms)
        h_eff = h_tr_3 + expected_h_tr_em
        c_m_per_step = description.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin / 3600.0
        expected_t_m_next = 20.0 * (c_m_per_step - 0.5 * h_eff) / (c_m_per_step + 0.5 * h_eff)

        assert t_m_next == pytest.approx(expected_t_m_next, rel=1e-12)
        assert t_m_avg == pytest.approx(0.5 * (20.0 + expected_t_m_next), rel=1e-12)
        assert 0.0 < t_air < t_s < t_m_avg < 20.0

    @pytest.mark.parametrize(
        ("field_name", "bad_value", "expected_message"),
        [
            ("floors", [], r"ExplicitBuildingElements\.floors must be a tuple of OpaqueElementWithHeatCapacity"),
            (
                "walls",
                (OpaqueElementDescription(area_in_m2=10.0, u_value_in_watt_per_m2_per_kelvin=0.5, adjustment_factor=1.0),),
                r"ExplicitBuildingElements\.walls must be a tuple of OpaqueElementWithHeatCapacity",
            ),
            ("roofs", None, r"ExplicitBuildingElements\.roofs must be a tuple of OpaqueElementWithHeatCapacity"),
            (
                "internal_surfaces",
                [ZoneSurfaceHeatCapacity(10.0, 5_000.0)],
                r"ExplicitBuildingElements\.internal_surfaces must be a tuple of ZoneSurfaceHeatCapacity",
            ),
            ("window", None, r"ExplicitBuildingElements\.window must be an ElementDescription"),
            (
                "door",
                OpaqueElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.0, adjustment_factor=1.0),
                r"ExplicitBuildingElements\.door must be an ElementDescription",
            ),
        ],
    )
    def test_explicit_building_elements_refuses_wrong_types(self, field_name: str, bad_value: Any, expected_message: str) -> None:
        """Fails if ExplicitBuildingElements accepts a list or wrong element class instead of raising TypeError."""
        base = _case_600_box_elements()
        with pytest.raises(TypeError, match=expected_message):
            dataclasses.replace(base, **{field_name: bad_value})
