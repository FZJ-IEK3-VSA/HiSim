"""The TABULA building derivation: a TABULA building specification turned into a building description.

A TABULA building is specified by a TABULA/EPISCOPE code and a few adjustments of the configuration: the heat
capacity class, the floor area or the base area, the apartment count and the area and U-value overrides of the five
envelope elements. :class:`TabulaBuildingDerivation` reads the row the code names, in which the corrections of the
published table (:class:`~hisim.components.building.tabula_corrections.TabulaCorrections`) are in place, scales it to the floor area,
weights the U-values of the element's sub-areas, takes the transmission adjustment factors from the row, estimates a
missing door, rescales the per-direction windows, takes C_m and A_m from the heat capacity class and derives the
apartment count. Its result is a :class:`hisim.components.building.description.BuildingDescription`, the same object an
explicitly described building states by hand, plus a typed :class:`~hisim.components.building.tabula_facts.TabulaBuildingFacts`
record holding the facts only a TABULA building has: the code, the scaling factors, the per-direction window
areas, where each element's values came from, the row's correction notes and the ``tabula_ref_*`` indicators.

Every step of the derivation is a pure class method that returns its result without mutating an instance, so callers
and tests can run one step or a whole derivation over a given row directly. The order of every arithmetic operation is
pinned: the characterization golden (``tests/goldens/building_model_parameters.json``) holds the result of this
derivation bit for bit for every code of the catalogue.
"""

from __future__ import annotations

import enum
import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pandas as pd

from hisim import loadtypes as lt, log, utils
from hisim.components.building.description import (
    BuildingDescription,
    ElementDescription,
    ElementOrigin,
    ElementOrigins,
    OpaqueElementDescription,
    SkyFacingSurfaceDescription,
    WindowDescription,
)
from hisim.components.building.summation import left_associated_float_sum
from hisim.components.building.tabula_corrections import TabulaCorrections
from hisim.components.building.tabula_facts import DerivedAreas, DerivedConstants, DerivedHeatTransfer, EnvelopeElement, TabulaBuildingFacts
from hisim.components.building.tabula_surfaces import TabulaSkyFacingSurfaces, UnclearRoofError

if TYPE_CHECKING:
    # config.py imports this module; only the type annotations here name the configuration.
    from hisim.components.building.config import BuildingConfig


class ZeroReferenceWindowAreaError(ValueError):

    """Raised for a TABULA row whose reference window areas are both zero, when windows are asked of it.

    The window area, its U-value and its transmission losses come from the row's reference
    window areas (``A_Window_1`` and ``A_Window_2``); the per-direction window areas that carry
    the solar gains are the row's ``A_Window_<direction>`` columns rescaled so their sum matches
    that window area. A row whose reference window areas are both zero has no distribution to
    rescale, which makes two cases inconsistent, and both are refused by name (hisim-component-physics-4g9.1):

    * A window area configured for such a row would count in the transmission losses while it
      vanished from every orientation.
    * A row that states its windows only per direction -- zero reference areas but a non-zero
      per-direction total -- would silently lose every window it has, whether or not a window area is
      configured. The published table has three such rows, ``ES.ME.MFH.05.Gen.ReEx.001.001/.002/.003``;
      the corrections file gives them their total (:class:`TabulaCorrections`).

    A row with no window data anywhere keeps a window area and scaling factor of 0. A caller
    who wants windows has to name a row whose reference window areas carry them.
    """


@enum.unique
class HeatCapacityClass(str, enum.Enum):
    """How heavy a building's construction is, as ``building_heat_capacity_class`` of its configuration spells it.

    The five classes are those of ISO 13790, table 12. The class decides the thermal capacity and the effective mass area
    per square metre of floor.
    """

    VERY_LIGHT = "very light"
    LIGHT = "light"
    MEDIUM = "medium"
    HEAVY = "heavy"
    VERY_HEAVY = "very heavy"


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


