"""The model parameters of a building: what the 5R1C model and the sizing read, computed from a building description.

Holds ``BuildingModelParameters``, which takes a ``BuildingConfig``, takes the building's description from it or from
the TABULA building derivation (``tabula_derivation.py``) and computes from it every quantity the rest of a scenario is sized
against: the element conductances, the ventilation conductance, the ISO 13790 network constants, the window
geometries and the maximum heating demand. The declaration of those facts is on the configuration, in ``config.py``;
this module is the physics behind them.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Dict, List, Mapping, Tuple, Union

import pandas as pd

from hisim import loadtypes as lt
from hisim.components.building.description import BuildingDescription, ElementDescription, ElementOrigin, SkyFacingSurfaceDescription
from hisim.components.building.envelope import EnvelopeRadiationParameters, building_sky_radiation_loss_in_watt, solar_collecting_area_in_m2
from hisim.components.building.solar_gains import OpaqueSurfaceGeometry, WindowGeometry
from hisim.components.building.tabula_corrections import TabulaCorrections
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.config import concrete

if TYPE_CHECKING:
    # config.py imports this module; only the type annotations here name the configuration.
    from hisim.components.building.config import BuildingConfig


@enum.unique
class CellarCondition(str, enum.Enum):
    """The condition of a TABULA row's cellar, as its column ``Code_CellarCond`` spells it.

    The codes and their meanings come from TABULA's EU.01 geometry method (MOBASY 2021, Annex B.1: the codes ``-``,
    ``N``, ``P``, ``C`` and ``NI``) and from the rows themselves: ``f_CellarCond``, the heated fraction of the
    cellar; ``n_Storey_effective`` against ``n_Storey_effective_envelope``; and the floor's sub-elements with their
    adjustment factors ``b_Transmission_Floor_*``. The meanings of ``NI`` and ``0`` are inferred from the rows and
    are not yet checked against Annex B.1. In the German national rows ``N`` is the code of nearly every class up to
    ``.10`` (single-family houses to 2001), ``-`` and ``NI`` are the codes of the classes ``.11`` and ``.12`` (from
    2002 on).
    """

    #: An unheated cellar outside the thermal envelope: the floor to the cellar has b = 0.5, and the cellar adds no
    #: storey to the envelope.
    UNHEATED = "N"
    #: A heated (conditioned) cellar: it adds one storey to the heated and to the envelope storey count.
    HEATED = "C"
    #: A partly heated cellar: it adds half a storey (``DE.N.MFH.03``, ``DE.N.TH.08``, ``DE.N.TH.10``).
    PARTLY_HEATED = "P"
    #: No cellar: the row states no floor to a cellar (``A_Floor_1`` = 0), its floor is ``Floor_2``, "Soil", with
    #: b = 0.5 (``DE.N.SFH.11``, ``.12``, ``DE.N.MFH.11``, ``.12``).
    NONE = "-"
    #: An unheated cellar inside the insulated envelope (inferred): the cellar adds a storey to the envelope count but
    #: not to the heated one, the floor to the cellar has b = 0 and the cellar's floor to the soil b = 0.5
    #: (``DE.N.TH.11``, ``.12``).
    UNHEATED_INSIDE_THE_ENVELOPE = "NI"
    #: The code of the synthetic-average rows only (``DE.N.SFH-TH.01-06.Gen.SyAv.*``, ``MFH-AB.*``,
    #: ``DE.TestRegion.*``), which state no geometry; read as "no cellar" by the owner on 2026-11-06.
    SYNTHETIC_AVERAGE = "0"


class BuildingModelParameters:
    """The model parameters of a building, computed from its building description.

    Terms: a building description (:class:`BuildingDescription`) states every quantity of the building in final form;
    the model parameters are what this class computes from it -- the conductance U · A · b of every envelope element,
    the thermal-bridging and ventilation conductances, their totals, the ISO 13790 constants, the window geometries
    and the maximum heating demand. An explicit building states its description in its configuration; a TABULA building
    gets it from the TABULA building derivation, which also hands on the facts only a TABULA building has (its row, the
    scaling factors, the per-direction window areas, the ``tabula_ref_*`` reference indicators).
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
    #: Conversion factor between joule and watt-hour: 1 Wh = 3600 J.
    JOULE_PER_WATT_HOUR: float = 3.6e3
    #: The transmission adjustment factor b of window and door, dimensionless: both lose their heat to the outdoor air,
    #: so their description carries no factor of its own.
    ADJUSTMENT_FACTOR_OF_WINDOW_AND_DOOR: float = 1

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
        config: BuildingConfig,
    ):
        """Compute every model parameter of the building as one explicit ordered pipeline.

        The configuration's behaviour fields come first (heating reference temperature), then the
        building description: an explicit building's own, or that of the TABULA building derivation
        with the facts only a TABULA building has. Then the model parameters from the description,
        the maximum thermal demand from those, and for a TABULA building the reference indicators last.

        Raises:
            ValueError: If the description is refused by its ranges, the opaque conductance does not lie
                strictly between 0 and the conductance between thermal mass and internal surface, or no share of
                the gains is left for the internal surface.
        """

        self.buildingconfig = config

        self.heating_reference_temperature_in_celsius = concrete(
            self.buildingconfig.heating_reference_temperature_in_celsius
        )

        self.building_heat_capacity_class = self.buildingconfig.building_heat_capacity_class

        if config.description is not None:
            #: The building description every model parameter below is computed from.
            self.description: BuildingDescription = config.description
            self._name_the_description_as_the_origin()
        else:
            derivation = TabulaBuildingDerivation(config)
            self.description = derivation.description
            self._take_the_tabula_facts(derivation)

        self.set_envelope_conductances()

        self.set_constants()

        self.get_max_thermal_building_demand()

        if config.building_code is not None:
            self.set_reference_data_from_tabula(
                buildingdata=self.buildingdata_ref,
                scaled_conditioned_floor_area_in_m2=self.scaled_conditioned_floor_area_in_m2,
            )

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
    def solar_geometries_of(cls, config: Any) -> Tuple[Tuple[WindowGeometry, ...], Tuple[OpaqueSurfaceGeometry, ...]]:
        """Return the windows, and the walls and roof planes, of a building whose configuration is not sized yet.

        They are those of the building description, the building's own or the one derived from its TABULA row, which
        reads no sized field. The model parameters also need the outside design temperature, which the sizing takes from
        the weather, for the heating load; no window, wall or roof depends on it. The preparation phase, which runs
        before the sizing, asks here.

        Args:
            config: the building configuration, or a view of it that refuses its sized fields.

        Returns:
            The same geometries :py:meth:`window_geometries` and :py:meth:`opaque_surface_geometries` give for the sized
            configuration.

        Raises:
            ZeroReferenceWindowAreaError: if the TABULA row cannot distribute the windows it is asked for.
            UnclearRoofError: if the TABULA row does not say how its roof lies.
            ValueError: if the description is refused by its ranges, or an element would pass on more radiation than it
                receives (:py:meth:`refuse_an_inward_share_above_one`).
        """
        description = config.description if config.description is not None else TabulaBuildingDerivation(config).description
        radiation = config.envelope_radiation_parameters()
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
        building_code = self.buildingconfig.building_code
        notes = () if building_code is None else TabulaCorrections.shipped().notes_of(building_code)
        return self.door_report_lines + [f"TABULA row: {note}" for note in notes]

    #: The column of the TABULA rows that states the condition of the cellar (:class:`CellarCondition`).
    CELLAR_CONDITION_COLUMN: ClassVar[str] = "Code_CellarCond"

    #: Where a house's technical room is, by the condition of its cellar. An unheated cellar is an unheated space; a
    #: heated cellar and a house without a cellar keep the technical room in the heated zone. Owner decisions of
    #: 2026-11-04: a partly heated cellar has its technical room in the heated part. Owner decision of 2026-11-06: an
    #: unheated cellar inside the insulated envelope (``NI``, whose floor above has b = 0, so the cellar stays close
    #: to the indoor temperature) and the synthetic averages (``0``) give the heated zone; both meanings are
    #: unverified against MOBASY 2021 Annex B.1.
    TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION: ClassVar[Mapping[CellarCondition, lt.InstallationLocation]] = (
        MappingProxyType(
            {
                CellarCondition.UNHEATED: lt.InstallationLocation.UNHEATED_SPACE,
                CellarCondition.HEATED: lt.InstallationLocation.HEATED_ZONE,
                CellarCondition.PARTLY_HEATED: lt.InstallationLocation.HEATED_ZONE,
                CellarCondition.NONE: lt.InstallationLocation.HEATED_ZONE,
                CellarCondition.UNHEATED_INSIDE_THE_ENVELOPE: lt.InstallationLocation.HEATED_ZONE,
                CellarCondition.SYNTHETIC_AVERAGE: lt.InstallationLocation.HEATED_ZONE,
            }
        )
    )

    @staticmethod
    def technical_room_location_of_cellar_code(cellar_code: str) -> lt.InstallationLocation:
        """Return where a house's technical room is, from the cellar code of its TABULA row.

        The code is looked up in :attr:`TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION`. For example, ``"N"`` (an
        unheated cellar) gives ``UNHEATED_SPACE``, and ``"-"`` (no cellar) gives ``HEATED_ZONE``. A code the table
        does not know is refused, so a new TABULA export cannot slip a meaning past the table.

        Args:
            cellar_code: The row's ``Code_CellarCond``, for example ``"N"``.

        Returns:
            The heated zone or an unheated space; never outdoors.

        Raises:
            ValueError: If the code is not one of :class:`CellarCondition`.
        """
        try:
            cellar_condition = CellarCondition(cellar_code)
        except ValueError:
            known = ", ".join(repr(condition.value) for condition in CellarCondition)
            raise ValueError(
                f"The TABULA cellar code {cellar_code!r} is unknown, so the technical room's location cannot be "
                f"derived from it. The known codes are {known}; pin the building's technical_room_location instead."
            ) from None
        return BuildingModelParameters.TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION[cellar_condition]

    @classmethod
    def cellar_code_of(cls, building_code: str) -> str:
        """Return the cellar code (``Code_CellarCond``) of the TABULA row a building code names.

        For example, ``"DE.N.SFH.09.Gen.ReEx.001.002"`` (a single-family house of 1995 to 2001) gives ``"N"``.

        Args:
            building_code: The TABULA/EPISCOPE code of the row.

        Returns:
            The row's cellar code as the file spells it.

        Raises:
            ValueError: If no row has that code.
        """
        frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
        cellar_codes = frame.loc[frame["Code_BuildingVariant"] == building_code, cls.CELLAR_CONDITION_COLUMN]
        if cellar_codes.empty:
            raise ValueError(f"No TABULA row has the building code {building_code!r}, so it states no cellar code.")
        return str(cellar_codes.iloc[0])

    def _take_the_tabula_facts(self, derivation: TabulaBuildingDerivation) -> None:
        """Take over the facts only a TABULA building has from its derivation, under the names other code reads.

        These are the row and the code, the reference floor area and the scaling factors, the per-direction window
        areas, the lookup tables of the heat capacity class, the row's window optics and where the door's and every
        element's values and the sky-facing surfaces came from. None of them enters the simulation, which reads
        the description alone; the row also gives the ``tabula_ref_*`` indicators the report compares with.
        """
        self.buildingdata_ref: pd.DataFrame = derivation.buildingdata_ref
        self.buildingcode = derivation.buildingcode
        self.conditioned_floor_area_in_m2_tabula_ref = derivation.conditioned_floor_area_in_m2_tabula_ref
        self.scaling_factor_according_to_conditioned_living_area = derivation.scaling_factor_according_to_conditioned_living_area
        self.window_scaling_factor = derivation.window_scaling_factor
        self.windows_directions: List[str] = derivation.windows_directions
        self.scaled_window_areas_in_m2: List[float] = derivation.scaled_window_areas_in_m2
        # Copied per instance so a caller mutating its lookup table cannot affect other instances.
        self.building_heat_capacity_class_f_a: Dict[str, float] = {
            capacity_class.value: factor for capacity_class, factor in derivation.BUILDING_HEAT_CAPACITY_CLASS_F_A.items()
        }
        self.building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin: Dict[str, float] = {
            capacity_class.value: capacity
            for capacity_class, capacity in derivation.BUILDING_HEAT_CAPACITY_CLASS_F_C_IN_JOULE_PER_M2_PER_KELVIN.items()
        }
        self.ratio_between_internal_surface_area_and_floor_area = derivation.RATIO_BETWEEN_INTERNAL_SURFACE_AREA_AND_FLOOR_AREA
        self.reduction_factor_for_non_perpedicular_radiation = derivation.reduction_factor_for_non_perpedicular_radiation
        self.reduction_factor_for_frame_area_fraction_of_window = derivation.reduction_factor_for_frame_area_fraction_of_window
        self.reduction_factor_for_external_vertical_shading = derivation.reduction_factor_for_external_vertical_shading
        self.total_solar_energy_transmittance_for_perpedicular_radiation = (
            derivation.total_solar_energy_transmittance_for_perpedicular_radiation
        )
        self._door_area_origin = derivation.door_area_origin
        self._door_u_value_origin = derivation.door_u_value_origin
        self._sky_facing_surfaces_origin = derivation.SKY_FACING_SURFACES_ORIGIN
        self._element_origins: Mapping[str, ElementOrigin] = derivation.element_origins

    #: Where every value of an explicit building comes from, in :meth:`element_values` and the door's and the sky-facing
    #: surfaces' report lines.
    EXPLICIT_ORIGIN: ClassVar[str] = "description"

    def _name_the_description_as_the_origin(self) -> None:
        """Name the description as the origin of an explicit building's element values, door and sky-facing surfaces.

        An explicit building has no row: each element's U-value comes from the description, and its adjustment factor
        is the description's b, for window and door 1.
        """
        description = self.description
        self._door_area_origin = self._door_u_value_origin = self._sky_facing_surfaces_origin = self.EXPLICIT_ORIGIN
        self._element_origins = {
            element_name: ElementOrigin(
                u_value_origin=self.EXPLICIT_ORIGIN,
                fixed_adjustment_factor=adjustment_factor,
                adjustment_factor_from_tabula_row=False,
            )
            for element_name, adjustment_factor in (
                ("floor", description.floor.adjustment_factor),
                ("wall", description.wall.adjustment_factor),
                ("roof", description.roof.adjustment_factor),
                ("window", self.ADJUSTMENT_FACTOR_OF_WINDOW_AND_DOOR),
                ("door", self.ADJUSTMENT_FACTOR_OF_WINDOW_AND_DOOR),
            )
        }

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
                fixed_adjustment_factor=self._element_origins[element_name].fixed_adjustment_factor,
                adjustment_factor_from_tabula_row=self._element_origins[element_name].adjustment_factor_from_tabula_row,
                u_value_origin=self._element_origins[element_name].u_value_origin,
            )
            for element_name, u_value, adjustment_factor in (
                ("floor", self.floor_u_value_in_watt_per_m2_per_kelvin, self.floor_adjustment_factor_from_tabula),
                ("wall", self.facade_u_value_in_watt_per_m2_per_kelvin, self.facade_adjustment_factor_from_tabula),
                ("roof", self.roof_u_value_in_watt_per_m2_per_kelvin, self.roof_adjustment_factor_from_tabula),
                ("window", self.window_u_value_in_watt_per_m2_per_kelvin, self.window_adjustment_factor_from_tabula),
                ("door", self.door_u_value_in_watt_per_m2_per_kelvin, self.door_adjustment_factor_from_tabula),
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
        radiation = self.buildingconfig.envelope_radiation_parameters()
        self.refuse_an_inward_share_above_one(description, radiation)
        #: Φ_sky, all the heat the envelope radiates to the sky, in W; what the zone loses of it is
        #: :attr:`sky_radiation_loss_of_heated_zone_in_watt`.
        self.sky_radiation_loss_in_watt = building_sky_radiation_loss_in_watt(
            description.sky_facing_surfaces, description.solar_windows, description.window, description.door, radiation
        )
        self._opaque_surface_geometries: Tuple[OpaqueSurfaceGeometry, ...] = self.opaque_surface_geometries_of_description(description, radiation)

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
        if self.buildingconfig.max_thermal_building_demand_in_watt is None:

            self.max_thermal_building_demand_in_watt = (
                self.total_heat_conductance_transmission + self.total_heat_conductance_ventilation
            ) * (
                self.INDOOR_DESIGN_TEMPERATURE_IN_CELSIUS
                - self.heating_reference_temperature_in_celsius
            )
        else:
            self.max_thermal_building_demand_in_watt = self.buildingconfig.max_thermal_building_demand_in_watt

    def set_reference_data_from_tabula(
        self, buildingdata: pd.DataFrame, scaled_conditioned_floor_area_in_m2: float
    ) -> None:
        """Read the TABULA reference indicators off the building row into named attributes.

        This replaces the former eleven-float positional tuple return that ``__init__``
        unpacked into attributes (cleanup phase 3, hazard 1): two attribute names in that
        tuple differed only by a ``ref``/``reference`` spelling and their unit suffix, so
        a positional swap would have been invisible at the call site. Each attribute is
        now assigned directly next to the TABULA column, comment and unit it belongs to,
        which makes the pairing reviewable in one place. Values, column reads and read
        order are unchanged.
        """
        # Floor area related heat load during heating season
        # reference taken from TABULA (* Check header) Q_sol [kWh/m2.a], before q_sol_ref (or solar heat sources?)
        self.tabula_ref_solar_heat_load_during_heating_seasons_reference_in_kilowatthour_per_m2_per_year = float(
            buildingdata["q_sol"].values[0]
        )
        # Floor area related internal heat sources during heating season
        # reference taken from TABULA (* Check header) as Q_int [kWh/m2.a], before q_int_ref
        self.tabula_ref_internal_heat_sources_reference_in_kilowatthour_per_m2_per_year = float(
            buildingdata["q_int"].values[0]
        )
        # Floor area related annual losses
        # reference taken from TABULA (* Check header) as Q_ht [kWh/m2.a], before q_ht_ref
        self.tabula_ref_total_heat_transfer_reference_in_kilowatthour_per_m2_per_year = float(
            buildingdata["q_ht"].values[0]
        )
        # transmission heat losses
        self.tabula_ref_transmission_heat_losses_ref_in_kilowatthour_per_m2_per_year = float(
            buildingdata["q_ht_tr"].values[0]
        )
        # ventilation heat losses
        self.tabula_ref_ventilation_heat_losses_ref_in_kilowatthour_per_m2_per_year = float(
            buildingdata["q_ht_ve"].values[0]
        )
        # Energy need for heating
        # reference taken from TABULA (* Check header) as Q_H_nd [kWh/m2.a], before q_h_nd_ref
        self.tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year = float(
            buildingdata["q_h_nd"].values[0]
        )
        # Internal heat capacity per m2 reference area [Wh/(m^2.K)] (TABULA: Internal heat capacity)
        self.tabula_ref_thermal_capacity_of_building_thermal_mass_reference_in_watthour_per_m2_per_kelvin = float(
            buildingdata["c_m"].values[0]
        )
        # gain utilisation factor eta_h_gn
        self.tabula_ref_gain_utilisation_factor_reference = float(buildingdata["eta_h_gn"].values[0])

        # Heat transfer coefficient by ventilation in watt per m2 per kelvin (TABULA column h_Ventilation)
        self.tabula_ref_heat_transfer_coeff_by_ventilation_ref_in_watt_per_m2_per_kelvin = float(
            buildingdata["h_Ventilation"].values[0]
        )
        # Heat transfer coefficient by ventilation in watt per kelvin
        # (the same TABULA column, made absolute with the scaled conditioned floor area)
        self.tabula_ref_heat_transfer_coeff_by_ventilation_reference_in_watt_per_kelvin = (
            float(buildingdata["h_Ventilation"].values[0]) * scaled_conditioned_floor_area_in_m2
        )

        # Heat transfer coefficient by transmission in watt per m2 per kelvin (TABULA column h_Transmission)
        self.tabula_ref_heat_transfer_coeff_by_transmission_ref_in_watt_per_m2_per_kelvin = float(
            buildingdata["h_Transmission"].values[0]
        )
