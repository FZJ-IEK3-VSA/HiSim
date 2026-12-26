"""The TABULA building derivation's sky-facing surfaces and the sky term on named rows.

The walls of a row become four equal quarters per exposed sub-area, the roof as far as it faces the sky four quarters at 45°
(TR) or one horizontal plane (FR), the walls shaded by ``F_sh_vert`` and the roof by ``F_sh_hor``. A configured area keeps
the row's share of exposed wall and roof; a configured U-value counts the whole element with b = 1, as the transmission
does. A roof that faces the sky without a known tilt or share is refused by name. The surfaces are part of the description,
from which the model parameters compute the sky term, adding the solar windows with their area per direction and the door.
"""

import dataclasses
import math
from typing import Any

import pandas as pd
import pytest

from hisim.components.building import BuildingConfig, BuildingModelParameters, SkyFacingSurfaceDescription
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation, UnclearRoofError

#: The default German single-family home: TR, share 1; wall 1 141.2 m² with U 0.234, wall 2 8.7 m² with b 0; roof
#: 168.9 m² with U 0.41; window U 1.3 with 25.0 m² per direction (27.1 m² window element); door 2.1 m² with U 1.3.
GERMAN_SINGLE_FAMILY_HOME = "DE.N.SFH.05.Gen.ReEx.001.002"
#: A German apartment block whose roof element is the ceiling under an unheated attic: UC, share 0.
UPPER_CEILING_ROW = "DE.N.AB.03.Gen.ReEx.001.001"
#: A German multi-family house with both estimates: TR, A_Roof_1 580 m², A_Estim_Roof 530 m², A_Estim_UpperCeiling 395.3 m².
MIXED_ROW = "DE.N.MFH.10.Gen.ReEx.001.001"
#: A German terraced house with two exposed wall sub-areas, 114.8 m² with U 1.4 and 28.7 m² with U 0.35, both b 1.
TWO_EXPOSED_WALLS_ROW = "DE.N.SFH-TH.01-06.Gen.SyAv.051.051"
#: An Irish apartment block with a flat roof: A_Roof_1 605 m² with U 0.16 and b 1, A_Roof_2 259 m² with b 0.
IRISH_FLAT_ROOF_ROW = "IE.N.AB.10.Gen.ReEx.001.001"
#: A French single-family house coded UC beside a roof estimate, one of the 21 refused rows.
UPPER_CEILING_ROW_WITH_A_ROOF_ESTIMATE = "FR.N.SFH.10.Gen.ReEx.001.001"

#: F_r at 45°, (1 + cos 45°) / 2.
SKY_VIEW_FACTOR_AT_45_DEGREES = (1.0 + math.sqrt(0.5)) / 2.0
#: R_se · h_r · Δθ_er with the default values, in W per W/K.
SKY_LOSS_PER_CONDUCTANCE = 0.04 * 4.5 * 11.0


def _derivation(building_code: str, **overrides: Any) -> TabulaBuildingDerivation:
    """Return the TABULA building derivation of a code at its row's floor area, with configuration overrides."""
    config = BuildingConfig.for_tabula_code("Building", building_code=building_code)
    return TabulaBuildingDerivation(dataclasses.replace(config, **overrides))


def _model_parameters(building_code: str) -> BuildingModelParameters:
    """Return the model parameters of a code at its row's floor area, with a heating reference temperature."""
    config = BuildingConfig.for_tabula_code("Building", building_code=building_code)
    return BuildingModelParameters(dataclasses.replace(config, heating_reference_temperature_in_celsius=-7.0))


def _quarters(area_in_m2: float, u_value: float, tilt: float, shading: float) -> tuple:
    """Return the four expected quarters of an area at south, east, north and west with the building's absorptance."""
    return tuple(
        SkyFacingSurfaceDescription(
            area_in_m2=area_in_m2 / 4,
            u_value_in_watt_per_m2_per_kelvin=u_value,
            tilt_angle_in_degrees=tilt,
            azimuth_angle_in_degrees=azimuth,
            external_shading_reduction_factor=shading,
            solar_absorptance=None,
        )
        for azimuth in (180.0, 90.0, 0.0, 270.0)
    )


def _sky_conductance_in_watt_per_kelvin(derivation: TabulaBuildingDerivation, tilt: float) -> float:
    """Return Σ U · A of the derivation's surfaces at one tilt."""
    return sum(
        surface.u_value_in_watt_per_m2_per_kelvin * surface.area_in_m2
        for surface in derivation.description.sky_facing_surfaces
        if surface.tilt_angle_in_degrees == tilt
    )


