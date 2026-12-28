"""Typed records for the facts only a TABULA building has and the intermediate results of its derivation.

A TABULA building gets its :class:`~hisim.components.building.description.BuildingDescription` from
:class:`~hisim.components.building.tabula_derivation.TabulaBuildingDerivation`, which returns
:class:`TabulaBuildingFacts` beside it: the code, the scaling factors, the per-direction window areas, the
heat-capacity-class tables, the window optics, where each element's values came from, the row's correction notes and
TABULA's ``tabula_ref_*`` benchmark indicators. An explicit building states its description directly and has no
:class:`TabulaBuildingFacts` (``None``).

Every record here is immutable and hashable. The module does not import ``tabula_derivation``, so ``model_parameters.py``
can hold the facts without the TABULA lookups.
"""

from dataclasses import dataclass
from typing import Any, Tuple

from hisim.components.building.description import BuildingDescription, ElementOrigins
from hisim.components.building.summation import left_associated_float_sum


@dataclass(frozen=True)
class EnvelopeElement:
    """One row of the envelope-element table of ``TabulaBuildingDerivation``: floor, wall, roof, window or door.

    A descriptor names the TABULA columns of the element's reference sub-areas, actual
    U-values and transmission adjustment factors, the two ``BuildingConfig`` fields
    that override area and U-value (named by their common prefix), and the two rules that vary between elements: the
    adjustment factor used when TABULA's b_Transmission columns are not consulted, and
    the zero-reference-area guard against dividing the U-value average by zero. The
    descriptors are consumed by
    :py:meth:`TabulaBuildingDerivation._scaled_element_area_in_m2` and
    :py:meth:`TabulaBuildingDerivation._element_u_value_and_adjustment_factor`.
    """

    #: Human-readable element name; it is the element's field of :class:`ElementOrigins`
    #: and makes the frozen dataclass repr identify the element during debugging and in test output.
    element_name: str
    #: TABULA columns holding the element's reference sub-areas in m2 (``A_*``). Their
    #: sum, scaled with the conditioned-living-area scaling factor, is the element
    #: area, and it is also the weight and divisor of the U-value average.
    area_columns: Tuple[str, ...]
    #: TABULA columns holding the element's actual U-values in W/(m2 K)
    #: (``U_Actual_*``), parallel to :py:attr:`area_columns` entry by entry so the
    #: area-weighted U-value average pairs each U-value with its own sub-area.
    u_value_columns: Tuple[str, ...]
    #: TABULA columns holding the element's transmission adjustment factors
    #: (``b_Transmission_*``); when the U-value comes from TABULA, the element's factor
    #: is the U-value-times-area-weighted average of these over its sub-elements with
    #: positive reference area. Empty for window and door, whose factor is never taken
    #: from TABULA.
    transmission_adjustment_columns: Tuple[str, ...]
    #: What the names of the element's two ``BuildingConfig`` fields start with, for example ``facade`` for the walls;
    #: see :py:attr:`configured_area_field` and :py:attr:`configured_u_value_field`.
    config_field_prefix: str
    #: Transmission adjustment factor used whenever the b_Transmission columns are not
    #: consulted: always for elements that declare none (window and door use 1), and
    #: when the U-value is configured for those that do (floor uses 0.5, wall and
    #: roof use 1).
    fixed_adjustment_factor: float
    #: Whether a zero total TABULA reference area keeps the first raw U-value instead
    #: of dividing by zero. The door and the window set this. The door's single-column
    #: weighted average is the pinned ``(u * area) / area`` float round trip (findings
    #: log entries 7 and 17), which the guard skips when ``A_Door_1`` is 0; the window's
    #: two-column average divides by zero for a row whose reference window areas are
    #: both zero (hisim-component-physics-4g9.1). A zero-area element has zero conductance either way,
    #: so the kept raw U-value is the material's property, unused by the physics.
    keep_u_value_when_reference_area_is_zero: bool = False

    def __post_init__(self) -> None:
        """Refuse a descriptor whose columns do not belong together entry by entry.

        Raises:
            ValueError: If there is not one U-value column per area column, or there are adjustment columns but not one
                per area column.
        """
        sub_areas = len(self.area_columns)
        if len(self.u_value_columns) != sub_areas or len(self.transmission_adjustment_columns) not in (0, sub_areas):
            raise ValueError(
                f"The element {self.element_name!r} has {sub_areas} area columns, {len(self.u_value_columns)} U-value columns and "
                f"{len(self.transmission_adjustment_columns)} adjustment columns; it needs one of each per sub-area, or no adjustment column."
            )

    @property
    def configured_area_field(self) -> str:
        """Name of the ``BuildingConfig`` field whose non-``None`` value replaces the scaled TABULA area of the element."""
        return f"{self.config_field_prefix}_area_in_m2"

    @property
    def configured_u_value_field(self) -> str:
        """Name of the ``BuildingConfig`` field whose non-``None`` value replaces the element's TABULA U-value average."""
        return f"{self.config_field_prefix}_u_value_in_watt_per_m2_per_kelvin"

    def reference_area_in_m2(self, buildingdata_ref: Any) -> float:
        """Return the unscaled TABULA reference area [m2] of the element: its sub-areas summed left to right."""
        return left_associated_float_sum(float(buildingdata_ref[area_column].values[0]) for area_column in self.area_columns)


