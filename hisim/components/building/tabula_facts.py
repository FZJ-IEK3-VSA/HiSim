"""Typed records for the facts only a TABULA building has and the intermediate results of its derivation.

A TABULA building gets its :class:`~hisim.components.building.description.BuildingDescription` from
:class:`~hisim.components.building.tabula_derivation.TabulaBuildingDerivation`, which returns
:class:`TabulaBuildingFacts` beside it: the TABULA row, the scaling factors, the per-direction window areas, the
heat-capacity-class tables, the window optics, where each element's values came from, the row's correction notes and
TABULA's ``tabula_ref_*`` benchmark indicators. An explicit building states its description directly and has no
:class:`TabulaBuildingFacts` (``None``).

This module imports neither ``pandas`` nor ``tabula_derivation``, so ``model_parameters.py`` can hold an optional
:class:`TabulaBuildingFacts` without pulling in TABULA lookups or ``pandas``.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, Tuple

from hisim.components.building.description import ElementOrigin


@dataclass(frozen=True)
class EnvelopeElement:
    """One row of the TABULA envelope-element descriptor table.

    Names the TABULA columns of an element's reference sub-areas, actual U-values and transmission adjustment factors,
    the two ``BuildingConfig`` override fields, the fixed adjustment factor when TABULA's ``b_Transmission`` columns are
    not consulted, and whether a zero reference area keeps the raw first U-value instead of dividing by zero.
    """

    element_name: str
    area_columns: Tuple[str, ...]
    u_value_columns: Tuple[str, ...]
    transmission_adjustment_columns: Tuple[str, ...]
    configured_area_field: str
    configured_u_value_field: str
    fixed_adjustment_factor: float
    keep_u_value_when_reference_area_is_zero: bool = False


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
    #: Roof element area, in m².
    roof_area_in_m2: float
    #: Window element area, in m².
    window_area_in_m2: float
    #: Ratio of the derived window area to the row's reference window area, dimensionless.
    window_scaling_factor: float
    #: Per-direction window orientations in TABULA order.
    windows_directions: Tuple[str, ...]
    #: Per-direction window areas scaled by :attr:`window_scaling_factor`, in m².
    scaled_window_areas_in_m2: Tuple[float, ...]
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
    #: Where each element's U-value and adjustment factor came from, keyed by element name.
    element_origins: Dict[str, ElementOrigin]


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
    TABULA-only metadata (the row itself, scaling factors, per-direction window areas, window optics, origins, row
    correction notes or TABULA's ``tabula_ref_*`` benchmark indicators) read them off this record.
    """

    #: Copy of the selected one-row TABULA ``pandas.DataFrame``; typed ``Any`` so this module does not import ``pandas``.
    buildingdata_ref: Any = field(compare=False)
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
    #: Effective-mass-area factor f_a per heat capacity class name, dimensionless.
    building_heat_capacity_class_f_a: Dict[str, float]
    #: Internal heat capacity f_c per heat capacity class name, in J/(m²K).
    building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin: Dict[str, float]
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
    #: Where each element's U-value and adjustment factor came from, keyed by element name.
    element_origins: Dict[str, ElementOrigin]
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
        building_code: str,
        building_heat_capacity_class: str,
        buildingdata_ref: Any,
        areas: DerivedAreas,
        heat_transfer: DerivedHeatTransfer,
        constants: DerivedConstants,
        building_heat_capacity_class_f_a: Dict[str, float],
        building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin: Dict[str, float],
        ratio_between_internal_surface_area_and_floor_area: float,
        sky_facing_surfaces_origin: str,
        row_notes: Tuple[str, ...],
    ) -> "TabulaBuildingFacts":
        """Build a :class:`TabulaBuildingFacts` record from the TABULA row and the derived step results."""
        h_ventilation = float(buildingdata_ref["h_Ventilation"].values[0])
        return cls(
            buildingdata_ref=buildingdata_ref,
            buildingcode=building_code,
            building_heat_capacity_class=building_heat_capacity_class,
            conditioned_floor_area_in_m2_tabula_ref=areas.conditioned_floor_area_in_m2_tabula_ref,
            scaling_factor_according_to_conditioned_living_area=areas.scaling_factor_according_to_conditioned_living_area,
            window_scaling_factor=areas.window_scaling_factor,
            windows_directions=areas.windows_directions,
            scaled_window_areas_in_m2=areas.scaled_window_areas_in_m2,
            building_heat_capacity_class_f_a=building_heat_capacity_class_f_a,
            building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin=building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin,
            ratio_between_internal_surface_area_and_floor_area=ratio_between_internal_surface_area_and_floor_area,
            reduction_factor_for_non_perpedicular_radiation=constants.reduction_factor_for_non_perpedicular_radiation,
            reduction_factor_for_frame_area_fraction_of_window=constants.reduction_factor_for_frame_area_fraction_of_window,
            reduction_factor_for_external_vertical_shading=constants.reduction_factor_for_external_vertical_shading,
            total_solar_energy_transmittance_for_perpedicular_radiation=constants.total_solar_energy_transmittance_for_perpedicular_radiation,
            door_area_origin=areas.door_area_origin,
            door_u_value_origin=heat_transfer.door_u_value_origin,
            sky_facing_surfaces_origin=sky_facing_surfaces_origin,
            element_origins=dict(heat_transfer.element_origins),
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
