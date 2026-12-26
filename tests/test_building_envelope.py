"""The absorbed solar radiation and the sky term of the envelope compute the numbers worked by hand.

The values come from ISO 13790 Eq. 44, 46 and 47 with the default values (α 0.6, R_se
0.04 m²K/W, h_r 4.5 W/(m²K), Δθ_er 11 K): a wall of 10 m² with U = 1 W/(m²K) collects 0.24 m², so 120 W under
500 W/m², and has Φ_r = 19.8 W, of which it loses F_r · Φ_r to the sky.
"""

import dataclasses
import math
from typing import Any

import pytest

from hisim.components.building import ElementDescription, SkyFacingSurfaceDescription, WindowDescription
from hisim.components.building.envelope import (
    EnvelopeRadiationParameters,
    building_sky_radiation_loss_in_watt,
    sky_radiation_loss_in_watt,
    sky_view_factor,
    solar_collecting_area_in_m2,
)

#: The default values of the four parameters.
DEFAULTS = EnvelopeRadiationParameters()

#: The example wall: 10 m², U = 1 W/(m²K), vertical facing south, unshaded, no absorptance of its own.
WALL = SkyFacingSurfaceDescription(
    area_in_m2=10.0,
    u_value_in_watt_per_m2_per_kelvin=1.0,
    tilt_angle_in_degrees=90.0,
    azimuth_angle_in_degrees=180.0,
    external_shading_reduction_factor=1.0,
    sky_view_reduction_factor=1.0,
    solar_absorptance=None,
)


def _window(area_in_m2: float, tilt_angle_in_degrees: float, azimuth_angle_in_degrees: Any) -> WindowDescription:
    """Return a solar window of the given area and orientation with the optics of the default German house."""
    return WindowDescription(
        area_in_m2=area_in_m2,
        tilt_angle_in_degrees=tilt_angle_in_degrees,
        azimuth_angle_in_degrees=azimuth_angle_in_degrees,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    )


@pytest.mark.base
def test_the_defaults_are_those_of_the_standards() -> None:
    """Fails if a default differs from ISO 13790 and ISO 6946."""
    assert DEFAULTS == EnvelopeRadiationParameters(
        opaque_solar_absorptance=0.6,
        sky_temperature_difference_in_kelvin=11.0,
        external_surface_resistance_in_m2_kelvin_per_watt=0.04,
        external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin=4.5,
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("field_name", "value", "error"),
    [
        ("opaque_solar_absorptance", 1.1, ValueError),
        ("opaque_solar_absorptance", -0.1, ValueError),
        ("sky_temperature_difference_in_kelvin", -1.0, ValueError),
        ("external_surface_resistance_in_m2_kelvin_per_watt", -0.01, ValueError),
        ("external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin", math.inf, ValueError),
        ("sky_temperature_difference_in_kelvin", math.nan, ValueError),
        ("opaque_solar_absorptance", True, TypeError),
        ("external_surface_resistance_in_m2_kelvin_per_watt", None, TypeError),
    ],
)
def test_a_parameter_outside_its_range_is_refused(field_name: str, value: Any, error: type) -> None:
    """Fails if a negative or non-finite value, an absorptance above 1, a bool or ``None`` passes as a parameter."""
    with pytest.raises(error, match=rf"EnvelopeRadiationParameters\.{field_name} must be"):
        EnvelopeRadiationParameters(**{field_name: value})


@pytest.mark.base
def test_zero_switches_both_terms_off() -> None:
    """Fails if α = 0 leaves an absorbed share or Δθ_er = 0 a sky loss."""
    switched_off = EnvelopeRadiationParameters(opaque_solar_absorptance=0.0, sky_temperature_difference_in_kelvin=0.0)
    assert solar_collecting_area_in_m2(WALL, switched_off) == 0.0
    assert sky_radiation_loss_in_watt(10.0, 1.0, 90.0, switched_off) == 0.0


@pytest.mark.base
@pytest.mark.parametrize(("tilt", "expected"), [(0.0, 1.0), (90.0, 0.5), (45.0, (1.0 + math.sqrt(0.5)) / 2.0)])
def test_the_sky_view_factor_is_one_horizontal_and_a_half_vertical(tilt: float, expected: float) -> None:
    """Fails if F_r is not 1 for a horizontal plane, 0.5 for a vertical one and 0.854 at 45°."""
    assert sky_view_factor(tilt) == pytest.approx(expected, abs=1e-15)
    assert round(sky_view_factor(45.0), 3) == 0.854


@pytest.mark.base
def test_a_wall_collects_with_the_building_absorptance() -> None:
    """Fails if the example wall does not collect 0.24 m², 120 W under 500 W/m² (Eq. 46)."""
    collecting_area = solar_collecting_area_in_m2(WALL, DEFAULTS)
    assert collecting_area == pytest.approx(0.24)
    assert WALL.external_shading_reduction_factor * collecting_area * 500.0 == pytest.approx(120.0)


