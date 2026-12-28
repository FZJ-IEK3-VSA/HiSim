"""The thermal mass of a building from the heat capacities of its surfaces; every expected value is worked out by hand."""

from typing import Any, Tuple

import pytest

from hisim.components.building.thermal_mass import ZoneSurfaceHeatCapacity, derive_iso_13790_thermal_mass


def _surfaces(*areas_and_heat_capacities: Tuple[float, float]) -> Tuple[ZoneSurfaceHeatCapacity, ...]:
    """Return one surface for each pair of an area in m² and a heat capacity in J/(m²K)."""
    return tuple(ZoneSurfaceHeatCapacity(area, heat_capacity) for area, heat_capacity in areas_and_heat_capacities)


@pytest.mark.base
@pytest.mark.parametrize(
    "areas_and_heat_capacities, thermal_capacity_in_joule_per_kelvin, effective_mass_area_in_m2, total_area_in_m2",
    [
        # One surface: A_m is its area.
        ([(50.0, 12_000.0)], 600_000.0, 50.0, 50.0),
        # (5e6 + 10e6)² / (100 · 50000² + 100 · 100000²) = 225e12 / 1.25e12; the window counts in A_tot only.
        ([(100.0, 50_000.0), (100.0, 100_000.0), (50.0, 0.0)], 15.0e6, 180.0, 250.0),
        # The same with the two walls averaged to 75000 J/(m²K): C_m stays, A_m is too large.
        ([(200.0, 75_000.0), (50.0, 0.0)], 15.0e6, 200.0, 250.0),
        # A heavy surface without area counts nowhere.
        ([(40.0, 10_000.0), (0.0, 500_000.0)], 400_000.0, 40.0, 40.0),
    ],
    ids=["one surface", "two walls and a window", "averaged walls", "no area"],
)
def test_the_thermal_mass_is_the_hand_computed_one(
    areas_and_heat_capacities: Any, thermal_capacity_in_joule_per_kelvin: float, effective_mass_area_in_m2: float, total_area_in_m2: float
) -> None:
    """C_m = Σ κ · A, A_m = C_m² / Σ A · κ² and A_tot = Σ A."""
    thermal_mass = derive_iso_13790_thermal_mass(_surfaces(*areas_and_heat_capacities))

    assert thermal_mass.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == pytest.approx(thermal_capacity_in_joule_per_kelvin)
    assert thermal_mass.effective_mass_area_in_m2 == pytest.approx(effective_mass_area_in_m2)
    assert thermal_mass.total_internal_surface_area_in_m2 == pytest.approx(total_area_in_m2)


@pytest.mark.base
def test_rounding_does_not_put_the_effective_mass_area_above_the_total_area() -> None:
    """2.1 m² at 9576 J/(m²K) give C_m² / Σ A · κ² = 2.1000000000000005 m², which a description would refuse."""
    assert derive_iso_13790_thermal_mass(_surfaces((2.1, 9_576.0))).effective_mass_area_in_m2 == 2.1


@pytest.mark.base
@pytest.mark.parametrize("areas_and_heat_capacities", [[], [(20.0, 0.0), (0.0, 10_000.0)]], ids=["none", "no surface with both"])
def test_surfaces_without_thermal_mass_are_refused(areas_and_heat_capacities: Any) -> None:
    """Without a thermal capacity the effective mass area would be 0 / 0."""
    with pytest.raises(ValueError, match="both an area and a heat capacity"):
        derive_iso_13790_thermal_mass(_surfaces(*areas_and_heat_capacities))


@pytest.mark.base
@pytest.mark.parametrize("field_name", ["area_in_m2", "internal_heat_capacity_in_joule_per_m2_per_kelvin"])
@pytest.mark.parametrize("value, error", [(-1.0, ValueError), (float("nan"), ValueError), ("10", TypeError)])
def test_a_surface_refuses_a_wrong_value_by_name(field_name: str, value: Any, error: type) -> None:
    """Both fields must be finite numbers of at least 0."""
    values: Any = {"area_in_m2": 10.0, "internal_heat_capacity_in_joule_per_m2_per_kelvin": 5_000.0, field_name: value}
    with pytest.raises(error, match=rf"ZoneSurfaceHeatCapacity\.{field_name} must be"):
        ZoneSurfaceHeatCapacity(**values)
