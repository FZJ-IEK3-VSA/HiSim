"""Derivation of sky-facing opaque surfaces (wall and roof planes) from a TABULA building row.

A TABULA row splits walls and roofs into sub-areas with individual U-values and transmission adjustment factors ``b``.
Exposed wall sub-areas become four equal vertical quarters (south, east, north, west); exposed roof sub-areas, scaled
by the share of the roof element facing the sky, become four quarters at 35° for a pitched roof (``TR``) or one
horizontal plane for a flat roof (``FR``). Sub-areas against unheated spaces or the ground and ceilings under unheated
attics become planes with zero shading and sky-view reduction factors so total surface area matches the wall and roof
elements.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, ClassVar, List, Mapping, Optional, Tuple

from hisim.components.building.description import ElementOrigin, SkyFacingSurfaceDescription
from hisim.components.building.tabula_facts import DerivedAreas, DerivedConstants, DerivedHeatTransfer, EnvelopeElement


class UnclearRoofError(ValueError):

    """Raised for a TABULA row whose roof faces the sky but which does not say how the roof lies.

    A row says so in two places: ``Code_RoofType`` names a pitched or a flat roof, and the two estimates of its roof and
    its upper-ceiling area give the share of the element that is a roof. Without them the sun on the roof and its heat
    loss to the sky cannot be computed, and a guess would look like data. The published table has 21 such rows, all with the
    roof type of an upper ceiling beside an estimated roof area: ``FR.N.SFH.10``, ``FR.N.TH.06`` to ``.08``,
    ``HU.N.SFH.03`` and ``.04`` and ``RS.N.AB.07``, each in its three variants.
    """


class TabulaSkyFacingSurfaces:
    """The wall and roof planes of a TABULA building, derived from its row.

    :meth:`of` returns them; the constants say how the planes lie, which the row does not state in full.
    """

    #: The tilt against the horizontal, in degrees, of a facade with its windows and walls, and of a roof light and a
    #: flat roof.
    FACADE_TILT_IN_DEGREES: ClassVar[float] = 90.0
    HORIZONTAL_TILT_IN_DEGREES: ClassVar[float] = 0.0
    #: The azimuth in degrees of the four directions a facade or a plane of a pitched roof faces, 180 being south.
    FACADE_AZIMUTHS_IN_DEGREES: ClassVar[Mapping[str, float]] = MappingProxyType({"South": 180.0, "East": 90.0, "North": 0.0, "West": 270.0})
    #: The tilt of a pitched roof, in degrees; no row states it. It is the mean of the TABULA houses that state one for
    #: their solar panels: of the 289 houses with ``Code_RoofType`` TR, 34 have an ``Inclination_SolarPotential_1`` or
    #: ``_2`` between 0° and 90° (FR 14, NO 13, DE 4), 34.7° in the mean and 30° in the median. The tilt gives the
    #: direction to the sun and the sky only; the roof's area is the row's.
    PITCHED_ROOF_TILT_IN_DEGREES: ClassVar[float] = 35.0
    #: The values of the row's ``Code_RoofType`` whose tilt is known: a pitched and a flat roof.
    PITCHED_ROOF_TYPE: ClassVar[str] = "TR"
    FLAT_ROOF_TYPE: ClassVar[str] = "FR"
    #: The TABULA columns of the estimated roof area and the estimated upper-ceiling area, which give the share of the
    #: roof element that faces the sky.
    ESTIMATED_ROOF_AREA_COLUMN: ClassVar[str] = "A_Estim_Roof"
    ESTIMATED_UPPER_CEILING_AREA_COLUMN: ClassVar[str] = "A_Estim_UpperCeiling"
    #: Where the sky-facing surfaces of a TABULA building come from, for the building's report: the walls in four equal
    #: quarters also for a terraced house, whose two free facades TABULA does not orient.
    ORIGIN: ClassVar[str] = "TABULA, walls in four equal quarters south, east, north and west, also for a terraced house"

    @classmethod
    def of(
        cls,
        building_code: str,
        buildingdata_ref: Any,
        areas: DerivedAreas,
        heat_transfer: DerivedHeatTransfer,
        constants: DerivedConstants,
        *,
        wall_element: EnvelopeElement,
        roof_element: EnvelopeElement,
    ) -> Tuple[SkyFacingSurfaceDescription, ...]:
        """Return the wall and roof planes of the building, which absorb solar radiation and radiate heat to the sky.

        Each exposed part of the walls becomes four equal quarters, vertical, facing south, east, north and west, the
        planes of the row's windows, shaded by ``F_sh_vert``. Each exposed part of the roof, times the share of the roof
        that faces the sky, becomes four equal quarters at 35° for a pitched roof or one horizontal plane for a flat
        roof, shaded by ``F_sh_hor``. The rest of the two elements follows with the reduction factors 0, because neither sun
        nor sky reaches it: the parts of the walls against an unheated space or the ground as four quarters, the ceiling
        under an unheated attic and such parts of the roof as one horizontal plane. So the areas add up to those of the wall
        and the roof. For example, the default German house has 141.2 m² of outer wall and 8.7 m² without sun.

        No surface states a solar absorptance, so each takes the building's. The windows and the door radiate to the sky
        without being surfaces, and the floor never faces the sky.

        Args:
            building_code: The TABULA code of the building, which a refusal names.
            buildingdata_ref: The one-row table of its code.
            areas: The derived areas and scaling factors.
            heat_transfer: The derived U-values and where they came from.
            constants: The derived shading factors.
            wall_element: The descriptor of the walls.
            roof_element: The descriptor of the roof.

        Raises:
            UnclearRoofError: If the roof faces the sky but the row states neither area estimate, or a ``Code_RoofType`` other
                than TR and FR; the message names the code.
        """
        surfaces: List[SkyFacingSurfaceDescription] = []
        hidden: List[SkyFacingSurfaceDescription] = []
        azimuths_in_degrees = tuple(cls.FACADE_AZIMUTHS_IN_DEGREES.values())
        wall = (buildingdata_ref, wall_element, areas.facade_scaling_factor, areas.facade_area_in_m2,
                heat_transfer.facade_u_value_in_watt_per_m2_per_kelvin, heat_transfer.element_origins.wall)
        for area_in_m2, u_value in cls._parts(*wall, faces_outdoor_air=True):
            surfaces.extend(
                cls._equal_planes(area_in_m2, u_value, cls.FACADE_TILT_IN_DEGREES, azimuths_in_degrees, constants.reduction_factor_for_external_vertical_shading)
            )
        for area_in_m2, u_value in cls._parts(*wall, faces_outdoor_air=False):
            hidden.extend(cls._equal_planes(area_in_m2, u_value, cls.FACADE_TILT_IN_DEGREES, azimuths_in_degrees, 0.0, sky_view_reduction_factor=0.0))
        roof = (buildingdata_ref, roof_element, areas.roof_scaling_factor, areas.roof_area_in_m2,
                heat_transfer.roof_u_value_in_watt_per_m2_per_kelvin, heat_transfer.element_origins.roof)
        roof_parts = cls._parts(*roof, faces_outdoor_air=True)
        share = cls._roof_share_facing_the_sky(building_code, buildingdata_ref) if roof_parts else 0.0
        if share > 0:
            roof_tilt, roof_azimuths = cls._roof_tilt_and_azimuths(building_code, buildingdata_ref, share)
            for area_in_m2, u_value in roof_parts:
                surfaces.extend(
                    cls._equal_planes(area_in_m2 * share, u_value, roof_tilt, roof_azimuths, constants.reduction_factor_for_external_horizontal_shading)
                )
        hidden_roof_parts = [(area_in_m2 * (1 - share), u_value) for area_in_m2, u_value in roof_parts if share < 1]
        for area_in_m2, u_value in hidden_roof_parts + cls._parts(*roof, faces_outdoor_air=False):
            hidden.extend(cls._equal_planes(area_in_m2, u_value, cls.HORIZONTAL_TILT_IN_DEGREES, (None,), 0.0, sky_view_reduction_factor=0.0))
        return tuple(surfaces + hidden)

    @classmethod
    def _roof_tilt_and_azimuths(
        cls, building_code: str, buildingdata_ref: Any, share_facing_the_sky: float
    ) -> Tuple[float, Tuple[Optional[float], ...]]:
        """Return the tilt of the roof and the azimuths of its planes: four planes of a pitched roof, one of a flat one.

        Args:
            building_code: The TABULA code of the building, for the message.
            buildingdata_ref: The one-row table of its code.
            share_facing_the_sky: The share of the roof element that faces the sky, for the message.

        Raises:
            UnclearRoofError: If the row's ``Code_RoofType`` is neither TR nor FR; the message names the code.
        """
        roof_type = str(buildingdata_ref["Code_RoofType"].values[0])
        if roof_type == cls.PITCHED_ROOF_TYPE:
            return cls.PITCHED_ROOF_TILT_IN_DEGREES, tuple(cls.FACADE_AZIMUTHS_IN_DEGREES.values())
        if roof_type == cls.FLAT_ROOF_TYPE:
            return cls.HORIZONTAL_TILT_IN_DEGREES, (None,)
        raise UnclearRoofError(
            f"TABULA building {building_code}: the tilt of its roof is unknown. The row says that {100 * share_facing_the_sky:.0f} % of the "
            f"roof faces the sky, but its Code_RoofType is {roof_type!r}, neither {cls.PITCHED_ROOF_TYPE} (pitched) nor "
            f"{cls.FLAT_ROOF_TYPE} (flat)"
        )

    @staticmethod
    def _parts(
        buildingdata_ref: Any,
        element: EnvelopeElement,
        scaling_factor: float,
        area_in_m2: float,
        u_value_in_watt_per_m2_per_kelvin: float,
        origin: ElementOrigin,
        *,
        faces_outdoor_air: bool,
    ) -> List[Tuple[float, float]]:
        """Return the area [m2] and U-value [W/(m2 K)] of each part of a wall or roof element that faces the outdoor air, or does not.

        The parts describe the same wall or roof as the transmission does. A TABULA row splits an element into
        sub-areas, each with a U-value and an adjustment factor b; a sub-area faces the outdoor air when its b is 1,
        and lies against an unheated space or the ground when it is less.

        * Nothing configured: each sub-area is a part, scaled with the floor area.
        * A configured area replaces the row's total and keeps its split, as the transmission keeps the row's mean
          U-value and factor. For example, a row with 141.2 m² of outer wall and 8.7 m² against an unheated space has
          94.2 % outer wall, so a configured wall of 200 m² has 188.4 m² of it.
        * A configured U-value describes one uniform element with b = 1, as the transmission takes it. So the whole
          area is one part that faces the outdoor air.

        A part without area is left out.

        Args:
            buildingdata_ref: The one-row table of its code.
            element: The wall or roof descriptor.
            scaling_factor: What the row's sub-areas of the element are multiplied with.
            area_in_m2: The element's area as the transmission uses it.
            u_value_in_watt_per_m2_per_kelvin: The element's U-value as the transmission uses it.
            origin: Where the transmission took the element's U-value and factor from.
            faces_outdoor_air: Whether to return the parts that face the outdoor air, or the others.

        Returns:
            The parts in the order of the descriptor's sub-areas; empty if none.
        """
        if not origin.adjustment_factor_from_tabula_row:  # a configured U-value
            parts = [(area_in_m2, u_value_in_watt_per_m2_per_kelvin)] if faces_outdoor_air else []
        else:
            # A row without any area of the element never gets here: its mean U-value is 0 / 0, which the transmission refuses.
            parts = [
                (float(buildingdata_ref[area_column].values[0]) * scaling_factor, float(buildingdata_ref[u_value_column].values[0]))
                for area_column, u_value_column, adjustment_column in zip(
                    element.area_columns, element.u_value_columns, element.transmission_adjustment_columns, strict=True
                )
                if (float(buildingdata_ref[adjustment_column].values[0]) >= 1) is faces_outdoor_air
            ]
        return [(part_area_in_m2, part_u_value) for part_area_in_m2, part_u_value in parts if part_area_in_m2 > 0]

    @classmethod
    def _roof_share_facing_the_sky(cls, building_code: str, buildingdata_ref: Any) -> float:
        """Return the share of the roof element that is the roof itself rather than an upper ceiling under an attic.

        The share is ``A_Estim_Roof / (A_Estim_Roof + A_Estim_UpperCeiling)``: 1 where the attic is heated or absent,
        0 where the roof element is the ceiling under an unheated attic, in between for a row that has both.

        Raises:
            UnclearRoofError: If the row states neither estimate, so the share is 0 / 0; the message names the code.
        """
        roof_estimate_in_m2 = float(buildingdata_ref[cls.ESTIMATED_ROOF_AREA_COLUMN].values[0])
        upper_ceiling_estimate_in_m2 = float(buildingdata_ref[cls.ESTIMATED_UPPER_CEILING_AREA_COLUMN].values[0])
        if not roof_estimate_in_m2 + upper_ceiling_estimate_in_m2 > 0:  # also an empty cell of the row
            raise UnclearRoofError(
                f"TABULA building {building_code}: the share of its roof that faces the sky is unknown. The roof has an "
                f"area, but the row states neither {cls.ESTIMATED_ROOF_AREA_COLUMN} nor {cls.ESTIMATED_UPPER_CEILING_AREA_COLUMN}"
            )
        return roof_estimate_in_m2 / (roof_estimate_in_m2 + upper_ceiling_estimate_in_m2)

    @staticmethod
    def _equal_planes(
        area_in_m2: float,
        u_value_in_watt_per_m2_per_kelvin: float,
        tilt_angle_in_degrees: float,
        azimuths_in_degrees: Tuple[Optional[float], ...],
        external_shading_reduction_factor: float,
        sky_view_reduction_factor: float = 1.0,
    ) -> List[SkyFacingSurfaceDescription]:
        """Return one sky-facing surface per azimuth, each with an equal share of the area and the other given values.

        For example, 141.2 m² at the four azimuths 180, 90, 0 and 270 gives four surfaces of 35.3 m²; an area at the one
        azimuth ``None`` gives one horizontal surface of the whole area.
        """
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
