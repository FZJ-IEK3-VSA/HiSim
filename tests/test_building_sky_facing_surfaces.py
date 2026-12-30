"""The TABULA building derivation's sky-facing surfaces and the sky term on named rows.

The walls of a row become four equal quarters per exposed sub-area, the roof as far as it faces the sky four quarters at 35°
(TR) or one horizontal plane (FR), the walls shaded by ``F_sh_vert`` and the roof by ``F_sh_hor``. A configured area keeps
the row's share of exposed wall and roof; a configured U-value counts the whole element with b = 1, as the transmission
does. A roof that faces the sky without a known tilt or share is refused by name. The surfaces are part of the description,
from which the model parameters compute the sky term, adding the solar windows with their area per direction and the door,
with the four radiation values of the configuration; an element whose R_se · U exceeds 1 is refused.
"""

import dataclasses
import math
from typing import Any, Dict, Optional

import pandas as pd
import pytest

from hisim.components.building import BuildingConfig, BuildingModelParameters, SkyFacingSurfaceDescription, UnclearRoofError
from hisim.components.building.envelope import EnvelopeRadiationParameters
from hisim.components.building.preparation import SolarGainsStep
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.config import ComponentID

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

#: F_r at the 35° of a pitched roof, (1 + cos 35°) / 2.
SKY_VIEW_FACTOR_OF_A_PITCHED_ROOF = (1.0 + math.cos(math.radians(35.0))) / 2.0
#: R_se · h_r · Δθ_er with the default values, in W per W/K.
SKY_LOSS_PER_CONDUCTANCE = 0.04 * 4.5 * 11.0


def _derivation(building_code: str, **overrides: Any) -> TabulaBuildingDerivation:
    """Return the TABULA building derivation of a code at its row's floor area, with configuration overrides."""
    config = BuildingConfig.for_tabula_code("Building", building_code=building_code)
    return TabulaBuildingDerivation(dataclasses.replace(config, **overrides))


def _model_parameters(building_code: str, **overrides: Any) -> BuildingModelParameters:
    """Return the model parameters of a code at its row's floor area, with a heating reference temperature and overrides."""
    config = BuildingConfig.for_tabula_code("Building", building_code=building_code)
    return dataclasses.replace(config, heating_reference_temperature_in_celsius=-7.0, **overrides).model_parameters()


def _quarters(area_in_m2: float, u_value: float, tilt: float, shading: float, sky_view: float = 1.0) -> tuple:
    """Return the four expected quarters of an area at south, east, north and west with the building's absorptance."""
    return tuple(
        SkyFacingSurfaceDescription(
            area_in_m2=area_in_m2 / 4,
            u_value_in_watt_per_m2_per_kelvin=u_value,
            tilt_angle_in_degrees=tilt,
            azimuth_angle_in_degrees=azimuth,
            external_shading_reduction_factor=shading,
            sky_view_reduction_factor=sky_view,
            solar_absorptance=None,
        )
        for azimuth in (180.0, 90.0, 0.0, 270.0)
    )


#: The second wall of the default German home, 8.7 m² against an unheated space: neither sun nor sky.
WALL_AGAINST_AN_UNHEATED_SPACE = _quarters(8.7, 0.213, 90.0, 0.0, sky_view=0.0)


