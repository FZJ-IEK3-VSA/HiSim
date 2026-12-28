"""The model parameters of a building: what the 5R1C model and the sizing read, computed from a building description.

Holds ``BuildingModelParameters``, which computes purely from a :class:`BuildingDescription` (plus the outside design
temperature, optional maximum-demand override, radiation parameters and an optional :class:`TabulaBuildingFacts` record
for TABULA-only metadata) every quantity the rest of a scenario is sized against: the element conductances, the
ventilation conductance, the ISO 13790 network constants, the window and opaque-surface geometries, the sky radiation
loss and the maximum heating demand.

This module reads no TABULA row and does not import ``tabula_derivation``; callers derive a TABULA building's description and
:class:`TabulaBuildingFacts` first (typically via :meth:`~hisim.components.building.config.BuildingConfig.model_parameters`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict, List, Optional, Tuple, Union

from hisim.components.building.description import (
    BuildingDescription,
    ElementDescription,
    ElementOrigin,
    ElementOrigins,
    Range,
    Ranges,
    SkyFacingSurfaceDescription,
    require_a_number,
    require_a_number_in_range,
)
from hisim.components.building.envelope import EnvelopeRadiationParameters, building_sky_radiation_loss_in_watt, solar_collecting_area_in_m2
from hisim.components.building.solar_gains import OpaqueSurfaceGeometry, WindowGeometry
from hisim.components.building.tabula_facts import TabulaBuildingFacts


class BuildingModelParameters:
    """The model parameters of a building, computed from its building description alone.

    Terms: a building description (:class:`BuildingDescription`) states every quantity of the building in final form;
    the model parameters are what this class computes from it -- the conductance U · A · b of every envelope element,
    the thermal-bridging and ventilation conductances, their totals, the ISO 13790 constants, the window and
    opaque-surface geometries, the sky radiation loss and the maximum heating demand. A TABULA building carries its
    TABULA-only metadata in :attr:`tabula_facts`; an explicit building leaves :attr:`tabula_facts` as ``None``.
    """

    # Fixed model constants, named without changing any value (cleanup phase 3, hazard 7).
    # Units and sources are stated as far as the code documents them.

    #: Heat transfer coefficient between the thermal-mass node "m" and the internal-surface
    #: node "s" [W/(m2 K)]; fixed value h_ms from ISO 13790 (12.2.2, eq. 64, p. 79).
    HEAT_TRANSFER_COEFF_THERMAL_MASS_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN: float = 9.1
    #: Heat transfer coefficient between the indoor-air node and the internal-surface node
    #: "s" [W/(m2 K)]; fixed value h_is from ISO 13790 (7.2.2.2, eq. 9, p. 35).
    HEAT_TRANSFER_COEFF_INDOOR_AIR_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN: float = 3.45
    #: Volumetric heat capacity of air [Wh/(m3 K)], used for the ventilation conductance.
    HEAT_CAPACITY_OF_AIR_PER_VOLUME_IN_WATT_HOUR_PER_M3_PER_KELVIN: float = 0.34
    #: Indoor design temperature the maximum thermal building demand is sized against, in °C: the default initial
    #: indoor temperature, an estimate without a standard behind it.
    INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 22.0
    #: The outside design temperatures a heating load can be computed for, in °C: above absolute zero and below the
    #: indoor design temperature, else the building would need no heating or a negative one.
    OUTSIDE_DESIGN_TEMPERATURES_IN_CELSIUS: ClassVar[Range] = Range(
        -273.15, INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS, includes_minimum=False, includes_maximum=False
    )
    #: Conversion factor between joule and watt-hour: 1 Wh = 3600 J.
    JOULE_PER_WATT_HOUR: float = 3.6e3
    #: The transmission adjustment factor b of window and door, dimensionless: both lose their heat to the outdoor air,
    #: so their description carries no factor of its own.
    ADJUSTMENT_FACTOR_OF_WINDOW_AND_DOOR: float = 1
    #: Where every value of an explicit building comes from, in :meth:`element_values` and the door's and sky-facing
    #: surfaces' report lines.
    EXPLICIT_ORIGIN: ClassVar[str] = "description"

    @dataclass(frozen=True)
    class ElementValues:
        """What the building uses for one envelope element, and where each value came from.

        One per element, built from the very values the conductances multiply, and handed out
        by :py:meth:`element_values`.
        """

        #: The U-value [W/(m2 K)] the conductance uses.
        u_value_in_watt_per_m2_per_kelvin: float
        #: The transmission adjustment factor the conductance uses.
        adjustment_factor: float
        #: The descriptor's fixed factor, the one used whenever the U-value is configured.
        fixed_adjustment_factor: float
        #: Whether :py:attr:`adjustment_factor` is the row's U-value-times-area-weighted
        #: ``b_Transmission`` factor rather than the fixed factor: true for floor, wall and roof
        #: with a U-value from TABULA.
        adjustment_factor_from_tabula_row: bool
        #: Where the U-value came from: ``configured``, the TABULA row's columns, or for a door
        #: the row does not state the estimate that replaced it.
        u_value_origin: str

    def __init__(
        self,
        description: BuildingDescription,
        *,
        heating_reference_temperature_in_celsius: float,
        envelope_radiation_parameters: EnvelopeRadiationParameters,
        max_thermal_building_demand_in_watt: Optional[float] = None,
        tabula_facts: Optional[TabulaBuildingFacts] = None,
    ) -> None:
        """Compute every model parameter of the building from its description as one explicit ordered pipeline.

        Args:
            description: Every physical quantity of the building in final form.
            heating_reference_temperature_in_celsius: Outside design temperature for sizing the maximum heating load, in °C.
            envelope_radiation_parameters: Radiation parameters (α, Δθ_er, R_se, h_r) for opaque solar gains and sky loss.
                They have no default, because the description does not carry those its configuration states.
            max_thermal_building_demand_in_watt: Optional pinned maximum thermal demand override, in W; ``None`` computes it.
            tabula_facts: Optional typed record of TABULA-only metadata; ``None`` for an explicit building.

        Raises:
            TypeError: If the design temperature or the pinned demand is not a number.
            ValueError: If the design temperature is not finite, or without a pinned demand not below the indoor design
                temperature, the pinned demand is not positive and finite, the TABULA facts belong to another
                description, the opaque conductance does not lie strictly between 0 and the conductance between thermal
                mass and internal surface, no share of the gains is left for the internal surface, or an element's
                inward share ``R_se * U`` exceeds 1.
        """
        owner = type(self).__name__
        temperature_field = "heating_reference_temperature_in_celsius"
        if max_thermal_building_demand_in_watt is None:
            require_a_number_in_range(
                owner, temperature_field, heating_reference_temperature_in_celsius, self.OUTSIDE_DESIGN_TEMPERATURES_IN_CELSIUS
            )
        else:
            require_a_number(owner, temperature_field, heating_reference_temperature_in_celsius)
            require_a_number_in_range(owner, "max_thermal_building_demand_in_watt", max_thermal_building_demand_in_watt, Ranges.POSITIVE)
        if tabula_facts is not None and tabula_facts.description != description:
            raise ValueError(
                f"The TABULA facts belong to another building description than the one given: they were derived for "
                f"{tabula_facts.description.source!r}, and the description's source is {description.source!r}."
            )
        #: The building description every model parameter below is computed from.
        self.description: BuildingDescription = description
        #: Outside design temperature the maximum thermal building demand is sized against, in °C.
        self.heating_reference_temperature_in_celsius: float = heating_reference_temperature_in_celsius
        #: Facts only a TABULA building has, or ``None`` for an explicit building.
        self.tabula_facts: Optional[TabulaBuildingFacts] = tabula_facts
        self._max_thermal_building_demand_override_in_watt: Optional[float] = max_thermal_building_demand_in_watt
        self._envelope_radiation_parameters: EnvelopeRadiationParameters = envelope_radiation_parameters

        if tabula_facts is not None:
            self._door_area_origin = tabula_facts.door_area_origin
            self._door_u_value_origin = tabula_facts.door_u_value_origin
            self._sky_facing_surfaces_origin = tabula_facts.sky_facing_surfaces_origin
            self._element_origins: ElementOrigins = tabula_facts.element_origins
        else:
            self._name_the_description_as_the_origin()

        self.set_envelope_conductances()
        self.set_constants()
        self.get_max_thermal_building_demand()

    def element_values(self) -> Dict[str, "BuildingModelParameters.ElementValues"]:
        """Return what the building uses for each envelope element, by element name.

        The values are the ones :py:meth:`set_envelope_conductances` multiplied into
        the conductances, not a recomputation, so a caller naming them -- the RenoVisor
        translator reports the U-value of every element a request leaves out -- names exactly
        what the simulation uses.

        Returns:
            ``floor``, ``wall``, ``roof``, ``window`` and ``door`` -> :py:class:`ElementValues`.
        """
        return dict(self._element_values)

    def window_geometries(self) -> Tuple[WindowGeometry, ...]:
        """Return the windows as the solar-gains producer takes them, one geometry per solar window of the description.

        Each geometry carries the seven numbers of its :class:`WindowDescription`, in the description's order; for a
        TABULA building these are the five directions south, east, north, west and horizontal.
        """
        return self._window_geometries

    def opaque_surface_geometries(self) -> Tuple[OpaqueSurfaceGeometry, ...]:
        """Return the walls and roof planes as the solar-gains producer takes them, in the description's order.

        Each geometry carries the surface's plane and its shaded collecting area F_sh · A_sol, computed with the
        configured α and R_se, or the surface's own α where it states one.
        """
        return self._opaque_surface_geometries

    @classmethod
    def solar_geometries_of_description(
        cls, description: BuildingDescription, radiation: EnvelopeRadiationParameters
    ) -> Tuple[Tuple[WindowGeometry, ...], Tuple[OpaqueSurfaceGeometry, ...]]:
        """Return the window and opaque-surface geometries of a building description after checking ``R_se * U <= 1``.

        Args:
            description: The building description.
            radiation: The building's radiation parameters (α, R_se).

        Returns:
            ``(window_geometries, opaque_surface_geometries)`` matching :meth:`window_geometries` and
            :meth:`opaque_surface_geometries`.

        Raises:
            ValueError: If an element would pass on more radiation than it receives
                (:meth:`refuse_an_inward_share_above_one`).
        """
        cls.refuse_an_inward_share_above_one(description, radiation)
        return cls.window_geometries_of_description(description), cls.opaque_surface_geometries_of_description(description, radiation)

    @staticmethod
    def window_geometries_of_description(description: BuildingDescription) -> Tuple[WindowGeometry, ...]:
        """Return the solar windows of a building description as the plain numbers the solar-gains producer computes from.

        For example, the five windows of a TABULA building give five geometries in the same order, each with the seven
        numbers of its window.
        """
        return tuple(
            WindowGeometry(
                tilt_angle_in_degrees=window.tilt_angle_in_degrees,
                azimuth_angle_in_degrees=window.azimuth_angle_in_degrees,
                area_in_m2=window.area_in_m2,
                frame_area_fraction_reduction_factor=window.frame_area_fraction_reduction_factor,
                glass_solar_transmittance=window.glass_solar_transmittance,
                nonperpendicular_reduction_factor=window.nonperpendicular_reduction_factor,
                external_shading_vertical_reduction_factor=window.external_shading_vertical_reduction_factor,
            )
            for window in description.solar_windows
        )

    @staticmethod
    def opaque_surface_geometries_of_description(
        description: BuildingDescription, radiation: EnvelopeRadiationParameters
    ) -> Tuple[OpaqueSurfaceGeometry, ...]:
        """Return the walls and roof planes of a building description as the numbers the solar-gains producer computes from.

        For example, a south wall of 10 m² with U = 1 W/(m²K) and F_sh = 0.6 gives a vertical plane with azimuth 180° and a
        shaded collecting area of 0.6 · 0.6 · 0.04 · 1 · 10 = 0.144 m² with the default radiation values.

        Args:
            description: The building description.
            radiation: The building's radiation values, for α and R_se.
        """
        return tuple(
            OpaqueSurfaceGeometry(
                tilt_angle_in_degrees=surface.tilt_angle_in_degrees,
                azimuth_angle_in_degrees=surface.azimuth_angle_in_degrees,
                shaded_collecting_area_in_m2=surface.external_shading_reduction_factor * solar_collecting_area_in_m2(surface, radiation),
            )
            for surface in description.sky_facing_surfaces
        )

    @property
    def use_air_change_rate_per_hour(self) -> float:
        """Air change rate of use [1/h] of the description; the ventilation conductance adds it to the infiltration."""
        return self.description.use_air_change_rate_per_hour

    @property
    def air_infiltration_rate_per_hour(self) -> float:
        """Air infiltration rate [1/h] of the description; for a TABULA building the row's ``n_air_infiltration``."""
        return self.description.infiltration_air_change_rate_per_hour

    @property
    def conditioned_air_volume_in_m3(self) -> float:
        """Conditioned air volume V [m3] of the description; the ventilation conductance multiplies it."""
        return self.description.conditioned_air_volume_in_m3

    @property
    def thermal_bridging_surcharge_in_watt_per_m2_per_kelvin(self) -> float:
        """Thermal-bridging surcharge delta_U [W/(m2 K)] the building uses.

        For a TABULA building the row's ``delta_U_ThermalBridging``, or 0.1 W/(m2 K) for a row that
        reports a 0 the corrections file does not confirm. The thermal-bridging conductance is this surcharge times the total envelope area.
        """
        return self.description.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin

    @property
    def door_report_lines(self) -> List[str]:
        """The door's area and U-value, each with where it came from, for the Building's report.

        A row without a reference door area gets TABULA's estimated door and a U-value from
        the row, its country's national rows or a default; a row with a door area but no
        refurbished U-value names its own U_Door_1 or the same estimate. The report says which.
        """
        return [
            f"Door Area [m2]: {self.door_area_in_m2:.2f} ({self._door_area_origin})",
            f"Door U-Value [W/m2K]: {self.door_u_value_in_watt_per_m2_per_kelvin:.2f} ({self._door_u_value_origin})",
        ]

    @property
    def sky_radiation_report_lines(self) -> List[str]:
        """The sky-facing surfaces and the sky term of ISO 13790 11.3, one line each, for the Building's report.

        The heading names where the surfaces come from: the description, or for a TABULA building the rule that puts
        the walls in four equal quarters, also for a terraced house whose two free facades TABULA does not orient.
        The sky term is computed with the configured values.
        """
        lines = [
            f"Sky-Facing Surfaces: {len(self.description.sky_facing_surfaces)} ({self._sky_facing_surfaces_origin})"
        ]
        for surface in self.description.sky_facing_surfaces:
            azimuth = "none" if surface.azimuth_angle_in_degrees is None else f"{surface.azimuth_angle_in_degrees:g}"
            absorptance = "the building's" if surface.solar_absorptance is None else f"{surface.solar_absorptance:.2f}"
            lines.append(
                f"  {surface.area_in_m2:.2f} m2, U {surface.u_value_in_watt_per_m2_per_kelvin:.3f} W/m2K, "
                f"tilt {surface.tilt_angle_in_degrees:g} deg, azimuth {azimuth} deg, "
                f"F_sh {surface.external_shading_reduction_factor:.2f}, sky view {surface.sky_view_reduction_factor:.2f}, solar absorptance {absorptance}"
            )
        lines.append(
            f"Sky Radiation Loss of Walls, Roof, Windows and Door (Phi_sky, ISO 13790 11.3) [W]: {self.sky_radiation_loss_in_watt:.2f}"
        )
        lines.append(
            f"  Of which Taken out of the Heated Zone (Output SkyRadiationLossInWatt) [W]: {self.sky_radiation_loss_of_heated_zone_in_watt:.2f}"
        )
        return lines

    @property
    def share_of_gains_lost_through_windows(self) -> float:
        """The share s = H_tr,w / (h_ms · A_t) of the sun and of half the internal gains that reaches no node, dimensionless.

        ISO 13790's gain split (C.2, C.3) leaves it out: the gains on the window surfaces, which leave through the
        windows. For example, 38 W/K of windows and door and 545 m² of internal surface give 38 / (9.1 · 545) = 0.8 %.
        The model parameters refuse a building in which it and the thermal mass's share exceed 1, so it lies in [0, 1].
        """
        return (self.heat_conductance_window_in_watt_per_kelvin + self.heat_conductance_door_in_watt_per_kelvin) / (
            self.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
            * self.total_internal_surface_area_in_m2
        )

    @property
    def sky_radiation_loss_of_heated_zone_in_watt(self) -> float:
        """The part (1 - s) Φ_sky of the envelope's radiation to the sky whose heat comes out of the heated zone, in W.

        ISO 13790 subtracts Φ_sky (``sky_radiation_loss_in_watt``) from the solar gains, and the gain split hands the
        share s of the difference to no node, so the zone never supplies s · Φ_sky. For example, 192.3 W and s = 0.76 %
        give 190.8 W.
        """
        return (1.0 - self.share_of_gains_lost_through_windows) * self.sky_radiation_loss_in_watt

    @property
    def tabula_report_lines(self) -> List[str]:
        """What the TABULA row does not state by itself, for the Building's report: the door, and the corrected cells.

        An explicit building has no row to correct, so its lines are the door's alone.
        """
        notes = () if self.tabula_facts is None else self.tabula_facts.row_notes
        return self.door_report_lines + [f"TABULA row: {note}" for note in notes]

    def _name_the_description_as_the_origin(self) -> None:
        """Name the description as the origin of an explicit building's element values, door and sky-facing surfaces.

        An explicit building has no row: each element's U-value comes from the description, and its adjustment factor
        is the description's b, for window and door 1.
        """
        description = self.description
        self._door_area_origin = self._door_u_value_origin = self._sky_facing_surfaces_origin = self.EXPLICIT_ORIGIN
        window_and_door = self._origin_in_the_description(self.ADJUSTMENT_FACTOR_OF_WINDOW_AND_DOOR)
        self._element_origins = ElementOrigins(
            floor=self._origin_in_the_description(description.floor.adjustment_factor),
            wall=self._origin_in_the_description(description.wall.adjustment_factor),
            roof=self._origin_in_the_description(description.roof.adjustment_factor),
            window=window_and_door,
            door=window_and_door,
        )

    @classmethod
    def _origin_in_the_description(cls, adjustment_factor: float) -> ElementOrigin:
        """Return the origin of an element whose U-value and adjustment factor the description states."""
        return ElementOrigin(
            u_value_origin=cls.EXPLICIT_ORIGIN, fixed_adjustment_factor=adjustment_factor, adjustment_factor_from_tabula_row=False
        )

    def set_envelope_conductances(self) -> None:
        """Compute the area, U-value, adjustment factor and conductance of every envelope element, and their totals.

        Each element's conductance [W/K] is U-value times area times adjustment factor, in that
        operand order, which is pinned float behavior; window and door have the factor 1. The
        thermal-bridging conductance is the surcharge times the total envelope area, the
        ventilation conductance 0.34 Wh/(m3 K) times the summed air change rates times the air
        volume. The total transmission conductance sums door, window, facade, floor, roof and
        thermal bridging in that order.
        """
        description = self.description
        self.scaled_conditioned_floor_area_in_m2 = description.conditioned_floor_area_in_m2

        self.floor_area_in_m2 = description.floor.area_in_m2
        self.floor_u_value_in_watt_per_m2_per_kelvin = description.floor.u_value_in_watt_per_m2_per_kelvin
        self.floor_adjustment_factor_from_tabula = description.floor.adjustment_factor
        self.heat_conductance_floor_in_watt_per_kelvin = (
            self.floor_u_value_in_watt_per_m2_per_kelvin * self.floor_area_in_m2 * self.floor_adjustment_factor_from_tabula
        )

        self.facade_area_in_m2 = description.wall.area_in_m2
        self.facade_u_value_in_watt_per_m2_per_kelvin = description.wall.u_value_in_watt_per_m2_per_kelvin
        self.facade_adjustment_factor_from_tabula = description.wall.adjustment_factor
        self.heat_conductance_facade_in_watt_per_kelvin = (
            self.facade_u_value_in_watt_per_m2_per_kelvin * self.facade_area_in_m2 * self.facade_adjustment_factor_from_tabula
        )

        self.roof_area_in_m2 = description.roof.area_in_m2
        self.roof_u_value_in_watt_per_m2_per_kelvin = description.roof.u_value_in_watt_per_m2_per_kelvin
        self.roof_adjustment_factor_from_tabula = description.roof.adjustment_factor
        self.heat_conductance_roof_in_watt_per_kelvin = (
            self.roof_u_value_in_watt_per_m2_per_kelvin * self.roof_area_in_m2 * self.roof_adjustment_factor_from_tabula
        )

        self.window_area_in_m2 = description.window.area_in_m2
        self.window_u_value_in_watt_per_m2_per_kelvin = description.window.u_value_in_watt_per_m2_per_kelvin
        self.window_adjustment_factor_from_tabula = self.ADJUSTMENT_FACTOR_OF_WINDOW_AND_DOOR
        self.heat_conductance_window_in_watt_per_kelvin = (
            self.window_u_value_in_watt_per_m2_per_kelvin * self.window_area_in_m2 * self.window_adjustment_factor_from_tabula
        )

        self.door_area_in_m2 = description.door.area_in_m2
        self.door_u_value_in_watt_per_m2_per_kelvin = description.door.u_value_in_watt_per_m2_per_kelvin
        self.door_adjustment_factor_from_tabula = self.ADJUSTMENT_FACTOR_OF_WINDOW_AND_DOOR
        self.heat_conductance_door_in_watt_per_kelvin = (
            self.door_u_value_in_watt_per_m2_per_kelvin * self.door_area_in_m2 * self.door_adjustment_factor_from_tabula
        )

        self.building_total_area_in_m2 = (
            self.window_area_in_m2 + self.floor_area_in_m2 + self.door_area_in_m2 + self.facade_area_in_m2 + self.roof_area_in_m2
        )
        self.heat_conductance_thermal_bridging_in_watt_per_kelvin = (
            self.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin * self.building_total_area_in_m2
        )
        self.heat_conductance_ventilation_in_watt_per_kelvin = self.ventilation_conductance_in_watt_per_kelvin(
            self.use_air_change_rate_per_hour + self.air_infiltration_rate_per_hour
        )
        self.total_heat_conductance_transmission = (
            self.heat_conductance_door_in_watt_per_kelvin
            + self.heat_conductance_window_in_watt_per_kelvin
            + self.heat_conductance_facade_in_watt_per_kelvin
            + self.heat_conductance_floor_in_watt_per_kelvin
            + self.heat_conductance_roof_in_watt_per_kelvin
            + self.heat_conductance_thermal_bridging_in_watt_per_kelvin
        )
        self.total_heat_conductance_ventilation = self.heat_conductance_ventilation_in_watt_per_kelvin

        self._element_values: Dict[str, BuildingModelParameters.ElementValues] = {
            element_name: self.ElementValues(
                u_value_in_watt_per_m2_per_kelvin=u_value,
                adjustment_factor=adjustment_factor,
                fixed_adjustment_factor=origin.fixed_adjustment_factor,
                adjustment_factor_from_tabula_row=origin.adjustment_factor_from_tabula_row,
                u_value_origin=origin.u_value_origin,
            )
            for element_name, origin, u_value, adjustment_factor in (
                ("floor", self._element_origins.floor, self.floor_u_value_in_watt_per_m2_per_kelvin, self.floor_adjustment_factor_from_tabula),
                ("wall", self._element_origins.wall, self.facade_u_value_in_watt_per_m2_per_kelvin, self.facade_adjustment_factor_from_tabula),
                ("roof", self._element_origins.roof, self.roof_u_value_in_watt_per_m2_per_kelvin, self.roof_adjustment_factor_from_tabula),
                ("window", self._element_origins.window, self.window_u_value_in_watt_per_m2_per_kelvin, self.window_adjustment_factor_from_tabula),
                ("door", self._element_origins.door, self.door_u_value_in_watt_per_m2_per_kelvin, self.door_adjustment_factor_from_tabula),
            )
        }

    def set_constants(self) -> None:
        """Set the ISO 13790 network constants, the thermal mass, the window geometries, the apartment count and the sky term.

        The fixed coefficients h_ms and h_is are exposed as instance attributes (other components read them off
        this class); C_m, A_m, A_tot, the apartment count and the windows are the description's. The opaque
        conductance is then checked against the conductance between thermal mass and internal surface, and last the
        sky term of ISO 13790 11.3 and the surfaces as the solar-gains producer takes them follow from the
        description's surfaces, windows and door with the configured radiation values. Requires
        :py:meth:`set_envelope_conductances` to have run.

        Raises:
            ValueError: If the opaque conductance does not lie strictly between 0 and h_ms · A_m, or R_se · U of a
                wall, roof, window or door exceeds 1.
        """
        description = self.description
        # Heat transfer coefficient between nodes "m" and "s" (12.2.2 E64 P79); labeled as h_ms in paper [2] (*** Check header)
        self.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin = (
            self.HEAT_TRANSFER_COEFF_THERMAL_MASS_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN
        )
        # Heat transfer coefficient between nodes "air" and "s" (7.2.2.2 E9 P35); labeled as h_is in paper [2] (*** Check header)
        self.heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin = (
            self.HEAT_TRANSFER_COEFF_INDOOR_AIR_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN
        )
        # Room Capacitance [J/K] (TABULA: Internal heat capacity) Ref: ISO standard 12.3.1.2; labeled as C_m in the paper [1]
        self.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin = (
            description.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
        )
        # Room Capacitance [Wh/m2K] (TABULA: Internal heat capacity) Ref: ISO standard 12.3.1.2
        self.thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin = (
            self.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
            / (self.JOULE_PER_WATT_HOUR * self.scaled_conditioned_floor_area_in_m2)
        )
        self.effective_mass_area_in_m2 = description.effective_mass_area_in_m2
        self.total_internal_surface_area_in_m2 = description.total_internal_surface_area_in_m2
        self.number_of_apartments = description.number_of_apartments
        self._window_geometries: Tuple[WindowGeometry, ...] = self.window_geometries_of_description(description)
        self.refuse_an_opaque_conductance_outside_the_network(
            opaque_conductance_in_watt_per_kelvin=(
                self.heat_conductance_facade_in_watt_per_kelvin
                + self.heat_conductance_roof_in_watt_per_kelvin
                + self.heat_conductance_floor_in_watt_per_kelvin
            ),
            mass_conductance_in_watt_per_kelvin=(
                self.effective_mass_area_in_m2
                * self.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
            ),
            source=description.source,
        )
        self.refuse_gains_that_leave_nothing_for_the_internal_surface(
            mass_share_of_the_internal_surface=self.effective_mass_area_in_m2 / self.total_internal_surface_area_in_m2,
            share_lost_through_windows=self.share_of_gains_lost_through_windows,
            source=description.source,
        )
        radiation = self._envelope_radiation_parameters
        self.refuse_an_inward_share_above_one(description, radiation)
        #: Φ_sky, all the heat the envelope radiates to the sky, in W; what the zone loses of it is
        #: :attr:`sky_radiation_loss_of_heated_zone_in_watt`.
        self.sky_radiation_loss_in_watt = building_sky_radiation_loss_in_watt(
            description.sky_facing_surfaces, description.solar_windows, description.window, description.door, radiation
        )
        self._opaque_surface_geometries: Tuple[OpaqueSurfaceGeometry, ...] = self.opaque_surface_geometries_of_description(
            description, radiation
        )

    @staticmethod
    def refuse_gains_that_leave_nothing_for_the_internal_surface(
        *, mass_share_of_the_internal_surface: float, share_lost_through_windows: float, source: str
    ) -> None:
        """Refuse a building whose internal surface would take a negative share of the sun and the internal gains.

        ISO 13790 (C.2, C.3) gives the thermal mass the share A_m / A_t of these gains, loses the share
        H_tr,w / (h_ms · A_t) through windows and doors, and gives the internal surface the rest. For example, a mass area of
        449 m² out of 450 m² and a loss of 0.7 % leave -0.5 %, so sunshine would cool the surface.

        Args:
            mass_share_of_the_internal_surface: A_m / A_t, dimensionless.
            share_lost_through_windows: H_tr,w / (h_ms · A_t), dimensionless.
            source: The description's source, which names the building in the message.

        Raises:
            ValueError: If the two shares add up to more than 1.
        """
        if mass_share_of_the_internal_surface + share_lost_through_windows <= 1:
            return
        raise ValueError(
            f"The thermal mass takes the share A_m / A_t = {mass_share_of_the_internal_surface!r} of the gains and windows and "
            f"doors lose {share_lost_through_windows!r}, together more than 1, so the internal surface would get a negative "
            f"share; state a smaller effective_mass_area_in_m2 or a larger total_internal_surface_area_in_m2; building: {source}"
        )

    @staticmethod
    def refuse_an_inward_share_above_one(description: BuildingDescription, radiation: EnvelopeRadiationParameters) -> None:
        """Refuse a building with a wall, roof, window or door whose inward share R_se · U exceeds the whole.

        R_se · U is the share of the radiation absorbed at the outer surface, and of the radiation to the sky, that
        reaches the inside (ISO 13790 Eq. 46 and 47); it cannot exceed 1, which bounds U by 1 / R_se, the U-value of the
        external surface resistance alone. For example, R_se = 0.04 m²K/W allows U up to 25 W/(m²K).

        Args:
            description: The building description, whose source names the building in the message.
            radiation: The building's radiation values, for R_se.

        Raises:
            ValueError: If R_se · U > 1 for an element; the message states R_se, the element and the product.
        """
        resistance = radiation.external_surface_resistance_in_m2_kelvin_per_watt
        elements: List[Tuple[str, Union[SkyFacingSurfaceDescription, ElementDescription]]] = [
            *(("a wall or roof plane", surface) for surface in description.sky_facing_surfaces),
            ("the windows", description.window),
            ("the door", description.door),
        ]
        for name, element in elements:
            share = resistance * element.u_value_in_watt_per_m2_per_kelvin
            if share > 1.0:
                raise ValueError(
                    f"R_se * U = {share!r} of {name} ({element.area_in_m2!r} m2, U {element.u_value_in_watt_per_m2_per_kelvin!r} "
                    f"W/m2K, R_se {resistance!r} m2K/W) exceeds 1: the inward share of the radiation at the outer surface cannot "
                    f"exceed the whole, so U must not exceed 1 / R_se; building: {description.source}"
                )

    @staticmethod
    def refuse_an_opaque_conductance_outside_the_network(
        *, opaque_conductance_in_watt_per_kelvin: float, mass_conductance_in_watt_per_kelvin: float, source: str
    ) -> None:
        """Refuse a building whose opaque conductance does not lie strictly between 0 and its mass conductance.

        Terms: the opaque conductance H_tr,op [W/K] is the sum of the wall, roof and floor conductances; the mass
        conductance H_tr,ms = h_ms · A_m [W/K] links the thermal mass to the internal surface. The 5R1C network splits
        H_tr,op into H_tr,ms in series with H_tr,em = 1 / (1/H_tr,op - 1/H_tr,ms), which is positive only for
        0 < H_tr,op < H_tr,ms. For example, H_tr,op = 120 W/K and H_tr,ms = 2757.3 W/K pass. Outside the interval
        the network would run with a negative H_tr,em or could not be built, so the building is refused here.

        Args:
            opaque_conductance_in_watt_per_kelvin: H_tr,op, in W/K.
            mass_conductance_in_watt_per_kelvin: H_tr,ms, in W/K.
            source: The description's source, which names the building in the message.

        Raises:
            ValueError: If H_tr,op <= 0 or H_tr,op >= H_tr,ms; the message states both numbers.
        """
        if 0 < opaque_conductance_in_watt_per_kelvin < mass_conductance_in_watt_per_kelvin:
            return
        raise ValueError(
            f"The opaque conductance H_tr,op = {opaque_conductance_in_watt_per_kelvin!r} W/K (wall, roof and floor) "
            f"must lie strictly between 0 and H_tr,ms = h_ms * A_m = {mass_conductance_in_watt_per_kelvin!r} W/K, "
            "else the 5R1C network has no positive H_tr,em = 1 / (1/H_tr,op - 1/H_tr,ms); "
            f"building: {source}"
        )

    def ventilation_conductance_in_watt_per_kelvin(self, air_change_rate_per_hour: float) -> float:
        """Return the heat-transfer conductance of exchanging the heated air volume at a rate, in W/K.

        The conductance is the volumetric heat capacity of air, 0.34 Wh/(m3 K), times the air-change rate and the
        conditioned air volume of the building description. For example, 8 1/h over 300 m3 gives 816 W/K.

        Args:
            air_change_rate_per_hour: How often the heated air volume is exchanged with outside air, in 1/h.

        Returns:
            The conductance between the indoor air and the outside, in W/K.
        """
        return (
            self.HEAT_CAPACITY_OF_AIR_PER_VOLUME_IN_WATT_HOUR_PER_M3_PER_KELVIN
            * air_change_rate_per_hour
            * self.conditioned_air_volume_in_m3
        )

    def get_max_thermal_building_demand(self) -> None:
        """Calculate max thermal demand.

        The indoor temperature is the fixed design temperature :attr:`INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS`, not
        ``initial_internal_temperature_in_celsius``: the initial temperature only starts the run, so a mid-year run
        cannot silently resize every heater, heat pump and distribution component.
        """
        if self._max_thermal_building_demand_override_in_watt is None:
            self.max_thermal_building_demand_in_watt = (
                self.total_heat_conductance_transmission + self.total_heat_conductance_ventilation
            ) * (
                self.INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS
                - self.heating_reference_temperature_in_celsius
            )
        else:
            self.max_thermal_building_demand_in_watt = self._max_thermal_building_demand_override_in_watt