@pytest.mark.base
def test_the_default_home_has_four_wall_and_four_roof_quarters() -> None:
    """Fails if wall 2 (b 0) counts, a quarter is missing or misplaced, or a surface states an absorptance of its own."""
    assert _derivation(GERMAN_SINGLE_FAMILY_HOME).description.sky_facing_surfaces == (
        _quarters(141.2, 0.234, 90.0, 0.6) + _quarters(168.9, 0.41, 45.0, 0.8)
    )


@pytest.mark.base
def test_the_default_home_loses_184_6_watt_to_the_sky() -> None:
    """Fails if Φ_sky of the default home is not 184.6 W: walls, roof at 45°, windows with 25.0 m² per direction, door."""
    expected = SKY_LOSS_PER_CONDUCTANCE * (
        0.5 * 141.2 * 0.234 + SKY_VIEW_FACTOR_AT_45_DEGREES * 168.9 * 0.41 + 0.5 * 25.0 * 1.3 + 0.5 * 2.1 * 1.3
    )
    sky_radiation_loss_in_watt = _model_parameters(GERMAN_SINGLE_FAMILY_HOME).sky_radiation_loss_in_watt
    assert sky_radiation_loss_in_watt == pytest.approx(expected, rel=1e-12)
    assert round(sky_radiation_loss_in_watt, 1) == 184.6


@pytest.mark.base
def test_an_upper_ceiling_row_has_no_roof_surface() -> None:
    """Fails if the ceiling under an unheated attic faces the sky (share 0)."""
    surfaces = _derivation(UPPER_CEILING_ROW).description.sky_facing_surfaces
    assert len(surfaces) == 4
    assert all(surface.tilt_angle_in_degrees == 90.0 for surface in surfaces)


@pytest.mark.base
def test_a_mixed_row_faces_the_sky_with_its_share() -> None:
    """Fails if the roof quarters of a row with both estimates do not add up to its area times its share."""
    derivation = _derivation(MIXED_ROW)
    roof = [surface for surface in derivation.description.sky_facing_surfaces if surface.tilt_angle_in_degrees == 45.0]
    assert len(roof) == 4
    assert sum(surface.area_in_m2 for surface in roof) == pytest.approx(580.0 * 530.0 / (530.0 + 395.3))


@pytest.mark.base
def test_the_wall_quarters_carry_every_exposed_sub_area() -> None:
    """Fails if the wall quarters of a row with two exposed sub-areas do not add up to Σ U_i · A_i of both."""
    derivation = _derivation(TWO_EXPOSED_WALLS_ROW)
    assert len([surface for surface in derivation.description.sky_facing_surfaces if surface.tilt_angle_in_degrees == 90.0]) == 8
    assert _sky_conductance_in_watt_per_kelvin(derivation, 90.0) == pytest.approx(114.8 * 1.4 + 28.7 * 0.35)


@pytest.mark.base
def test_a_configured_facade_area_keeps_the_rows_split() -> None:
    """Fails if a configured facade area does not have the row's share of outer wall, 141.2 of 149.9 m², and its U-value."""
    row_area_in_m2 = _derivation(GERMAN_SINGLE_FAMILY_HOME).description.wall.area_in_m2
    assert row_area_in_m2 == pytest.approx(149.9)
    walls = _derivation(GERMAN_SINGLE_FAMILY_HOME, facade_area_in_m2=200.0).description.sky_facing_surfaces[:4]
    assert walls == _quarters(141.2 * (200.0 / row_area_in_m2), 0.234, 90.0, 0.6)


@pytest.mark.base
def test_a_configured_facade_u_value_makes_the_whole_wall_an_outer_wall() -> None:
    """Fails if the sky term and the transmission describe different walls: with a configured U-value both take all 149.9 m²."""
    description = _derivation(GERMAN_SINGLE_FAMILY_HOME, facade_u_value_in_watt_per_m2_per_kelvin=0.2).description
    assert description.wall.adjustment_factor == 1.0
    assert description.sky_facing_surfaces[:4] == _quarters(description.wall.area_in_m2, 0.2, 90.0, 0.6)


