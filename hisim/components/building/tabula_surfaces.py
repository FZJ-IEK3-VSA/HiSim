"""Derivation of sky-facing opaque surfaces (wall and roof planes) from a TABULA building row.

A TABULA row splits walls and roofs into sub-areas with individual U-values and transmission adjustment factors ``b``.
Exposed wall sub-areas become four equal vertical quarters (south, east, north, west); exposed roof sub-areas, scaled
by the share of the roof element facing the sky, become four quarters at 35° for a pitched roof (``TR``) or one
horizontal plane for a flat roof (``FR``). Sub-areas against unheated spaces or the ground and ceilings under unheated
attics become planes with zero shading and sky-view reduction factors so total surface area matches the wall and roof
elements.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, List, Optional, Tuple

from hisim.components.building.description import SkyFacingSurfaceDescription
from hisim.components.building.tabula_facts import DerivedAreas, DerivedConstants, DerivedHeatTransfer

if TYPE_CHECKING:
    from hisim.components.building.config import BuildingConfig


class UnclearRoofError(ValueError):

    """Raised for a TABULA row whose roof faces the sky but which does not say how the roof lies.

    A row says so in two places: ``Code_RoofType`` names a pitched or a flat roof, and the two estimates of its roof and
    its upper-ceiling area give the share of the element that is a roof. Without them the sun on the roof and its heat
    loss to the sky cannot be computed, and a guess would look like data. The published table has 21 such rows, all with the
    roof type of an upper ceiling beside an estimated roof area: ``FR.N.SFH.10``, ``FR.N.TH.06`` to ``.08``,
    ``HU.N.SFH.03`` and ``.04`` and ``RS.N.AB.07``, each in its three variants.
    """


#: Tilt of a vertical facade plane against the horizontal, in degrees.
FACADE_TILT_IN_DEGREES: float = 90.0
#: Tilt of a horizontal roof or skylight plane against the horizontal, in degrees.
HORIZONTAL_TILT_IN_DEGREES: float = 0.0
#: Tilt of a pitched roof, in degrees (mean of TABULA rows that state solar-potential inclination).
PITCHED_ROOF_TILT_IN_DEGREES: float = 35.0
#: ``Code_RoofType`` values whose tilt is known: pitched (``TR``) and flat (``FR``).
PITCHED_ROOF_TYPE: str = "TR"
FLAT_ROOF_TYPE: str = "FR"
#: TABULA columns giving the estimated roof and upper-ceiling areas.
ESTIMATED_ROOF_AREA_COLUMN: str = "A_Estim_Roof"
ESTIMATED_UPPER_CEILING_AREA_COLUMN: str = "A_Estim_UpperCeiling"
#: Origin text for the building's report naming how TABULA walls are split.
SKY_FACING_SURFACES_ORIGIN: str = (
    "TABULA, walls in four equal quarters south, east, north and west, also for a terraced house"
)


def derive_sky_facing_surfaces(
    config: BuildingConfig,
    building_code: str,
    buildingdata_ref: Any,
    areas: DerivedAreas,
    heat_transfer: DerivedHeatTransfer,
    constants: DerivedConstants,
    *,
    vertical_azimuths: Tuple[Optional[float], ...],
    wall_element: Any,
    roof_element: Any,
    reference_area_fn: Callable[[Any, Any], float],
) -> Tuple[SkyFacingSurfaceDescription, ...]:
    """Return the wall and roof planes of one TABULA building, which absorb solar radiation and radiate to the sky.

    Raises:
        UnclearRoofError: If the roof faces the sky without a known share or ``Code_RoofType``; names the code.
    """
    surfaces: List[SkyFacingSurfaceDescription] = []
    hidden: List[SkyFacingSurfaceDescription] = []
    floor_scale = areas.scaling_factor_according_to_conditioned_living_area

    wall_args = (config, buildingdata_ref, floor_scale, wall_element, areas.facade_area_in_m2, heat_transfer.facade_u_value_in_watt_per_m2_per_kelvin, reference_area_fn)
    for area_in_m2, u_value in _parts(*wall_args, faces_outdoor_air=True):
        surfaces.extend(_equal_planes(area_in_m2, u_value, FACADE_TILT_IN_DEGREES, vertical_azimuths, constants.reduction_factor_for_external_vertical_shading))
    for area_in_m2, u_value in _parts(*wall_args, faces_outdoor_air=False):
        hidden.extend(_equal_planes(area_in_m2, u_value, FACADE_TILT_IN_DEGREES, vertical_azimuths, 0.0, sky_view_reduction_factor=0.0))

    roof_args = (config, buildingdata_ref, floor_scale, roof_element, areas.roof_area_in_m2, heat_transfer.roof_u_value_in_watt_per_m2_per_kelvin, reference_area_fn)
    roof_parts = _parts(*roof_args, faces_outdoor_air=True)
    share = _roof_share_facing_the_sky(building_code, buildingdata_ref) if roof_parts else 0.0
    if share > 0:
        roof_tilt, roof_azimuths = _roof_tilt_and_azimuths(building_code, buildingdata_ref, share, vertical_azimuths)
        for area_in_m2, u_value in roof_parts:
            surfaces.extend(_equal_planes(area_in_m2 * share, u_value, roof_tilt, roof_azimuths, constants.reduction_factor_for_external_horizontal_shading))

    hidden_roof_parts = [(area_in_m2 * (1 - share), u_value) for area_in_m2, u_value in roof_parts if share < 1]
    for area_in_m2, u_value in hidden_roof_parts + _parts(*roof_args, faces_outdoor_air=False):
        hidden.extend(_equal_planes(area_in_m2, u_value, HORIZONTAL_TILT_IN_DEGREES, (None,), 0.0, sky_view_reduction_factor=0.0))
    return tuple(surfaces + hidden)


def _roof_tilt_and_azimuths(
    building_code: str, buildingdata_ref: Any, share_facing_the_sky: float, vertical_azimuths: Tuple[Optional[float], ...]
) -> Tuple[float, Tuple[Optional[float], ...]]:
    """Return the tilt of the roof and the azimuths of its planes: four planes of a pitched roof, one of a flat one."""
    roof_type = str(buildingdata_ref["Code_RoofType"].values[0])
    if roof_type == PITCHED_ROOF_TYPE:
        return PITCHED_ROOF_TILT_IN_DEGREES, vertical_azimuths
    if roof_type == FLAT_ROOF_TYPE:
        return HORIZONTAL_TILT_IN_DEGREES, (None,)
    raise UnclearRoofError(
        f"TABULA building {building_code}: the tilt of its roof is unknown. The row says that {100 * share_facing_the_sky:.0f} % of the "
        f"roof faces the sky, but its Code_RoofType is {roof_type!r}, neither {PITCHED_ROOF_TYPE} (pitched) nor "
        f"{FLAT_ROOF_TYPE} (flat)"
    )


def _parts(
    config: BuildingConfig,
    buildingdata_ref: Any,
    floor_scaling_factor: float,
    element: Any,
    area_in_m2: float,
    u_value_in_watt_per_m2_per_kelvin: float,
    reference_area_fn: Callable[[Any, Any], float],
    *,
    faces_outdoor_air: bool,
) -> List[Tuple[float, float]]:
    """Return the area [m2] and U-value [W/(m2 K)] of each part of a wall or roof element that faces outdoor air, or does not."""
    if getattr(config, element.configured_u_value_field) is not None:
        parts = [(area_in_m2, u_value_in_watt_per_m2_per_kelvin)] if faces_outdoor_air else []
    else:
        area_is_configured = getattr(config, element.configured_area_field) is not None
        scaling_factor = area_in_m2 / reference_area_fn(buildingdata_ref, element) if area_is_configured else floor_scaling_factor
        parts = [
            (float(buildingdata_ref[area_column].values[0]) * scaling_factor, float(buildingdata_ref[u_value_column].values[0]))
            for area_column, u_value_column, adjustment_column in zip(
                element.area_columns, element.u_value_columns, element.transmission_adjustment_columns, strict=True
            )
            if (float(buildingdata_ref[adjustment_column].values[0]) >= 1) is faces_outdoor_air
        ]
    return [(part_area_in_m2, part_u_value) for part_area_in_m2, part_u_value in parts if part_area_in_m2 > 0]


def _roof_share_facing_the_sky(building_code: str, buildingdata_ref: Any) -> float:
    """Return the share of the roof element that is the roof itself rather than an upper ceiling under an attic."""
    roof_estimate_in_m2 = float(buildingdata_ref[ESTIMATED_ROOF_AREA_COLUMN].values[0])
    upper_ceiling_estimate_in_m2 = float(buildingdata_ref[ESTIMATED_UPPER_CEILING_AREA_COLUMN].values[0])
    if not roof_estimate_in_m2 + upper_ceiling_estimate_in_m2 > 0:
        raise UnclearRoofError(
            f"TABULA building {building_code}: the share of its roof that faces the sky is unknown. The roof has an "
            f"area, but the row states neither {ESTIMATED_ROOF_AREA_COLUMN} nor {ESTIMATED_UPPER_CEILING_AREA_COLUMN}"
        )
    return roof_estimate_in_m2 / (roof_estimate_in_m2 + upper_ceiling_estimate_in_m2)


def _equal_planes(
    area_in_m2: float,
    u_value_in_watt_per_m2_per_kelvin: float,
    tilt_angle_in_degrees: float,
    azimuths_in_degrees: Tuple[Optional[float], ...],
    external_shading_reduction_factor: float,
    sky_view_reduction_factor: float = 1.0,
) -> List[SkyFacingSurfaceDescription]:
    """Return one sky-facing surface per azimuth, each with an equal share of the area and the other given values."""
    return [
        SkyFacingSurfaceDescription(
            area_in_m2=area_in_m2 / len(azimuths_in_degrees),
            u_value_in_watt_per_m2_per_kelvin=u_value_in_watt_per_m2_per_kelvin,
            tilt_angle_in_degrees=tilt_angle_in_degrees,
            azimuth_angle_in_degrees=azimuth_in_degrees,
            external_shading_reduction_factor=external_shading_reduction_factor,
            sky_view_reduction_factor=sky_view_reduction_factor,
            solar_absorptance=None,
        )
        for azimuth_in_degrees in azimuths_in_degrees
    ]