@dataclass(frozen=True)
class DerivedAreas:
    """Envelope areas and scaling factors derived from one TABULA row and configuration."""

    #: Reference conditioned floor area A_C_Ref from the TABULA row, in m².
    conditioned_floor_area_in_m2_tabula_ref: float
    #: Ratio of the target conditioned floor area to A_C_Ref, dimensionless.
    scaling_factor_according_to_conditioned_living_area: float
    #: Scaled conditioned floor area A_f used by the building, in m².
    scaled_conditioned_floor_area_in_m2: float
    #: Floor element area, in m².
    floor_area_in_m2: float
    #: Wall (facade) element area, in m².
    facade_area_in_m2: float
    #: What the row's wall sub-areas are multiplied with to add up to the wall element area, dimensionless.
    facade_scaling_factor: float
    #: Roof element area, in m².
    roof_area_in_m2: float
    #: What the row's roof sub-areas are multiplied with to add up to the roof element area, dimensionless.
    roof_scaling_factor: float
    #: Window element area, in m².
    window_area_in_m2: float
    #: Ratio of the derived window area to the row's reference window area, dimensionless.
    window_scaling_factor: float
    #: Each TABULA window direction, in TABULA order, with its window area scaled by :attr:`window_scaling_factor`, in m².
    window_areas_by_direction_in_m2: Tuple[Tuple[str, float], ...]
    #: Door element area, in m².
    door_area_in_m2: float
    #: Human-readable origin of the door area for the building's report.
    door_area_origin: str


@dataclass(frozen=True)
class DerivedHeatTransfer:
    """Envelope U-values, transmission adjustment factors and their origins derived from one TABULA row."""

    #: Floor U-value, in W/(m²K).
    floor_u_value_in_watt_per_m2_per_kelvin: float
    #: Floor transmission adjustment factor b, dimensionless.
    floor_adjustment_factor_from_tabula: float
    #: Wall (facade) U-value, in W/(m²K).
    facade_u_value_in_watt_per_m2_per_kelvin: float
    #: Wall (facade) transmission adjustment factor b, dimensionless.
    facade_adjustment_factor_from_tabula: float
    #: Roof U-value, in W/(m²K).
    roof_u_value_in_watt_per_m2_per_kelvin: float
    #: Roof transmission adjustment factor b, dimensionless.
    roof_adjustment_factor_from_tabula: float
    #: Window U-value, in W/(m²K).
    window_u_value_in_watt_per_m2_per_kelvin: float
    #: Door U-value, in W/(m²K).
    door_u_value_in_watt_per_m2_per_kelvin: float
    #: Human-readable origin of the door U-value for the building's report.
    door_u_value_origin: str
    #: Where each element's U-value and adjustment factor came from.
    element_origins: ElementOrigins


@dataclass(frozen=True)
class DerivedConstants:
    """ISO 13790 thermal-mass constants, window optics and apartment count derived from one TABULA row."""

    #: Thermal capacity C_m of the building's thermal mass, in J/K.
    thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: float
    #: Effective mass area A_m, in m².
    effective_mass_area_in_m2: float
    #: Total internal surface area A_tot, in m².
    total_internal_surface_area_in_m2: float
    #: Reduction factor for non-perpendicular solar radiation (TABULA ``F_w``), dimensionless.
    reduction_factor_for_non_perpedicular_radiation: float
    #: Frame area fraction of windows (TABULA ``F_f``), dimensionless.
    reduction_factor_for_frame_area_fraction_of_window: float
    #: External shading reduction factor for vertical surfaces (TABULA ``F_sh_vert``), dimensionless.
    reduction_factor_for_external_vertical_shading: float
    #: External shading reduction factor for horizontal surfaces (TABULA ``F_sh_hor``), dimensionless.
    reduction_factor_for_external_horizontal_shading: float
    #: Total solar energy transmittance of glass for perpendicular radiation (TABULA ``g_gl_n``), dimensionless.
    total_solar_energy_transmittance_for_perpedicular_radiation: float
    #: Derived or configured apartment count, at least one.
    number_of_apartments: int