def _hidden_plane(area_in_m2: float, u_value: float) -> SkyFacingSurfaceDescription:
    """Return the expected horizontal plane of a part of the roof element without sun and sky."""
    return SkyFacingSurfaceDescription(
        area_in_m2=area_in_m2,
        u_value_in_watt_per_m2_per_kelvin=u_value,
        tilt_angle_in_degrees=0.0,
        azimuth_angle_in_degrees=None,
        external_shading_reduction_factor=0.0,
        sky_view_reduction_factor=0.0,
        solar_absorptance=None,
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
    """Fails if wall 2 (b 0) gets sun or sky or is left out, a quarter is missing or misplaced, or a surface states an absorptance of its own."""
    assert _derivation(GERMAN_SINGLE_FAMILY_HOME).description.sky_facing_surfaces == (
        _quarters(141.2, 0.234, 90.0, 0.6) + _quarters(168.9, 0.41, 35.0, 0.8) + WALL_AGAINST_AN_UNHEATED_SPACE
    )


@pytest.mark.base
def test_the_default_home_loses_192_watt_to_the_sky() -> None:
    """Fails if Φ_sky of the default home is not 192.3 W: walls, roof at 35°, windows with 25.0 m² per direction, door."""
    expected = SKY_LOSS_PER_CONDUCTANCE * (
        0.5 * 141.2 * 0.234 + SKY_VIEW_FACTOR_OF_A_PITCHED_ROOF * 168.9 * 0.41 + 0.5 * 25.0 * 1.3 + 0.5 * 2.1 * 1.3
    )
    sky_radiation_loss_in_watt = _model_parameters(GERMAN_SINGLE_FAMILY_HOME).sky_radiation_loss_in_watt
    assert sky_radiation_loss_in_watt == pytest.approx(expected, rel=1e-12)
    assert round(sky_radiation_loss_in_watt, 1) == 192.3


@pytest.mark.base
def test_a_building_that_states_no_radiation_value_uses_the_defaults() -> None:
    """Fails if a building that states no radiation value computes with other values than α 0.6, 11 K, 0.04 and 4.5."""
    radiation = BuildingConfig.for_tabula_code("Building", building_code=GERMAN_SINGLE_FAMILY_HOME).envelope_radiation_parameters()
    assert radiation == EnvelopeRadiationParameters(
        opaque_solar_absorptance=0.6,
        sky_temperature_difference_in_kelvin=11.0,
        external_surface_resistance_in_m2_kelvin_per_watt=0.04,
        external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin=4.5,
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("field_name", "value", "error", "text"),
    [
        ("opaque_solar_absorptance", 1.1, ValueError, r"in \[0, 1\]"),
        ("opaque_solar_absorptance", -0.1, ValueError, r"in \[0, 1\]"),
        ("sky_temperature_difference_in_kelvin", -1.0, ValueError, ">= 0"),
        ("external_surface_resistance_in_m2_kelvin_per_watt", math.inf, ValueError, "finite"),
        ("external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin", True, TypeError, "a number"),
    ],
)
def test_a_radiation_value_out_of_range_is_refused_by_the_configuration(field_name: str, value: Any, error: type, text: str) -> None:
    """Fails if a radiation value that is no finite number in its range passes, or the refusal does not name it."""
    config = BuildingConfig.for_tabula_code("Building", building_code=GERMAN_SINGLE_FAMILY_HOME)
    with pytest.raises(error, match=rf"^BuildingConfig of 'Building'\.{field_name} must .*{text}"):
        dataclasses.replace(config, **{field_name: value})


@pytest.mark.base
def test_the_sky_term_follows_the_configured_values() -> None:
    """Fails if Δθ_er = 0 leaves a sky term, R_se or h_r do not scale it, or α changes it (the sky term has no α)."""
    default = _model_parameters(GERMAN_SINGLE_FAMILY_HOME).sky_radiation_loss_in_watt
    assert _model_parameters(GERMAN_SINGLE_FAMILY_HOME, sky_temperature_difference_in_kelvin=0.0).sky_radiation_loss_in_watt == 0.0
    resistance = _model_parameters(GERMAN_SINGLE_FAMILY_HOME, external_surface_resistance_in_m2_kelvin_per_watt=0.05)
    assert resistance.sky_radiation_loss_in_watt == pytest.approx(default * 1.25)
    coefficient = _model_parameters(GERMAN_SINGLE_FAMILY_HOME, external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin=9.0)
    assert coefficient.sky_radiation_loss_in_watt == pytest.approx(default * 2.0)
    assert _model_parameters(GERMAN_SINGLE_FAMILY_HOME, opaque_solar_absorptance=0.0).sky_radiation_loss_in_watt == default


@pytest.mark.base
@pytest.mark.parametrize("value", [0, 1])
def test_a_radiation_value_is_stored_as_a_float(value: int) -> None:
    """Fails if an integer stays one: a record writes 1 and 1.0 differently, so a repeated run would not give the same record."""
    config = BuildingConfig.for_tabula_code("Building", building_code=GERMAN_SINGLE_FAMILY_HOME)
    stated: Dict[str, Any] = dict.fromkeys(EnvelopeRadiationParameters.RANGES, value)
    stored = dataclasses.replace(config, **stated)
    assert [type(getattr(stored, field_name)) for field_name in EnvelopeRadiationParameters.RANGES] == [float] * 4


@pytest.mark.base
@pytest.mark.parametrize(
    ("changed_u_values", "resistance_in_m2_kelvin_per_watt", "named"),
    [
        ({}, 0.75, None),  # the windows and the door, U 1.3, pass on 97.5 %
        ({}, 0.8, r"1\.04\d* of the windows"),
        ({"door": 1.0, "window": 1.0}, 1.0, None),  # exactly the whole
        ({"window": 0.5}, 0.8, r"1\.04\d* of the door"),
        ({"door": 0.1, "window": 0.1}, 4.0, r"1\.64 of a wall or roof plane"),  # the roof, U 0.41
    ],
)
def test_an_element_that_would_pass_on_more_than_it_receives_is_refused(
    changed_u_values: dict, resistance_in_m2_kelvin_per_watt: float, named: Optional[str]
) -> None:
    """Fails if a wall, roof, window or door with R_se · U above 1 passes, or one with exactly 1 is refused.

    Without the check of the windows, R_se = 2 m²K/W is accepted for this house although 260 % of the windows' heat to the
    sky would then come from the inside.
    """
    description = _model_parameters(GERMAN_SINGLE_FAMILY_HOME).description
    changed = {
        name: dataclasses.replace(getattr(description, name), u_value_in_watt_per_m2_per_kelvin=u_value) for name, u_value in changed_u_values.items()
    }
    description = dataclasses.replace(description, **changed)
    radiation = EnvelopeRadiationParameters(external_surface_resistance_in_m2_kelvin_per_watt=resistance_in_m2_kelvin_per_watt)
    if named is None:
        BuildingModelParameters.refuse_an_inward_share_above_one(description, radiation)
        return
    with pytest.raises(ValueError, match=rf"^R_se \* U = {named} .* exceeds 1.*building: TABULA {GERMAN_SINGLE_FAMILY_HOME}"):
        BuildingModelParameters.refuse_an_inward_share_above_one(description, radiation)


@pytest.mark.base
def test_the_model_parameters_and_the_preparation_refuse_such_an_element() -> None:
    """Fails if one of the two callers of the check forgets it: a run would compute a year of gains before it is refused."""
    config = dataclasses.replace(
        BuildingConfig.for_tabula_code("Building", building_code=GERMAN_SINGLE_FAMILY_HOME),
        heating_reference_temperature_in_celsius=-7.0,
        external_surface_resistance_in_m2_kelvin_per_watt=2.0,
    )
    for refuses in (BuildingConfig.model_parameters, SolarGainsStep.solar_geometries_of):
        with pytest.raises(ValueError, match="of the windows .* exceeds 1"):
            refuses(config)


@pytest.mark.base
def test_the_ceiling_under_an_attic_is_a_plane_without_sun_and_sky() -> None:
    """Fails if the ceiling under an unheated attic (share 0) faces the sky or is left out."""
    description = _derivation(UPPER_CEILING_ROW).description
    *walls, ceiling = description.sky_facing_surfaces
    assert ceiling == _hidden_plane(description.roof.area_in_m2, description.roof.u_value_in_watt_per_m2_per_kelvin)
    assert [(wall.tilt_angle_in_degrees, wall.sky_view_reduction_factor) for wall in walls] == [(90.0, 1.0)] * 4


@pytest.mark.base
def test_a_mixed_row_faces_the_sky_with_its_share() -> None:
    """Fails if the roof quarters of a row with both estimates do not add up to its area times its share."""
    derivation = _derivation(MIXED_ROW)
    roof = [surface for surface in derivation.description.sky_facing_surfaces if surface.tilt_angle_in_degrees == 35.0]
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
    assert description.wall.area_in_m2 == pytest.approx(149.9)
    assert description.sky_facing_surfaces[:4] == _quarters(description.wall.area_in_m2, 0.2, 90.0, 0.6)


@pytest.mark.base
def test_the_rows_own_areas_configured_again_change_nothing() -> None:
    """Fails if a request that states the wall and roof area of a TABULA row gets other sky-facing surfaces than the row.

    Every tenth row is compared: neighbouring rows differ in little more than their U-values, and all of them take ten times as long.
    """
    different = []
    compared = 0
    for code in TabulaBuildingDerivation.read_housing_reference_dataframe()["Code_BuildingVariant"].unique()[::10]:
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
    assert not different
    assert compared > 250


@pytest.mark.base
def test_a_configured_roof_u_value_keeps_the_rows_area_and_share() -> None:
    """Fails if a configured roof U-value changes the roof's area, share or tilt instead of only its U-value."""
    roof = _derivation(GERMAN_SINGLE_FAMILY_HOME, roof_u_value_in_watt_per_m2_per_kelvin=0.2).description.sky_facing_surfaces[4:8]
    assert roof == _quarters(168.9, 0.2, 35.0, 0.8)


@pytest.mark.base
def test_a_configured_roof_area_on_an_upper_ceiling_row_faces_no_sky() -> None:
    """Fails if a configured roof area gives a roof surface to a row whose roof element is an upper ceiling (share 0)."""
    surfaces = _derivation(UPPER_CEILING_ROW, roof_area_in_m2=100.0).description.sky_facing_surfaces
    assert [(surface.area_in_m2, surface.sky_view_reduction_factor) for surface in surfaces if surface.tilt_angle_in_degrees != 90.0] == [(100.0, 0.0)]


@pytest.mark.base
def test_a_flat_roof_is_one_horizontal_plane_without_its_sub_area_of_b_0() -> None:
    """Fails if a flat roof is not one horizontal surface, or its second sub-area with b 0 gets sun or sky."""
    roof = [surface for surface in _derivation(IRISH_FLAT_ROOF_ROW).description.sky_facing_surfaces if surface.tilt_angle_in_degrees != 90.0]
    assert roof == [
        SkyFacingSurfaceDescription(
            area_in_m2=605.0,
            u_value_in_watt_per_m2_per_kelvin=0.16,
            tilt_angle_in_degrees=0.0,
            azimuth_angle_in_degrees=None,
            external_shading_reduction_factor=0.8,
            sky_view_reduction_factor=1.0,
            solar_absorptance=None,
        ),
        _hidden_plane(259.0, 0.16),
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
@pytest.mark.parametrize("estimate_in_m2", [0.0, math.nan])
def test_a_roof_without_either_estimate_is_refused_by_name(monkeypatch: pytest.MonkeyPatch, estimate_in_m2: float) -> None:
    """Fails if a roof area whose row states neither estimate passes, instead of dividing 0 by 0."""
    frame: pd.DataFrame = TabulaBuildingDerivation.read_housing_reference_dataframe().copy()
    row = frame["Code_BuildingVariant"] == GERMAN_SINGLE_FAMILY_HOME
    frame.loc[row, ["A_Estim_Roof", "A_Estim_UpperCeiling"]] = estimate_in_m2
    monkeypatch.setattr(TabulaBuildingDerivation, "_housing_reference_dataframe", frame)
    with pytest.raises(
        UnclearRoofError,
        match=rf"^TABULA building {GERMAN_SINGLE_FAMILY_HOME}: the share of its roof that faces the sky is unknown\. .* neither A_Estim_Roof nor",
    ):
        _derivation(GERMAN_SINGLE_FAMILY_HOME)


@pytest.mark.base
def test_the_report_states_the_surfaces_and_the_sky_term() -> None:
    """Fails if the building's report omits the surfaces of the description, the sky term or what the heated zone loses of it."""
    model_parameters = _model_parameters(GERMAN_SINGLE_FAMILY_HOME)
    lines = model_parameters.sky_radiation_report_lines
    assert len(lines) == 15
    assert lines[0] == (
        "Sky-Facing Surfaces: 12 (TABULA, walls in four equal quarters south, east, north and west, also for a terraced house)"
    )
    assert lines[1] == "  35.30 m2, U 0.234 W/m2K, tilt 90 deg, azimuth 180 deg, F_sh 0.60, sky view 1.00, solar absorptance the building's"
    assert lines[9] == "  2.17 m2, U 0.213 W/m2K, tilt 90 deg, azimuth 180 deg, F_sh 0.00, sky view 0.00, solar absorptance the building's"
    assert lines[-2].endswith("[W]: 192.30")
    assert lines[-1].endswith("[W]: 190.83")


@pytest.mark.base
def test_the_producer_gets_each_surface_as_its_plane_and_shaded_collecting_area() -> None:
    """Fails if a surface reaches the solar-gains producer on another plane or without F_sh · α · R_se · U · A.

    α and R_se reach the cache key through this area, the building's name does not.
    """
    model_parameters = _model_parameters(GERMAN_SINGLE_FAMILY_HOME)
    geometries = model_parameters.opaque_surface_geometries()
    surfaces = model_parameters.description.sky_facing_surfaces
    assert [(geometry.tilt_angle_in_degrees, geometry.azimuth_angle_in_degrees) for geometry in geometries] == [
        (surface.tilt_angle_in_degrees, surface.azimuth_angle_in_degrees) for surface in surfaces
    ]
    # South wall quarter: F_sh_vert 0.6, α 0.6, R_se 0.04, U 0.234, 141.2 m² / 4; south roof quarter: F_sh_hor 0.8, U 0.41,
    # 168.9 m² / 4.
    assert geometries[0].shaded_collecting_area_in_m2 == pytest.approx(0.6 * 0.6 * 0.04 * 0.234 * 35.3)
    assert geometries[4].shaded_collecting_area_in_m2 == pytest.approx(0.8 * 0.6 * 0.04 * 0.41 * 168.9 / 4)
    halved = _model_parameters(GERMAN_SINGLE_FAMILY_HOME, opaque_solar_absorptance=0.3).opaque_surface_geometries()
    doubled = _model_parameters(GERMAN_SINGLE_FAMILY_HOME, external_surface_resistance_in_m2_kelvin_per_watt=0.08).opaque_surface_geometries()
    assert halved[0].shaded_collecting_area_in_m2 == pytest.approx(geometries[0].shaded_collecting_area_in_m2 / 2)
    assert doubled[0].shaded_collecting_area_in_m2 == pytest.approx(geometries[0].shaded_collecting_area_in_m2 * 2)
    # What hides the sky from a wall does not shade it from the sun.
    hidden = dataclasses.replace(model_parameters.description, sky_facing_surfaces=(dataclasses.replace(surfaces[0], sky_view_reduction_factor=0.5),))
    [half_hidden] = BuildingModelParameters.opaque_surface_geometries_of_description(hidden, EnvelopeRadiationParameters())
    assert half_hidden.shaded_collecting_area_in_m2 == pytest.approx(geometries[0].shaded_collecting_area_in_m2)
    renamed = _model_parameters(GERMAN_SINGLE_FAMILY_HOME, component_id=ComponentID(name="AnotherHouse"))
    assert renamed.opaque_surface_geometries() == geometries


@pytest.mark.base
def test_a_surface_that_states_its_own_absorptance_keeps_it_in_the_collecting_areas() -> None:
    """A dark roof beside walls of the building's value: only the roof's area is computed with its own 0.9."""
    description = _model_parameters(GERMAN_SINGLE_FAMILY_HOME).description
    wall, roof = description.sky_facing_surfaces[0], description.sky_facing_surfaces[4]
    described = dataclasses.replace(description, sky_facing_surfaces=(wall, dataclasses.replace(roof, solar_absorptance=0.9)))

    of_the_wall, of_the_roof = BuildingModelParameters.opaque_surface_geometries_of_description(described, EnvelopeRadiationParameters())

    assert of_the_wall.shaded_collecting_area_in_m2 == pytest.approx(0.6 * 0.6 * 0.04 * 0.234 * 35.3)
    assert of_the_roof.shaded_collecting_area_in_m2 == pytest.approx(0.8 * 0.9 * 0.04 * 0.41 * 168.9 / 4)