@pytest.mark.base
def test_a_surface_keeps_its_own_absorptance_beside_the_building_one() -> None:
    """Fails if a surface stating 0.9 takes the building's 0.6, or one stating none does not take a configured 0.3."""
    own = dataclasses.replace(WALL, solar_absorptance=0.9)
    assert solar_collecting_area_in_m2(own, DEFAULTS) * 500.0 == pytest.approx(180.0)
    assert solar_collecting_area_in_m2(WALL, EnvelopeRadiationParameters(opaque_solar_absorptance=0.3)) * 500.0 == pytest.approx(60.0)
    assert solar_collecting_area_in_m2(dataclasses.replace(WALL, solar_absorptance=0.0), DEFAULTS) == 0.0


@pytest.mark.base
def test_a_configured_surface_resistance_moves_both_terms() -> None:
    """Fails if R_se = 0.05 m²K/W does not give the wall 150 W absorbed and Φ_r = 24.75 W."""
    parameters = EnvelopeRadiationParameters(external_surface_resistance_in_m2_kelvin_per_watt=0.05)
    assert solar_collecting_area_in_m2(WALL, parameters) * 500.0 == pytest.approx(150.0)
    assert sky_radiation_loss_in_watt(10.0, 1.0, 0.0, parameters) == pytest.approx(24.75)


@pytest.mark.base
@pytest.mark.parametrize(("tilt", "expected"), [(90.0, 9.9), (0.0, 19.8), (45.0, 19.8 * (1.0 + math.sqrt(0.5)) / 2.0)])
def test_a_wall_loses_its_share_of_phi_r_to_the_sky(tilt: float, expected: float) -> None:
    """Fails if the example wall does not lose 9.9 W vertical, 19.8 W horizontal and 16.9 W at 45°."""
    assert sky_radiation_loss_in_watt(10.0, 1.0, tilt, DEFAULTS) == pytest.approx(expected)


@pytest.mark.base
def test_a_configured_radiative_coefficient_moves_the_sky_term() -> None:
    """Fails if h_r = 4.0 W/(m²K) beside the default R_se does not give the wall Φ_r = 17.6 W."""
    parameters = EnvelopeRadiationParameters(external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin=4.0)
    assert sky_radiation_loss_in_watt(10.0, 1.0, 0.0, parameters) == pytest.approx(17.6)


@pytest.mark.base
def test_the_building_sums_its_surfaces_windows_and_door() -> None:
    """Fails if a surface, a solar window or the door is missing from Φ_sky or radiates at the wrong tilt or U-value.

    Wall: 9.9 W. A flat roof of 20 m² with U 0.5: 0.04 · 0.5 · 20 · 49.5 = 19.8 W. Two solar windows with the window
    element's U 1.3, 5 m² vertical and 1 m² horizontal: 0.5 · 12.87 + 2.574 = 9.009 W; the window element's own area
    of 8 m² does not count. Door of 2 m² with U 1.8, vertical: 0.5 · 7.128 = 3.564 W.
    """
    flat_roof = SkyFacingSurfaceDescription(
        area_in_m2=20.0,
        u_value_in_watt_per_m2_per_kelvin=0.5,
        tilt_angle_in_degrees=0.0,
        azimuth_angle_in_degrees=None,
        external_shading_reduction_factor=0.8,
        sky_view_reduction_factor=1.0,
        solar_absorptance=0.9,
    )
    loss = building_sky_radiation_loss_in_watt(
        surfaces=(WALL, flat_roof),
        solar_windows=(_window(5.0, 90.0, 180.0), _window(1.0, 0.0, None)),
        window=ElementDescription(area_in_m2=8.0, u_value_in_watt_per_m2_per_kelvin=1.3),
        door=ElementDescription(area_in_m2=2.0, u_value_in_watt_per_m2_per_kelvin=1.8),
        parameters=DEFAULTS,
    )
    assert loss == pytest.approx(9.9 + 19.8 + 9.009 + 3.564)


@pytest.mark.base
def test_a_wall_against_a_neighbour_loses_nothing_to_the_sky() -> None:
    """Fails if the sky view of a surface does not count: 0 leaves nothing of the example wall's 9.9 W, 0.5 half of it."""
    nothing = ElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=1.0)
    for sky_view, expected_in_watt in ((0.0, 0.0), (0.5, 4.95)):
        wall = dataclasses.replace(WALL, sky_view_reduction_factor=sky_view)
        assert building_sky_radiation_loss_in_watt((wall,), (), nothing, nothing, DEFAULTS) == pytest.approx(expected_in_watt)


@pytest.mark.base
def test_a_building_without_surfaces_windows_or_door_loses_nothing_to_the_sky() -> None:
    """Fails if an empty envelope gives a sky term other than 0."""
    no_door = ElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=1.8)
    assert building_sky_radiation_loss_in_watt((), (), ElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=1.3), no_door, DEFAULTS) == 0.0