@dataclass(frozen=True)
class TabulaBuildingFacts:
    """The facts only a TABULA building has, returned beside its :class:`BuildingDescription`.

    An explicit building has no TABULA row, so its ``tabula_facts`` on
    :class:`~hisim.components.building.model_parameters.BuildingModelParameters` is ``None``. Callers that need
    TABULA-only metadata (scaling factors, per-direction window areas, window optics, origins, row
    correction notes or TABULA's ``tabula_ref_*`` benchmark indicators) read them off this record.
    """

    #: The building description these facts belong to; the model parameters refuse the facts beside any other.
    description: BuildingDescription
    #: TABULA/EPISCOPE building variant code.
    buildingcode: str
    #: TABULA thermal-mass class name (one of ``"very light"`` … ``"very heavy"``).
    building_heat_capacity_class: str
    #: Reference conditioned floor area A_C_Ref from the TABULA row, in m².
    conditioned_floor_area_in_m2_tabula_ref: float
    #: Ratio of the target conditioned floor area to A_C_Ref, dimensionless.
    scaling_factor_according_to_conditioned_living_area: float
    #: Ratio of the derived window area to the row's reference window area, dimensionless.
    window_scaling_factor: float
    #: Per-direction window orientations in TABULA order.
    windows_directions: Tuple[str, ...]
    #: Per-direction window areas scaled by :attr:`window_scaling_factor`, in m².
    scaled_window_areas_in_m2: Tuple[float, ...]
    #: Room height of the row, in m.
    room_height_in_m: float
    #: Number of storeys inside the thermal envelope (TABULA ``n_Storey_effective_envelope``); 0 for a row that states none.
    number_of_storeys_of_the_envelope: float
    #: Each heat capacity class name with its effective-mass-area factor f_a, dimensionless.
    building_heat_capacity_class_f_a: Tuple[Tuple[str, float], ...]
    #: Each heat capacity class name with its internal heat capacity f_c, in J/(m²K).
    building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin: Tuple[Tuple[str, float], ...]
    #: Ratio A_at between total internal surface area and conditioned floor area, dimensionless.
    ratio_between_internal_surface_area_and_floor_area: float
    #: Reduction factor for non-perpendicular solar radiation (TABULA ``F_w``), dimensionless.
    reduction_factor_for_non_perpedicular_radiation: float
    #: Frame area fraction of windows (TABULA ``F_f``), dimensionless.
    reduction_factor_for_frame_area_fraction_of_window: float
    #: External shading reduction factor for vertical surfaces (TABULA ``F_sh_vert``), dimensionless.
    reduction_factor_for_external_vertical_shading: float
    #: Total solar energy transmittance of glass for perpendicular radiation (TABULA ``g_gl_n``), dimensionless.
    total_solar_energy_transmittance_for_perpedicular_radiation: float
    #: Human-readable origin of the door area for the building's report.
    door_area_origin: str
    #: Human-readable origin of the door U-value for the building's report.
    door_u_value_origin: str
    #: Human-readable origin of the sky-facing surfaces for the building's report.
    sky_facing_surfaces_origin: str
    #: Where each element's U-value and adjustment factor came from.
    element_origins: ElementOrigins
    #: Correction and remark sentences for this TABULA row, from ``tabula_corrections.yaml``.
    row_notes: Tuple[str, ...]
    #: TABULA reference solar heat load during heating season ``q_sol``, in kWh/(m²a).
    tabula_ref_solar_heat_load_during_heating_seasons_reference_in_kilowatthour_per_m2_per_year: float
    #: TABULA reference internal heat sources ``q_int``, in kWh/(m²a).
    tabula_ref_internal_heat_sources_reference_in_kilowatthour_per_m2_per_year: float
    #: TABULA reference annual total heat transfer ``q_ht``, in kWh/(m²a).
    tabula_ref_total_heat_transfer_reference_in_kilowatthour_per_m2_per_year: float
    #: TABULA reference transmission heat losses ``q_ht_tr``, in kWh/(m²a).
    tabula_ref_transmission_heat_losses_ref_in_kilowatthour_per_m2_per_year: float
    #: TABULA reference ventilation heat losses ``q_ht_ve``, in kWh/(m²a).
    tabula_ref_ventilation_heat_losses_ref_in_kilowatthour_per_m2_per_year: float
    #: TABULA reference energy need for heating ``q_h_nd``, in kWh/(m²a).
    tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year: float
    #: TABULA reference specific internal heat capacity ``c_m``, in Wh/(m²K).
    tabula_ref_thermal_capacity_of_building_thermal_mass_reference_in_watthour_per_m2_per_kelvin: float
    #: TABULA reference gain utilisation factor ``eta_h_gn``, dimensionless.
    tabula_ref_gain_utilisation_factor_reference: float
    #: TABULA reference specific ventilation heat transfer coefficient ``h_Ventilation``, in W/(m²K).
    tabula_ref_heat_transfer_coeff_by_ventilation_ref_in_watt_per_m2_per_kelvin: float
    #: TABULA reference ventilation heat transfer coefficient scaled to the conditioned floor area, in W/K.
    tabula_ref_heat_transfer_coeff_by_ventilation_reference_in_watt_per_kelvin: float
    #: TABULA reference specific transmission heat transfer coefficient ``h_Transmission``, in W/(m²K).
    tabula_ref_heat_transfer_coeff_by_transmission_ref_in_watt_per_m2_per_kelvin: float

    @classmethod
    def from_derived(
        cls,
        *,
        description: BuildingDescription,
        building_code: str,
        building_heat_capacity_class: str,
        buildingdata_ref: Any,
        areas: DerivedAreas,
        heat_transfer: DerivedHeatTransfer,
        building_heat_capacity_class_f_a: Tuple[Tuple[str, float], ...],
        building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin: Tuple[Tuple[str, float], ...],
        ratio_between_internal_surface_area_and_floor_area: float,
        sky_facing_surfaces_origin: str,
        row_notes: Tuple[str, ...],
    ) -> "TabulaBuildingFacts":
        """Build a :class:`TabulaBuildingFacts` record from the description, the TABULA row and the derived step results.

        The window areas and optics are read off the description, whose windows all carry the row's one set of optics.
        """
        h_ventilation = float(buildingdata_ref["h_Ventilation"].values[0])
        windows = description.solar_windows
        return cls(
            description=description,
            buildingcode=building_code,
            building_heat_capacity_class=building_heat_capacity_class,
            conditioned_floor_area_in_m2_tabula_ref=areas.conditioned_floor_area_in_m2_tabula_ref,
            scaling_factor_according_to_conditioned_living_area=areas.scaling_factor_according_to_conditioned_living_area,
            window_scaling_factor=areas.window_scaling_factor,
            windows_directions=tuple(direction for direction, _ in areas.window_areas_by_direction_in_m2),
            scaled_window_areas_in_m2=tuple(window.area_in_m2 for window in windows),
            room_height_in_m=float(buildingdata_ref["h_room"].values[0]),
            number_of_storeys_of_the_envelope=float(buildingdata_ref["n_Storey_effective_envelope"].values[0]),
            building_heat_capacity_class_f_a=building_heat_capacity_class_f_a,
            building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin=building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin,
            ratio_between_internal_surface_area_and_floor_area=ratio_between_internal_surface_area_and_floor_area,
            reduction_factor_for_non_perpedicular_radiation=windows[0].nonperpendicular_reduction_factor,
            reduction_factor_for_frame_area_fraction_of_window=windows[0].frame_area_fraction_reduction_factor,
            reduction_factor_for_external_vertical_shading=windows[0].external_shading_vertical_reduction_factor,
            total_solar_energy_transmittance_for_perpedicular_radiation=windows[0].glass_solar_transmittance,
            door_area_origin=areas.door_area_origin,
            door_u_value_origin=heat_transfer.door_u_value_origin,
            sky_facing_surfaces_origin=sky_facing_surfaces_origin,
            element_origins=heat_transfer.element_origins,
            row_notes=row_notes,
            tabula_ref_solar_heat_load_during_heating_seasons_reference_in_kilowatthour_per_m2_per_year=float(
                buildingdata_ref["q_sol"].values[0]
            ),
            tabula_ref_internal_heat_sources_reference_in_kilowatthour_per_m2_per_year=float(
                buildingdata_ref["q_int"].values[0]
            ),
            tabula_ref_total_heat_transfer_reference_in_kilowatthour_per_m2_per_year=float(
                buildingdata_ref["q_ht"].values[0]
            ),
            tabula_ref_transmission_heat_losses_ref_in_kilowatthour_per_m2_per_year=float(
                buildingdata_ref["q_ht_tr"].values[0]
            ),
            tabula_ref_ventilation_heat_losses_ref_in_kilowatthour_per_m2_per_year=float(
                buildingdata_ref["q_ht_ve"].values[0]
            ),
            tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year=float(
                buildingdata_ref["q_h_nd"].values[0]
            ),
            tabula_ref_thermal_capacity_of_building_thermal_mass_reference_in_watthour_per_m2_per_kelvin=float(
                buildingdata_ref["c_m"].values[0]
            ),
            tabula_ref_gain_utilisation_factor_reference=float(buildingdata_ref["eta_h_gn"].values[0]),
            tabula_ref_heat_transfer_coeff_by_ventilation_ref_in_watt_per_m2_per_kelvin=h_ventilation,
            tabula_ref_heat_transfer_coeff_by_ventilation_reference_in_watt_per_kelvin=(
                h_ventilation * areas.scaled_conditioned_floor_area_in_m2
            ),
            tabula_ref_heat_transfer_coeff_by_transmission_ref_in_watt_per_m2_per_kelvin=float(
                buildingdata_ref["h_Transmission"].values[0]
            ),
        )