@pytest.mark.base
def test_the_rows_own_areas_configured_again_change_nothing() -> None:
    """Fails if a request that states the wall and roof area of a TABULA row gets other sky-facing surfaces than the row."""
    different = []
    compared = 0
    for code in TabulaBuildingDerivation.read_housing_reference_dataframe()["Code_BuildingVariant"].unique():
        if not isinstance(code, str):
            continue
        try:
            own = _derivation(code).description
        except (ValueError, ZeroDivisionError):
            continue
        stated = _derivation(code, facade_area_in_m2=own.wall.area_in_m2, roof_area_in_m2=own.roof.area_in_m2).description
        compared += 1
        if stated.sky_facing_surfaces != own.sky_facing_surfaces:
            different.append(code)
    assert (compared, different) == (2832, [])


@pytest.mark.base
def test_a_configured_roof_u_value_keeps_the_rows_area_and_share() -> None:
    """Fails if a configured roof U-value changes the roof's area, share or tilt instead of only its U-value."""
    roof = _derivation(GERMAN_SINGLE_FAMILY_HOME, roof_u_value_in_watt_per_m2_per_kelvin=0.2).description.sky_facing_surfaces[4:]
    assert roof == _quarters(168.9, 0.2, 45.0, 0.8)


@pytest.mark.base
def test_a_configured_roof_area_on_an_upper_ceiling_row_faces_no_sky() -> None:
    """Fails if a configured roof area gives a roof surface to a row whose roof element is an upper ceiling (share 0)."""
    surfaces = _derivation(UPPER_CEILING_ROW, roof_area_in_m2=100.0).description.sky_facing_surfaces
    assert all(surface.tilt_angle_in_degrees == 90.0 for surface in surfaces)


@pytest.mark.base
def test_a_flat_roof_is_one_horizontal_plane_without_its_sub_area_of_b_0() -> None:
    """Fails if a flat roof is not one horizontal surface, or its second sub-area with b 0 counts."""
    roof = [surface for surface in _derivation(IRISH_FLAT_ROOF_ROW).description.sky_facing_surfaces if surface.tilt_angle_in_degrees != 90.0]
    assert roof == [
        SkyFacingSurfaceDescription(
            area_in_m2=605.0,
            u_value_in_watt_per_m2_per_kelvin=0.16,
            tilt_angle_in_degrees=0.0,
            azimuth_angle_in_degrees=None,
            external_shading_reduction_factor=0.8,
            solar_absorptance=None,
        )
    ]


@pytest.mark.base
def test_a_roof_facing_the_sky_without_a_known_tilt_is_refused_by_name() -> None:
    """Fails if an upper-ceiling row with a roof estimate passes, or its refusal does not name the code and the type."""
    with pytest.raises(
        UnclearRoofError,
        match=rf"^TABULA building {UPPER_CEILING_ROW_WITH_A_ROOF_ESTIMATE}: the tilt of its roof is unknown\. The row says that 100 % of the "
        r"roof faces the sky, but its Code_RoofType is 'UC', neither TR \(pitched\) nor FR \(flat\)$",
    ):
        _derivation(UPPER_CEILING_ROW_WITH_A_ROOF_ESTIMATE)


@pytest.mark.base
def test_a_roof_without_either_estimate_is_refused_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails if a roof area whose row states neither estimate passes, instead of dividing 0 by 0."""
    frame: pd.DataFrame = TabulaBuildingDerivation.read_housing_reference_dataframe().copy()
    row = frame["Code_BuildingVariant"] == GERMAN_SINGLE_FAMILY_HOME
    frame.loc[row, ["A_Estim_Roof", "A_Estim_UpperCeiling"]] = 0.0
    monkeypatch.setattr(TabulaBuildingDerivation, "_housing_reference_dataframe", frame)
    with pytest.raises(
        UnclearRoofError,
        match=rf"^TABULA building {GERMAN_SINGLE_FAMILY_HOME}: the share of its roof that faces the sky is unknown\. .* neither A_Estim_Roof nor",
    ):
        _derivation(GERMAN_SINGLE_FAMILY_HOME)


@pytest.mark.base
def test_the_report_states_the_surfaces_and_the_sky_term() -> None:
    """Fails if the building's report omits the surfaces of the description or the sky term."""
    model_parameters = _model_parameters(GERMAN_SINGLE_FAMILY_HOME)
    lines = model_parameters.sky_radiation_report_lines
    assert len(lines) == 10
    assert lines[0] == (
        "Sky-Facing Surfaces: 8 (TABULA, walls in four equal quarters south, east, north and west, also for a terraced house)"
    )
    assert lines[1] == "  35.30 m2, U 0.234 W/m2K, tilt 90 deg, azimuth 180 deg, F_sh 0.60, solar absorptance the building's"
    assert lines[-1].endswith("[W]: 184.62 (computed, not yet part of the simulation)")