class TabulaBuildingDerivation:
    """The TABULA building derivation: the building description and TABULA-only facts of one TABULA specification.

    Built from a ``BuildingConfig`` that names a TABULA code, it runs one explicit ordered pipeline of pure class
    methods: :meth:`lookup_row`, :meth:`derive_areas`, :meth:`derive_heat_transfer`, :meth:`derive_constants`,
    :meth:`build_description` and :meth:`build_tabula_facts`. The flat overrides of the configuration act here and
    nowhere else.

    The results are :attr:`description` (:class:`BuildingDescription`) and :attr:`tabula_facts`
    (:class:`TabulaBuildingFacts`). :meth:`derive_from_row` derives the same from a given row, and
    :meth:`description_and_facts_of` also takes a building that states its description itself.
    """

    #: Process-wide cache of the TABULA housing CSV (class-scoped per repo convention).
    #: The file is static for the lifetime of a process, so it is read at most once and
    #: shared by every instantiation instead of being re-parsed per instance.
    _housing_reference_dataframe: ClassVar[Optional[pd.DataFrame]] = None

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

    #: Dimensionless ratio between the total internal surface area and the conditioned
    #: floor area; A_at from ISO 13790 (7.2.2.2, eq. 9, p. 36), before labeled lambda_at.
    RATIO_BETWEEN_INTERNAL_SURFACE_AREA_AND_FLOOR_AREA: float = 4.5
    #: Average living area per apartment in Germany in 2021 [m2], from the table at
    #: https://www.umweltbundesamt.de/daten/private-haushalte-konsum/wohnen/wohnflaeche#zahl-der-wohnungen-gestiegen
    AVERAGE_LIVING_AREA_PER_APARTMENT_IN_2021_IN_M2: float = 92.1
    #: The fewest apartments a residential building has. The count derived from the floor area is truncated, which
    #: gives 0 below one average apartment; such a house still has one, and the sizing laws need at least one.
    MINIMUM_NUMBER_OF_APARTMENTS: int = 1
    #: Fallback conditioned floor area [m2] used when TABULA's A_C_Ref is 0 and the config
    #: provides no floor area either (findings log entry 3; a magic default, logged only).
    FALLBACK_CONDITIONED_FLOOR_AREA_IN_M2: float = 500.0
    #: Thermal-bridging surcharge delta_U [W/(m2 K)] substituted when the TABULA row says 0
    #: (findings log entry 6; a physics question for the design review, value unchanged).
    THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_IN_WATT_PER_M2_PER_KELVIN: float = 0.1
    #: Transmission adjustment factor b applied to a floor whose U-value comes from the
    #: config instead of TABULA; the code does not document where the 0.5 comes from.
    FLOOR_ADJUSTMENT_FACTOR_FOR_CONFIGURED_U_VALUE: float = 0.5
    #: Effective-mass-area factor f_a per building heat capacity class, from ISO 13790,
    #: table 12, p. 69/70; multiplied with the conditioned floor area it gives the
    #: effective mass area A_m.
    BUILDING_HEAT_CAPACITY_CLASS_F_A: ClassVar[Mapping[HeatCapacityClass, float]] = MappingProxyType(
        {
            HeatCapacityClass.VERY_LIGHT: 2.5,
            HeatCapacityClass.LIGHT: 2.5,
            HeatCapacityClass.MEDIUM: 2.5,
            HeatCapacityClass.HEAVY: 3.0,
            HeatCapacityClass.VERY_HEAVY: 3.5,
        }
    )
    #: Internal heat capacity f_c [J/(m2 K)] per building heat capacity class, from ISO
    #: 13790, table 12, p. 69/70; multiplied with the conditioned floor area it gives the
    #: thermal capacity of the building mass.
    BUILDING_HEAT_CAPACITY_CLASS_F_C_IN_JOULE_PER_M2_PER_KELVIN: ClassVar[Mapping[HeatCapacityClass, float]] = MappingProxyType(
        {
            HeatCapacityClass.VERY_LIGHT: 8e4,
            HeatCapacityClass.LIGHT: 1.1e5,
            HeatCapacityClass.MEDIUM: 1.65e5,
            HeatCapacityClass.HEAVY: 2.6e5,
            HeatCapacityClass.VERY_HEAVY: 3.7e5,
        }
    )

    # The envelope-element table: one descriptor per element, consumed by the explicit
    # area and heat-transfer steps derive_areas and derive_heat_transfer. Adding an element
    # means adding a descriptor here plus its named values in those two steps.

    #: Floor: two TABULA sub-areas, and the only element whose configured-U-value branch
    #: uses an adjustment factor other than 1 (the undocumented 0.5).
    FLOOR_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="floor",
        area_columns=("A_Floor_1", "A_Floor_2"),
        u_value_columns=("U_Actual_Floor_1", "U_Actual_Floor_2"),
        transmission_adjustment_columns=("b_Transmission_Floor_1", "b_Transmission_Floor_2"),
        config_field_prefix="floor",
        fixed_adjustment_factor=FLOOR_ADJUSTMENT_FACTOR_FOR_CONFIGURED_U_VALUE,
    )
    #: Wall: the only element with three TABULA sub-areas. Its derived attributes and
    #: config fields are named "facade" while the TABULA columns say "Wall".
    WALL_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="wall",
        area_columns=("A_Wall_1", "A_Wall_2", "A_Wall_3"),
        u_value_columns=("U_Actual_Wall_1", "U_Actual_Wall_2", "U_Actual_Wall_3"),
        transmission_adjustment_columns=("b_Transmission_Wall_1", "b_Transmission_Wall_2", "b_Transmission_Wall_3"),
        config_field_prefix="facade",
        fixed_adjustment_factor=1,
    )
    #: Roof: two TABULA sub-areas, adjustment factor 1 when the U-value is configured.
    ROOF_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="roof",
        area_columns=("A_Roof_1", "A_Roof_2"),
        u_value_columns=("U_Actual_Roof_1", "U_Actual_Roof_2"),
        transmission_adjustment_columns=("b_Transmission_Roof_1", "b_Transmission_Roof_2"),
        config_field_prefix="roof",
        fixed_adjustment_factor=1,
    )
    #: Window: no b_Transmission columns (factor is always 1), and its own zero-area guard,
    #: the same rule the door's descriptor declares: a row whose reference window areas
    #: are both zero keeps the raw U_Actual_Window_1 instead of dividing the weighted
    #: average by zero (hisim-component-physics-4g9.1). The per-direction area scaling remains the one
    #: legitimate special case the table does not cover; it lives as an explicit
    #: window-specific step in derive_areas, which scales by 0 for a row
    #: with no window data anywhere and refuses a zero-reference row that states its windows
    #: per direction only, or that is given a configured window area
    #: (``ZeroReferenceWindowAreaError``). A row that reaches the U-value guard therefore
    #: has a window area of 0.
    WINDOW_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="window",
        area_columns=("A_Window_1", "A_Window_2"),
        u_value_columns=("U_Actual_Window_1", "U_Actual_Window_2"),
        transmission_adjustment_columns=(),
        config_field_prefix="window",
        fixed_adjustment_factor=1,
        keep_u_value_when_reference_area_is_zero=True,
    )
    #: Door: a single TABULA sub-area, no b_Transmission columns, and the zero-area guard
    #: that keeps the raw U-value when A_Door_1 is 0 instead of dividing by it. A row
    #: whose A_Door_1 is 0 is not left doorless when TABULA estimates a door for it: the
    #: door-specific steps :py:meth:`_door_area_in_m2_and_origin` and
    #: :py:meth:`_door_u_value_adjustment_factor_and_origin` substitute the row's
    #: A_Estim_Door and a door U-value for the missing reference door. A row whose
    #: A_Door_1 is positive but whose U_Actual_Door_1 is 0 likewise gets a real U-value,
    #: from its own U_Door_1 or from the same estimate as a doorless row.
    DOOR_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="door",
        area_columns=("A_Door_1",),
        u_value_columns=("U_Actual_Door_1",),
        transmission_adjustment_columns=(),
        config_field_prefix="door",
        fixed_adjustment_factor=1,
        keep_u_value_when_reference_area_is_zero=True,
    )

    #: Directions for which TABULA lists per-direction window areas (the
    #: ``A_Window_<direction>`` columns), in the order the per-direction scaling reads
    #: them and in which ``scaled_window_areas_in_m2`` is laid out.
    WINDOWS_DIRECTIONS: ClassVar[Tuple[str, ...]] = ("South", "East", "North", "West", "Horizontal")
    #: The name of the horizontal direction in :attr:`WINDOWS_DIRECTIONS`.
    HORIZONTAL_WINDOW_DIRECTION: ClassVar[str] = "Horizontal"
    #: The azimuth in degrees of each TABULA window direction, 180 being south: those of the facades, and ``None`` for the
    #: horizontal direction, which has no azimuth.
    WINDOW_DIRECTION_AZIMUTHS_IN_DEGREES: ClassVar[Mapping[str, Optional[float]]] = MappingProxyType(
        {**TabulaSkyFacingSurfaces.FACADE_AZIMUTHS_IN_DEGREES, HORIZONTAL_WINDOW_DIRECTION: None}
    )

    #: TABULA column holding the typology's own estimate of the door area [m2]. It is
    #: filled in on every row whose ``A_Door_1`` is 0, and it stands in for the reference
    #: door area of such a row (see :py:meth:`_door_area_in_m2_and_origin`).
    ESTIMATED_DOOR_AREA_COLUMN: ClassVar[str] = "A_Estim_Door"
    #: TABULA column holding the row's own door U-value [W/(m2 K)], before any refurbishment.
    #: A row of any variant that states a door area, no door measure code and a
    #: ``U_Actual_Door_1`` of 0 uses this column when it is positive: TABULA records no door
    #: work for such a row, so the door is taken as it is. 56 TABULA rows take it (47 of
    #: variant 002, 6 of 003, 3 of 001).
    UNREFURBISHED_DOOR_U_VALUE_COLUMN: ClassVar[str] = "U_Door_1"
    #: Door U-value [W/(m2 K)] of an estimated door when neither its own row nor any
    #: national row of its country states a door U-value (Denmark lists no door at all).
    #: The value is the U-value of TABULA's existing Irish door construction
    #: ``IE.Door.ReEx.01.01``, the construction chosen for patching the doorless Irish
    #: band-05 rows. TO BE REVIEWED: it is a plausible old-door value, not a
    #: country-specific one.
    DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN: float = 3.0
    #: Process-wide cache of the national mean door U-values, keyed by (country, variant)
    #: and by (country, ``None``) for the mean over all variants; built on first use from
    #: the cached TABULA frame (see :py:meth:`national_mean_door_u_values`).
    _national_mean_door_u_values: ClassVar[Optional[Dict[Tuple[str, Optional[str]], float]]] = None
    #: A TABULA code's country prefix; a national row's code continues with ``.N.``.
    COUNTRY_CODE_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"^(?P<country>[A-Z]{2})\.")
    NATIONAL_CODE_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"^(?P<country>[A-Z]{2})\.N\.")
    #: A TABULA code's refurbishment variant, its final three digits: ``001`` is the existing
    #: state, ``002``/``003`` and e.g. Ireland's ``011``/``013`` are refurbished states.
    VARIANT_CODE_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"\.(?P<variant>\d{3})$")

    #: The fields of the TABULA building specification that adjust the row, in the order the ``source`` of the
    #: description names those that are set.
    OVERRIDE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "absolute_conditioned_floor_area_in_m2",
        "total_base_area_in_m2",
        "number_of_apartments",
        "floor_u_value_in_watt_per_m2_per_kelvin",
        "floor_area_in_m2",
        "facade_u_value_in_watt_per_m2_per_kelvin",
        "facade_area_in_m2",
        "roof_u_value_in_watt_per_m2_per_kelvin",
        "roof_area_in_m2",
        "window_u_value_in_watt_per_m2_per_kelvin",
        "window_area_in_m2",
        "door_u_value_in_watt_per_m2_per_kelvin",
        "door_area_in_m2",
    )

    def __init__(self, config: BuildingConfig) -> None:
        """Derive the building description and TABULA-only facts of a TABULA building configuration.

        Args:
            config: A building configuration that names a TABULA code.

        Raises:
            ZeroReferenceWindowAreaError: If the row's windows cannot be distributed over the directions.
            UnclearRoofError: If the row's roof faces the sky and the row does not say how it lies.
            ValueError: If the configuration names no TABULA code or one the table does not have, or the derived
                description is refused by its ranges; the message names the code.
        """
        self.description: BuildingDescription
        self.tabula_facts: TabulaBuildingFacts
        building_code = self._require_tabula_code(config)
        row = self.lookup_row(building_code, building_name=config.component_id.name)
        self.description, self.tabula_facts = self.derive_from_row(config, row)

    @classmethod
    def description_and_facts_of(cls, config: BuildingConfig) -> Tuple[BuildingDescription, Optional[TabulaBuildingFacts]]:
        """Return the building description a configuration stands for, and the TABULA facts of a TABULA building.

        An explicit building states its description itself and has no such facts; a TABULA building gets both from its
        row. No sized field is read, so a preparation step may pass its view of an unsized configuration.

        Args:
            config: The configuration of a TABULA or an explicit building.

        Returns:
            ``(description, tabula_facts)``, the facts ``None`` for an explicit building.
        """
        if config.description is not None:
            return config.description, None
        derivation = cls(config)
        return derivation.description, derivation.tabula_facts

    @classmethod
    def derive_from_row(cls, config: BuildingConfig, buildingdata_ref: Any) -> Tuple[BuildingDescription, TabulaBuildingFacts]:
        """Run the full derivation pipeline over a given one-row TABULA table copy without looking the code up.

        A row that states no door U-value still reads the table, for the mean door of its country.

        Args:
            config: A building configuration naming a TABULA code and heat capacity class.
            buildingdata_ref: A one-row DataFrame (or column-keyed mapping of single-element views) holding the row.

        Returns:
            ``(description, tabula_facts)`` derived from that row.

        Raises:
            ValueError: If the row is that of another code than the configuration names: the door and the corrections
                go by the code, so the building would be a mixture of the two.
        """
        building_code = cls._require_tabula_code(config)
        row_code = str(buildingdata_ref["Code_BuildingVariant"].values[0])
        if row_code != building_code:
            raise ValueError(f"The building names the TABULA code {building_code!r}, but the given row is that of {row_code!r}.")
        areas = cls.derive_areas(config, buildingdata_ref)
        heat_transfer = cls.derive_heat_transfer(config, buildingdata_ref, areas.door_area_in_m2)
        constants = cls.derive_constants(config, buildingdata_ref, areas)
        description = cls.build_description(config, buildingdata_ref, areas, heat_transfer, constants)
        tabula_facts = cls.build_tabula_facts(config, buildingdata_ref, areas, heat_transfer, description)
        return description, tabula_facts

    @staticmethod
    def _require_tabula_code(config: BuildingConfig) -> str:
        """Refuse a configuration that names no TABULA code or heat capacity class and return its code."""
        if config.building_code is None or config.building_heat_capacity_class is None:
            raise ValueError(
                f"The building {config.component_id.name!r} names no TABULA code: an explicit building states its "
                "description itself, and no TABULA building derivation replaces it."
            )
        return config.building_code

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
        return TabulaBuildingDerivation.TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION[cellar_condition]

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
        frame = cls.read_housing_reference_dataframe()
        cellar_codes = frame.loc[frame["Code_BuildingVariant"] == building_code, cls.CELLAR_CONDITION_COLUMN]
        if cellar_codes.empty:
            raise ValueError(f"No TABULA row has the building code {building_code!r}, so it states no cellar code.")
        return str(cellar_codes.iloc[0])

    @classmethod
    def read_housing_reference_dataframe(cls) -> pd.DataFrame:
        """Return the TABULA housing CSV, corrected, as a DataFrame, reading the file at most once per process.

        The corrections of ``inputs/housing/tabula_corrections.yaml`` are in place (:class:`TabulaCorrections`);
        the file itself is as published.

        The parsed frame is cached in a class attribute because the file is static for the
        lifetime of a process, and parsing its 3281 rows dominates the construction cost of the
        model parameters. The cached frame is shared, so callers must never mutate
        it; :py:meth:`lookup_row` copies the selected row before exposing it.
        """
        housing_reference_dataframe = cls._housing_reference_dataframe
        if housing_reference_dataframe is None:
            housing_reference_dataframe = TabulaCorrections.shipped().applied_to(
                pd.read_csv(
                    utils.HISIMPATH["housing"],
                    decimal=",",
                    sep=";",
                    encoding="cp1252",
                    low_memory=False,
                )
            )
            cls._housing_reference_dataframe = housing_reference_dataframe
        return housing_reference_dataframe

    @classmethod
    def national_mean_door_u_values(cls) -> Dict[Tuple[str, Optional[str]], float]:
        """Return the national mean TABULA door U-values [W/(m2 K)], computed at most once per process.

        A mean runs over a country's national rows (codes ``<CC>.N.…``) that state a door,
        i.e. whose ``A_Door_1`` and ``U_Actual_Door_1`` are both positive. The key
        ``(country, variant)`` holds the mean over the rows of one refurbishment variant
        (the code's final three digits), so an unrefurbished doorless house is not given a
        partly refurbished door; the key ``(country, None)`` holds the mean over every
        variant. The U-values are summed left to right in the file's row order, so the value
        does not depend on a library's summation algorithm. A key without such a row is
        absent from the mapping. The means are the door U-value of a door whose own row
        states neither a positive ``U_Actual_Door_1`` nor, for a row with a door area, a
        positive ``U_Door_1`` (see :py:meth:`_door_u_value_adjustment_factor_and_origin`).
        """
        national_mean_door_u_values = cls._national_mean_door_u_values
        if national_mean_door_u_values is None:
            frame = cls.read_housing_reference_dataframe()
            # The door descriptor names exactly one TABULA sub-area and one U-value column.
            door_u_values_by_key: Dict[Tuple[str, Optional[str]], List[float]] = {}
            for code, door_area_in_m2, door_u_value in zip(
                frame["Code_BuildingVariant"],
                frame[cls.DOOR_ELEMENT.area_columns[0]],
                frame[cls.DOOR_ELEMENT.u_value_columns[0]],
                strict=True,
            ):
                match = cls.NATIONAL_CODE_PATTERN.match(code) if isinstance(code, str) else None
                if match is None or not (door_area_in_m2 > 0 and door_u_value > 0):
                    continue
                country = match.group("country")
                door_u_values_by_key.setdefault((country, None), []).append(float(door_u_value))
                variant_match = cls.VARIANT_CODE_PATTERN.search(code)
                if variant_match is not None:
                    door_u_values_by_key.setdefault((country, variant_match.group("variant")), []).append(
                        float(door_u_value)
                    )
            national_mean_door_u_values = {
                key: left_associated_float_sum(door_u_values) / len(door_u_values)
                for key, door_u_values in door_u_values_by_key.items()
            }
            cls._national_mean_door_u_values = national_mean_door_u_values
        return national_mean_door_u_values

    @classmethod
    def lookup_row(cls, building_code: str, building_name: str = "") -> pd.DataFrame:
        """Return a copy of the TABULA row named by ``building_code``.

        Raises:
            ValueError: If no row has that code; the message names the building and the code.
        """
        d_f = cls.read_housing_reference_dataframe()
        # Copied, so the shared cached frame stays untouched.
        buildingdata_ref = d_f.loc[d_f["Code_BuildingVariant"] == building_code].copy()
        if buildingdata_ref.empty:
            raise ValueError(
                f"The building {building_name!r} names the TABULA code {building_code!r}, which no row of the TABULA table has."
            )
        return buildingdata_ref

    @classmethod
    def derive_areas(cls, config: BuildingConfig, buildingdata_ref: Any) -> DerivedAreas:
        """Derive every envelope area and scaling factor from one TABULA row and the configuration.

        The conditioned floor area and its scaling factor come first because every
        TABULA-sourced area is scaled with that factor; then each envelope element's area
        is assigned by name from the shared :py:meth:`_scaled_element_area_in_m2` helper
        and the element's table descriptor. The window's per-direction scaling follows its area as the one element
        special case the table does not cover: the per-direction TABULA window areas are
        rescaled so their total matches the resulting window area, which divides by the
        TABULA reference window area — zero for some codes, for which the scaling factor
        is 0 instead of a division by zero when the row has no window data anywhere, and a
        ``ZeroReferenceWindowAreaError`` when the row states its windows per direction only
        or a window area is configured for it (findings log entries 1 and 2, hisim-component-physics-4g9.1).
        The door follows as the second special case: a row without a reference door area
        gets TABULA's estimated door area.

        Raises:
            ZeroReferenceWindowAreaError: If the row's windows cannot be distributed over the directions.
        """
        # Reference area [m^2] (TABULA: Reference floor area A_C_Ref )Ref: ISO standard 7.2.2.2
        conditioned_floor_area_in_m2_tabula_ref = float(buildingdata_ref["A_C_Ref"].values[0])
        scaling_factor, scaled_conditioned_floor_area_in_m2 = cls.get_scaling_factor_according_to_conditioned_living_area(
            config=config,
            conditioned_floor_area_in_m2_tabula_ref=conditioned_floor_area_in_m2_tabula_ref,
        )

        floor_area_in_m2 = cls._scaled_element_area_in_m2(config, buildingdata_ref, cls.FLOOR_ELEMENT, scaling_factor)
        facade_area_in_m2 = cls._scaled_element_area_in_m2(config, buildingdata_ref, cls.WALL_ELEMENT, scaling_factor)
        roof_area_in_m2 = cls._scaled_element_area_in_m2(config, buildingdata_ref, cls.ROOF_ELEMENT, scaling_factor)
        window_area_in_m2 = cls._scaled_element_area_in_m2(config, buildingdata_ref, cls.WINDOW_ELEMENT, scaling_factor)

        # Window special case: rescale the per-direction TABULA window areas so their
        # total matches the window area derived above. The divisor is the *reference*
        # window area (findings log entries 1 and 2, hisim-component-physics-4g9.1). A code whose reference
        # areas are both zero has no distribution to rescale. When the row has no window
        # data anywhere the factor is 0, consistent with the window area of 0 derived from
        # the same reference. When it states its windows per direction only, those windows
        # would vanish silently, and a configured window area would count in the
        # transmission losses but vanish from every orientation: both are refused by name.
        tabula_reference_window_area_in_m2 = cls.WINDOW_ELEMENT.reference_area_in_m2(buildingdata_ref)
        if tabula_reference_window_area_in_m2 == 0:
            cls._refuse_windows_without_a_reference_window_area(config, buildingdata_ref, window_area_in_m2)
            window_scaling_factor = 0.0
        else:
            window_scaling_factor = window_area_in_m2 / tabula_reference_window_area_in_m2
        window_areas_by_direction_in_m2 = tuple(
            (windows_direction, float(buildingdata_ref["A_Window_" + windows_direction].iloc[0]) * window_scaling_factor)
            for windows_direction in cls.WINDOWS_DIRECTIONS
        )

        # Door special case: a row without a reference door area gets TABULA's estimated
        # door instead of none (see _door_area_in_m2_and_origin).
        door_area_in_m2, door_area_origin = cls._door_area_in_m2_and_origin(config, buildingdata_ref, scaling_factor)
        return DerivedAreas(
            conditioned_floor_area_in_m2_tabula_ref=conditioned_floor_area_in_m2_tabula_ref,
            scaling_factor_according_to_conditioned_living_area=scaling_factor,
            scaled_conditioned_floor_area_in_m2=scaled_conditioned_floor_area_in_m2,
            floor_area_in_m2=floor_area_in_m2,
            facade_area_in_m2=facade_area_in_m2,
            facade_scaling_factor=cls._sub_area_scaling_factor(config, buildingdata_ref, cls.WALL_ELEMENT, scaling_factor, facade_area_in_m2),
            roof_area_in_m2=roof_area_in_m2,
            roof_scaling_factor=cls._sub_area_scaling_factor(config, buildingdata_ref, cls.ROOF_ELEMENT, scaling_factor, roof_area_in_m2),
            window_area_in_m2=window_area_in_m2,
            window_scaling_factor=window_scaling_factor,
            window_areas_by_direction_in_m2=window_areas_by_direction_in_m2,
            door_area_in_m2=door_area_in_m2,
            door_area_origin=door_area_origin,
        )

    @classmethod
    def derive_heat_transfer(cls, config: BuildingConfig, buildingdata_ref: Any, door_area_in_m2: float) -> DerivedHeatTransfer:
        """Derive the U-value and the transmission adjustment factor of every envelope element.

        For each envelope element the U-value and transmission adjustment factor come by
        name from the shared :py:meth:`_element_u_value_and_adjustment_factor` helper and
        the element's table descriptor; the door has its own origin rules. Where each
        U-value came from is recorded in the result's ``element_origins``.
        """
        floor_u, floor_b, floor_origin = cls._recorded_element_values(config, buildingdata_ref, cls.FLOOR_ELEMENT)
        facade_u, facade_b, wall_origin = cls._recorded_element_values(config, buildingdata_ref, cls.WALL_ELEMENT)
        roof_u, roof_b, roof_origin = cls._recorded_element_values(config, buildingdata_ref, cls.ROOF_ELEMENT)
        window_u, _, window_origin = cls._recorded_element_values(config, buildingdata_ref, cls.WINDOW_ELEMENT)
        door_u, _, door_u_value_origin = cls._door_u_value_adjustment_factor_and_origin(config, buildingdata_ref, door_area_in_m2)
        return DerivedHeatTransfer(
            floor_u_value_in_watt_per_m2_per_kelvin=floor_u,
            floor_adjustment_factor_from_tabula=floor_b,
            facade_u_value_in_watt_per_m2_per_kelvin=facade_u,
            facade_adjustment_factor_from_tabula=facade_b,
            roof_u_value_in_watt_per_m2_per_kelvin=roof_u,
            roof_adjustment_factor_from_tabula=roof_b,
            window_u_value_in_watt_per_m2_per_kelvin=window_u,
            door_u_value_in_watt_per_m2_per_kelvin=door_u,
            door_u_value_origin=door_u_value_origin,
            element_origins=ElementOrigins(
                floor=floor_origin,
                wall=wall_origin,
                roof=roof_origin,
                window=window_origin,
                door=cls._element_origin(config, cls.DOOR_ELEMENT, door_u_value_origin),
            ),
        )

    @classmethod
    def derive_constants(cls, config: BuildingConfig, buildingdata_ref: Any, areas: DerivedAreas) -> DerivedConstants:
        """Derive the thermal-mass constants, the window optics and the apartment count of the TABULA building.

        The capacity C_m and the effective mass area A_m come from the heat capacity class's
        lookup tables, the total internal surface area A_tot from the fixed ratio to the
        floor area, all three multiplied with the scaled conditioned floor area; the four
        optical reduction factors of every window are the row's, and so is the shading factor
        of horizontal planes, which the roof's sky-facing surfaces take. ``areas`` are those of
        :py:meth:`derive_areas`.

        Raises:
            ValueError: If the configured heat capacity class is not one of :class:`HeatCapacityClass`.
        """
        building_heat_capacity_class = HeatCapacityClass(config.building_heat_capacity_class)
        floor_area = areas.scaled_conditioned_floor_area_in_m2
        # Below one average apartment the truncation gives 0, and a house has at least one
        number_of_apartments = max(
            cls.MINIMUM_NUMBER_OF_APARTMENTS,
            int(cls.get_number_of_apartments(config, floor_area, areas.scaling_factor_according_to_conditioned_living_area, buildingdata_ref)),
        )
        return DerivedConstants(
            thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=(
                cls.BUILDING_HEAT_CAPACITY_CLASS_F_C_IN_JOULE_PER_M2_PER_KELVIN[building_heat_capacity_class] * floor_area
            ),
            effective_mass_area_in_m2=floor_area * cls.BUILDING_HEAT_CAPACITY_CLASS_F_A[building_heat_capacity_class],
            total_internal_surface_area_in_m2=floor_area * cls.RATIO_BETWEEN_INTERNAL_SURFACE_AREA_AND_FLOOR_AREA,
            reduction_factor_for_non_perpedicular_radiation=float(buildingdata_ref["F_w"].values[0]),
            reduction_factor_for_frame_area_fraction_of_window=float(buildingdata_ref["F_f"].values[0]),
            reduction_factor_for_external_vertical_shading=float(buildingdata_ref["F_sh_vert"].values[0]),
            reduction_factor_for_external_horizontal_shading=float(buildingdata_ref["F_sh_hor"].values[0]),
            total_solar_energy_transmittance_for_perpedicular_radiation=float(buildingdata_ref["g_gl_n"].values[0]),
            number_of_apartments=number_of_apartments,
        )

    @classmethod
    def derive_sky_facing_surfaces(
        cls, config: BuildingConfig, buildingdata_ref: Any, areas: DerivedAreas, heat_transfer: DerivedHeatTransfer, constants: DerivedConstants
    ) -> Tuple[SkyFacingSurfaceDescription, ...]:
        """Return the wall and roof planes of the building, which absorb solar radiation and radiate heat to the sky."""
        return TabulaSkyFacingSurfaces.of(
            cls._require_tabula_code(config), buildingdata_ref, areas, heat_transfer, constants,
            wall_element=cls.WALL_ELEMENT,
            roof_element=cls.ROOF_ELEMENT,
        )

    @classmethod
    def build_description(
        cls, config: BuildingConfig, buildingdata_ref: Any, areas: DerivedAreas, heat_transfer: DerivedHeatTransfer, constants: DerivedConstants
    ) -> BuildingDescription:
        """Return the building description from the results of the derivation steps, its ranges checked.

        The five elements carry the derived areas, U-values and the floor's, wall's and roof's
        adjustment factors; one solar window per TABULA direction carries the rescaled
        per-direction area, the direction's tilt and azimuth and the row's four optics
        factors, a direction without area being a window of 0 m². The sky-facing surfaces are
        those of :py:meth:`derive_sky_facing_surfaces`. The air volume is the row's room height
        times the scaled floor area.

        Raises:
            UnclearRoofError: If the row's roof faces the sky without a known tilt.
            ValueError: If a derived value lies outside its range. Both messages name the code.
        """
        building_code = cls._require_tabula_code(config)
        try:
            sky_facing_surfaces = cls.derive_sky_facing_surfaces(config, buildingdata_ref, areas, heat_transfer, constants)
            return BuildingDescription(
                source=cls.source_of(config, building_code),
                conditioned_floor_area_in_m2=areas.scaled_conditioned_floor_area_in_m2,
                floor=OpaqueElementDescription(
                    area_in_m2=areas.floor_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=heat_transfer.floor_u_value_in_watt_per_m2_per_kelvin,
                    adjustment_factor=heat_transfer.floor_adjustment_factor_from_tabula,
                ),
                wall=OpaqueElementDescription(
                    area_in_m2=areas.facade_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=heat_transfer.facade_u_value_in_watt_per_m2_per_kelvin,
                    adjustment_factor=heat_transfer.facade_adjustment_factor_from_tabula,
                ),
                roof=OpaqueElementDescription(
                    area_in_m2=areas.roof_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=heat_transfer.roof_u_value_in_watt_per_m2_per_kelvin,
                    adjustment_factor=heat_transfer.roof_adjustment_factor_from_tabula,
                ),
                window=ElementDescription(
                    area_in_m2=areas.window_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=heat_transfer.window_u_value_in_watt_per_m2_per_kelvin,
                ),
                door=ElementDescription(
                    area_in_m2=areas.door_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=heat_transfer.door_u_value_in_watt_per_m2_per_kelvin,
                ),
                solar_windows=cls._solar_windows(areas, constants),
                sky_facing_surfaces=sky_facing_surfaces,
                use_air_change_rate_per_hour=float(buildingdata_ref["n_air_use"].values[0]),
                infiltration_air_change_rate_per_hour=float(buildingdata_ref["n_air_infiltration"].values[0]),
                conditioned_air_volume_in_m3=float(buildingdata_ref["h_room"].values[0]) * areas.scaled_conditioned_floor_area_in_m2,
                thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=constants.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin,
                effective_mass_area_in_m2=constants.effective_mass_area_in_m2,
                total_internal_surface_area_in_m2=constants.total_internal_surface_area_in_m2,
                number_of_apartments=constants.number_of_apartments,
                thermal_bridging_surcharge_in_watt_per_m2_per_kelvin=cls._thermal_bridging_surcharge_in_watt_per_m2_per_kelvin(
                    building_code, buildingdata_ref
                ),
            )
        except UnclearRoofError:
            raise  # it names the code already
        except ValueError as error:
            raise ValueError(f"TABULA building {building_code}: {error}") from error

    @classmethod
    def build_tabula_facts(
        cls, config: BuildingConfig, buildingdata_ref: Any, areas: DerivedAreas, heat_transfer: DerivedHeatTransfer, description: BuildingDescription
    ) -> TabulaBuildingFacts:
        """Assemble the typed :class:`TabulaBuildingFacts` record of a description with every TABULA-only fact and indicator."""
        building_code = cls._require_tabula_code(config)
        return TabulaBuildingFacts.from_derived(
            description=description,
            building_code=building_code,
            building_heat_capacity_class=HeatCapacityClass(config.building_heat_capacity_class).value,
            buildingdata_ref=buildingdata_ref,
            areas=areas,
            heat_transfer=heat_transfer,
            building_heat_capacity_class_f_a=tuple((c.value, f) for c, f in cls.BUILDING_HEAT_CAPACITY_CLASS_F_A.items()),
            building_heat_capacity_class_f_c_in_joule_per_m2_per_kelvin=tuple(
                (c.value, cap) for c, cap in cls.BUILDING_HEAT_CAPACITY_CLASS_F_C_IN_JOULE_PER_M2_PER_KELVIN.items()
            ),
            ratio_between_internal_surface_area_and_floor_area=cls.RATIO_BETWEEN_INTERNAL_SURFACE_AREA_AND_FLOOR_AREA,
            sky_facing_surfaces_origin=TabulaSkyFacingSurfaces.ORIGIN,
            row_notes=TabulaCorrections.shipped().notes_of(building_code),
        )

    @classmethod
    def source_of(cls, config: BuildingConfig, building_code: str) -> str:
        """Return where the numbers of the description come from: the code, the class and every override that acted.

        For example ``TABULA DE.N.SFH.05.Gen.ReEx.001.002, heat capacity class medium,
        absolute_conditioned_floor_area_in_m2 = 121.2``; an override that is unset is not named.
        """
        parts = [f"TABULA {building_code}", f"heat capacity class {HeatCapacityClass(config.building_heat_capacity_class).value}"]
        for field_name in cls.OVERRIDE_FIELDS:
            value = getattr(config, field_name)
            if value is not None:
                parts.append(f"{field_name} = {value!r}")
        return ", ".join(parts)

    @classmethod
    def _solar_windows(cls, areas: DerivedAreas, constants: DerivedConstants) -> Tuple[WindowDescription, ...]:
        """Return one solar window per TABULA direction, in the order of :attr:`WINDOWS_DIRECTIONS`.

        Each carries the direction's rescaled area, its tilt (90° for a facade, 0° for the
        horizontal direction) and azimuth (``None`` for the horizontal one) and the row's four
        optics factors.
        """
        windows = []
        for windows_direction, area_in_m2 in areas.window_areas_by_direction_in_m2:
            window_tilt_angle = (
                TabulaSkyFacingSurfaces.HORIZONTAL_TILT_IN_DEGREES
                if windows_direction == cls.HORIZONTAL_WINDOW_DIRECTION
                else TabulaSkyFacingSurfaces.FACADE_TILT_IN_DEGREES
            )
            windows.append(
                WindowDescription(
                    area_in_m2=area_in_m2,
                    tilt_angle_in_degrees=window_tilt_angle,
                    azimuth_angle_in_degrees=cls.WINDOW_DIRECTION_AZIMUTHS_IN_DEGREES[windows_direction],
                    frame_area_fraction_reduction_factor=constants.reduction_factor_for_frame_area_fraction_of_window,
                    glass_solar_transmittance=constants.total_solar_energy_transmittance_for_perpedicular_radiation,
                    nonperpendicular_reduction_factor=constants.reduction_factor_for_non_perpedicular_radiation,
                    external_shading_vertical_reduction_factor=constants.reduction_factor_for_external_vertical_shading,
                )
            )
        return tuple(windows)

    @classmethod
    def _thermal_bridging_surcharge_in_watt_per_m2_per_kelvin(cls, building_code: str, buildingdata_ref: Any) -> float:
        """Return the thermal-bridging surcharge delta_U [W/(m2 K)] of the building.

        The TABULA row's ``delta_U_ThermalBridging``, or
        :py:attr:`THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_IN_WATT_PER_M2_PER_KELVIN` for a
        row that reports 0 (findings log entry 6), unless the corrections file confirms the 0
        (:py:meth:`TabulaCorrections.states`). The row itself keeps the 0 the
        file states. Whether 0.1 W/(m2 K) is good physics is a design-review question.
        """
        column = "delta_U_ThermalBridging"
        delta_u_thermalbridging_from_tabula = buildingdata_ref[column].values[0]
        if delta_u_thermalbridging_from_tabula == 0 and not TabulaCorrections.shipped().states(building_code, column):
            return cls.THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_IN_WATT_PER_M2_PER_KELVIN
        return float(delta_u_thermalbridging_from_tabula)

    @classmethod
    def get_scaling_factor_according_to_conditioned_living_area(
        cls, config: BuildingConfig, conditioned_floor_area_in_m2_tabula_ref: float
    ) -> Tuple[float, float]:
        """Calculate scaling factors for the building.

        Either the absolute conditioned floor area or the total base area should be given.
        The conditioned floor area, the envelope surface areas or window areas are scaled with a scaling factor.
        """
        if config.absolute_conditioned_floor_area_in_m2 is not None and config.total_base_area_in_m2 is not None:
            raise ValueError("Only one variable can be used, the other one must be None.")

        target_floor_area_in_m2_from_config: Optional[float] = (
            config.absolute_conditioned_floor_area_in_m2
            if config.absolute_conditioned_floor_area_in_m2 is not None
            else config.total_base_area_in_m2
        )

        if target_floor_area_in_m2_from_config is not None:
            # some buildings in TABULA have conditioned_floor_area (A_C_Ref) = 0
            if conditioned_floor_area_in_m2_tabula_ref == 0:
                scaled_conditioned_floor_area_in_m2 = target_floor_area_in_m2_from_config
                factor_of_config_floor_area_to_tabula_floor_area = 1.0
            else:
                factor_of_config_floor_area_to_tabula_floor_area = (
                    target_floor_area_in_m2_from_config / conditioned_floor_area_in_m2_tabula_ref
                )
                # Deliberately ref * (target / ref) instead of plain target: the round
                # trip through the ratio produces e.g. 249.99999999999997 from a
                # configured 250.0, and that float artifact is pinned behavior
                # (findings log entry 4) - do not simplify algebraically.
                scaled_conditioned_floor_area_in_m2 = (
                    conditioned_floor_area_in_m2_tabula_ref * factor_of_config_floor_area_to_tabula_floor_area
                )
            scaling_factor_according_to_conditioned_living_area = factor_of_config_floor_area_to_tabula_floor_area
        else:
            # if no value for building size is provided in config, use reference value from Tabula or 500 m^2.
            if conditioned_floor_area_in_m2_tabula_ref == 0:
                scaled_conditioned_floor_area_in_m2 = cls.FALLBACK_CONDITIONED_FLOOR_AREA_IN_M2
                log.warning(
                    "There is no reference given for absolute conditioned floor area in m^2, so a default of 500 m^2 is used."
                )
            else:
                scaled_conditioned_floor_area_in_m2 = conditioned_floor_area_in_m2_tabula_ref
            scaling_factor_according_to_conditioned_living_area = 1.0

        return scaling_factor_according_to_conditioned_living_area, scaled_conditioned_floor_area_in_m2

    @classmethod
    def _scaled_element_area_in_m2(
        cls, config: BuildingConfig, buildingdata_ref: Any, element: EnvelopeElement, scaling_factor: float
    ) -> float:
        """Return the area [m2] of one envelope element, from the config or from TABULA.

        A non-``None`` value in the element's configured-area field of the building config
        wins unchanged; otherwise the element's TABULA reference sub-areas (the descriptor's
        ``area_columns``) are summed and scaled with the conditioned-living-area scaling
        factor.
        """
        configured_area_in_m2: Optional[float] = getattr(config, element.configured_area_field)
        if configured_area_in_m2 is not None:
            return configured_area_in_m2
        return element.reference_area_in_m2(buildingdata_ref) * scaling_factor

    @staticmethod
    def _sub_area_scaling_factor(
        config: BuildingConfig, buildingdata_ref: Any, element: EnvelopeElement, scaling_factor: float, area_in_m2: float
    ) -> float:
        """Return what the row's sub-areas of an element are multiplied with, so that they add up to its area.

        It is the scaling factor of the floor area, or for a configured area its ratio to the row's reference area. For
        example, 200 m² of wall configured for a row with 149.9 m² give 1.334. A row without any reference area has no
        sub-areas to scale, so its factor is 0.

        Args:
            config: The configuration of the TABULA building.
            buildingdata_ref: The one-row table of its code.
            element: The descriptor of the element.
            scaling_factor: The ratio of the building's floor area to the row's.
            area_in_m2: The element's area as the transmission uses it.
        """
        if getattr(config, element.configured_area_field) is None:
            return scaling_factor
        reference_area_in_m2 = element.reference_area_in_m2(buildingdata_ref)
        return 0.0 if reference_area_in_m2 == 0 else area_in_m2 / reference_area_in_m2

    @classmethod
    def _refuse_windows_without_a_reference_window_area(
        cls, config: BuildingConfig, buildingdata_ref: Any, window_area_in_m2: float
    ) -> None:
        """Refuse a zero-reference-window row that states windows per direction or is given a window area.

        Called only for a row whose reference window areas are both zero, where the
        per-direction window scaling has no distribution to rescale (hisim-component-physics-4g9.1). A row
        that lists windows per direction all the same would lose every one of them, and a
        configured window area would count in the transmission losses while it vanished
        from every orientation; either way the building would be inconsistent, so it raises
        ``ZeroReferenceWindowAreaError``. A row with no window data anywhere passes.

        Raises:
            ZeroReferenceWindowAreaError: For a positive per-direction window total, or a
                non-zero configured window area.
        """
        building_code = config.building_code
        per_direction_window_area_in_m2 = left_associated_float_sum(
            float(buildingdata_ref["A_Window_" + windows_direction].iloc[0])
            for windows_direction in cls.WINDOWS_DIRECTIONS
        )
        reference_columns = " and ".join(cls.WINDOW_ELEMENT.area_columns)
        if per_direction_window_area_in_m2 > 0:
            raise ZeroReferenceWindowAreaError(
                f"building code {building_code}: the TABULA row's reference window areas "
                f"{reference_columns} are both zero, but its per-direction window areas add up to "
                f"{per_direction_window_area_in_m2} m2. TABULA states this row's windows only per "
                "direction, so the row cannot be simulated consistently: the window area, U-value and "
                "transmission losses come from the reference areas, which have no windows to give"
            )
        if window_area_in_m2 != 0:
            raise ZeroReferenceWindowAreaError(
                f"building code {building_code}: a window area of {window_area_in_m2} m2 is "
                f"configured, but the TABULA row's reference window areas {reference_columns} are both "
                "zero, so there is no orientation to distribute it over; name a row with window areas "
                "or leave the window area unset"
            )

    @classmethod
    def _door_area_in_m2_and_origin(
        cls, config: BuildingConfig, buildingdata_ref: Any, scaling_factor: float
    ) -> Tuple[float, str]:
        """Return the door area [m2] and, for the report, where it came from.

        A configured door area and a row's own reference door area (``A_Door_1``) are used
        as for every other element. A row whose reference door area is 0 does not make the
        building doorless when TABULA estimates a door for it: its ``A_Estim_Door`` stands
        in for the reference door area, scaled with the conditioned-living-area scaling
        factor exactly like every other element area. Only a row without an estimate either
        keeps the door area of 0.
        """
        if config.door_area_in_m2 is not None:
            return cls._scaled_element_area_in_m2(config, buildingdata_ref, cls.DOOR_ELEMENT, scaling_factor), "configured"
        reference_door_columns = " + ".join(cls.DOOR_ELEMENT.area_columns)
        if cls.DOOR_ELEMENT.reference_area_in_m2(buildingdata_ref) == 0:
            estimated_door_area_in_m2 = float(buildingdata_ref[cls.ESTIMATED_DOOR_AREA_COLUMN].values[0])
            if estimated_door_area_in_m2 > 0:
                return estimated_door_area_in_m2 * scaling_factor, (
                    f"TABULA's estimated door area {cls.ESTIMATED_DOOR_AREA_COLUMN}, because the row's "
                    f"reference door area {reference_door_columns} is zero"
                )
            return cls._scaled_element_area_in_m2(config, buildingdata_ref, cls.DOOR_ELEMENT, scaling_factor), (
                f"the TABULA row states neither a door area {reference_door_columns} nor an estimated one "
                f"{cls.ESTIMATED_DOOR_AREA_COLUMN}"
            )
        return (
            cls._scaled_element_area_in_m2(config, buildingdata_ref, cls.DOOR_ELEMENT, scaling_factor),
            f"TABULA reference door area {reference_door_columns}",
        )

    @classmethod
    def _door_u_value_adjustment_factor_and_origin(
        cls, config: BuildingConfig, buildingdata_ref: Any, door_area_in_m2: float
    ) -> Tuple[float, float, str]:
        """Return the door's U-value [W/(m2 K)], its adjustment factor and, for the report, the U-value's origin.

        A configured door U-value, including a configured 0, is returned unchanged. A row with
        a positive reference door area and a positive ``U_Actual_Door_1`` keeps the
        :py:meth:`_element_u_value_and_adjustment_factor` round trip ``(u * area) / area``
        bit for bit. A row that states a door area but leaves ``U_Actual_Door_1`` at 0 has no
        door measure in TABULA: its own ``U_Door_1`` is used when that is positive. A row
        whose reference door area is 0 but whose door has an area -- TABULA's estimated door,
        or a configured area -- uses its own ``U_Actual_Door_1`` when positive. Every remaining
        door takes the mean door U-value of its country's national rows of the same
        refurbishment variant, else that of all their variants
        (:py:meth:`national_mean_door_u_values`), else the reviewed-later default
        :py:attr:`DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN`. A door without
        an area keeps the zero-area guard's raw value, which carries no heat loss.
        """
        u_value, adjustment_factor = cls._element_u_value_and_adjustment_factor(config, buildingdata_ref, cls.DOOR_ELEMENT)
        u_value_column = " / ".join(cls.DOOR_ELEMENT.u_value_columns)
        if config.door_u_value_in_watt_per_m2_per_kelvin is not None:
            return u_value, adjustment_factor, "configured"
        if cls.DOOR_ELEMENT.reference_area_in_m2(buildingdata_ref) != 0:
            if u_value != 0:
                return u_value, adjustment_factor, f"TABULA row, {u_value_column}"
            unrefurbished_door_u_value_in_watt_per_m2_per_kelvin = float(
                buildingdata_ref[cls.UNREFURBISHED_DOOR_U_VALUE_COLUMN].values[0]
            )
            if unrefurbished_door_u_value_in_watt_per_m2_per_kelvin > 0:
                return unrefurbished_door_u_value_in_watt_per_m2_per_kelvin, adjustment_factor, (
                    f"TABULA row, {cls.UNREFURBISHED_DOOR_U_VALUE_COLUMN}, because {u_value_column} is 0 "
                    "and the row states no door measure"
                )
        elif door_area_in_m2 == 0:
            return u_value, adjustment_factor, f"TABULA row, {u_value_column}; unused, the door has no area"
        elif u_value > 0:
            return u_value, adjustment_factor, f"TABULA row, {u_value_column}, although the row states no door area"
        building_code = cls._require_tabula_code(config)
        fallback_u_value, fallback_origin = cls._door_u_value_and_origin_the_row_does_not_state(building_code, u_value_column)
        return fallback_u_value, adjustment_factor, fallback_origin

    @classmethod
    def _door_u_value_and_origin_the_row_does_not_state(cls, building_code: str, u_value_column: str) -> Tuple[float, str]:
        """Return a door U-value [W/(m2 K)] for a row that states no positive U_Actual_Door_1, and its origin.

        The mean of the country's national rows of the row's own refurbishment variant comes
        first, then the mean of all their variants, then
        :py:attr:`DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN`.
        """
        country_match = cls.COUNTRY_CODE_PATTERN.match(building_code)
        country = country_match.group("country") if country_match is not None else None
        variant_match = cls.VARIANT_CODE_PATTERN.search(building_code)
        variant = variant_match.group("variant") if variant_match is not None else None
        national_means = cls.national_mean_door_u_values()
        if country is not None and variant is not None and (country, variant) in national_means:
            return national_means[(country, variant)], (
                f"mean {u_value_column} of the {country} national TABULA rows of variant {variant} that "
                "state a door, because the row states no door U-value"
            )
        if country is not None and (country, None) in national_means:
            return national_means[(country, None)], (
                f"mean {u_value_column} of the {country} national TABULA rows of all variants that state a "
                f"door, because the row states no door U-value and none of variant {variant} states one"
            )
        return cls.DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN, (
            f"default, to be reviewed: neither the row nor any {country} national TABULA row states a door "
            "U-value, so the U-value of TABULA's Irish door construction IE.Door.ReEx.01.01 is used"
        )

    @classmethod
    def _recorded_element_values(
        cls, config: BuildingConfig, buildingdata_ref: Any, element: EnvelopeElement
    ) -> Tuple[float, float, ElementOrigin]:
        """Return one element's U-value, its adjustment factor and the record of where they came from.

        The door has its own origin rules and takes its record from :py:meth:`_element_origin`.
        """
        u_value, adjustment_factor = cls._element_u_value_and_adjustment_factor(config, buildingdata_ref, element)
        if getattr(config, element.configured_u_value_field) is not None:
            origin = "configured"
        else:
            origin = f"TABULA row, area-weighted {' / '.join(element.u_value_columns)}"
        return u_value, adjustment_factor, cls._element_origin(config, element, origin)

    @staticmethod
    def _element_origin(config: BuildingConfig, element: EnvelopeElement, origin: str) -> ElementOrigin:
        """Return the record of where one element's U-value and adjustment factor came from."""
        configured = getattr(config, element.configured_u_value_field) is not None
        return ElementOrigin(
            u_value_origin=origin,
            fixed_adjustment_factor=element.fixed_adjustment_factor,
            adjustment_factor_from_tabula_row=bool(element.transmission_adjustment_columns) and not configured,
        )

    @classmethod
    def _element_u_value_and_adjustment_factor(
        cls, config: BuildingConfig, buildingdata_ref: Any, element: EnvelopeElement
    ) -> Tuple[float, float]:
        """Return the U-value [W/(m2 K)] and transmission adjustment factor of one element.

        A non-``None`` value in the element's configured-U-value field of the building
        config is returned unchanged, paired with the descriptor's fixed adjustment
        factor. Otherwise the U-value is the TABULA sub-areas' area-weighted average of
        the ``u_value_columns`` — with the summands in column order and the reference
        areas as weights and divisor. For the door (one column, zero-area guard
        set) that average IS the pinned ``(u * area) / area`` round trip, which is NOT a
        float no-op — it shifts the last mantissa bit for 164 TABULA codes (findings log
        entries 7 and 17) — so it must not be simplified algebraically. The guard skips
        the division only when the reference area is zero (door and window, hisim-component-physics-4g9.1
        for the window's two columns) and keeps the raw first U-value.

        The adjustment factor of an element whose descriptor names ``b_Transmission``
        columns is ``sum_i(U_i * A_i * b_i) / sum_i(U_i * A_i)`` over its sub-elements
        with ``A_i > 0``, summed left to right in column order. When all those sub-elements
        share one factor it is returned directly without dividing, so single-factor rows
        stay bit-identical; a row without any positive-area sub-element keeps today's largest
        column factor. When positive-area sub-elements have differing factors and their total
        ``U_i * A_i`` is zero, the method raises ``ValueError`` naming the building code,
        element, columns and values instead of dividing by zero. Descriptors without such
        columns (window and door) use the fixed factor.
        """
        configured_u_value: Optional[float] = getattr(config, element.configured_u_value_field)
        if configured_u_value is not None:
            return configured_u_value, element.fixed_adjustment_factor

        u_values = [float(buildingdata_ref[u_value_column].values[0]) for u_value_column in element.u_value_columns]
        reference_areas_in_m2 = [
            float(buildingdata_ref[area_column].values[0]) for area_column in element.area_columns
        ]
        total_reference_area_in_m2 = left_associated_float_sum(reference_areas_in_m2)

        if element.keep_u_value_when_reference_area_is_zero and total_reference_area_in_m2 == 0:
            u_value = u_values[0]
        else:
            u_value = (
                left_associated_float_sum(
                    sub_u_value * sub_area_in_m2
                    for sub_u_value, sub_area_in_m2 in zip(u_values, reference_areas_in_m2, strict=True)
                )
                / total_reference_area_in_m2
            )

        if not element.transmission_adjustment_columns:
            return u_value, element.fixed_adjustment_factor

        adjustment_factors = [
            float(buildingdata_ref[adjustment_column].values[0])
            for adjustment_column in element.transmission_adjustment_columns
        ]
        positive_area_sub_elements = [
            (sub_u_value, sub_area_in_m2, sub_adjustment_factor)
            for sub_u_value, sub_area_in_m2, sub_adjustment_factor in zip(u_values, reference_areas_in_m2, adjustment_factors, strict=True)
            if sub_area_in_m2 > 0
        ]
        if not positive_area_sub_elements:
            return u_value, max(adjustment_factors)
        if all(
            sub_adjustment_factor == positive_area_sub_elements[0][2]
            for _, _, sub_adjustment_factor in positive_area_sub_elements
        ):
            return u_value, positive_area_sub_elements[0][2]

        total_weight_in_watt_per_kelvin = left_associated_float_sum(
            sub_u_value * sub_area_in_m2
            for sub_u_value, sub_area_in_m2, _ in positive_area_sub_elements
        )
        if total_weight_in_watt_per_kelvin == 0.0:
            raise ValueError(
                f"building code {config.building_code}: element {element.element_name} has "
                f"zero total U-value-times-area over its positive-area sub-elements; "
                f"columns {element.u_value_columns + element.area_columns + element.transmission_adjustment_columns} "
                f"have U-values {u_values}, areas {reference_areas_in_m2} and adjustment factors {adjustment_factors}"
            )
        weighted_adjustment_sum = left_associated_float_sum(
            sub_u_value * sub_area_in_m2 * sub_adjustment_factor
            for sub_u_value, sub_area_in_m2, sub_adjustment_factor in positive_area_sub_elements
        )
        return u_value, weighted_adjustment_sum / total_weight_in_watt_per_kelvin

    @classmethod
    def get_number_of_apartments(
        cls,
        config: BuildingConfig,
        conditioned_floor_area_in_m2: float,
        scaling_factor: float,
        buildingdata: Any,
    ) -> float:
        """Get number of apartments.

        Either from config or from tabula or through approximation with data from
        https://www.umweltbundesamt.de/daten/private-haushalte-konsum/wohnen/wohnflaeche#zahl-der-wohnungen-gestiegen.
        Only the TABULA source falls back on a rescaled building
        (``scaling_factor != 1``), because a rescaled reference apartment count no longer
        matches the scaled floor area - a configured count is trusted as given.
        """
        if config.number_of_apartments is not None:
            number_of_apartments_origin = config.number_of_apartments
            use_average_apartment_size_fallback = number_of_apartments_origin == 0
        else:
            number_of_apartments_origin = float(buildingdata["n_Apartment"].values[0])
            # if no value given or if the area given in the config is bigger than the tabula ref area
            use_average_apartment_size_fallback = number_of_apartments_origin == 0 or scaling_factor != 1

        if use_average_apartment_size_fallback:
            # check table from the link for the year 2021
            number_of_apartments = conditioned_floor_area_in_m2 / cls.AVERAGE_LIVING_AREA_PER_APARTMENT_IN_2021_IN_M2
        elif number_of_apartments_origin > 0:
            number_of_apartments = number_of_apartments_origin
        else:
            raise ValueError("Number of apartments can not be negative.")

        return number_of_apartments
