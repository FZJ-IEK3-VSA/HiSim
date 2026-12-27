"""The TABULA building derivation: a TABULA building specification turned into a building description.

A TABULA building is specified by a TABULA/EPISCOPE code and a few adjustments of the configuration: the heat
capacity class, the floor area or the base area, the apartment count and the area and U-value overrides of the five
envelope elements. :class:`TabulaBuildingDerivation` reads the row the code names, in which the corrections of the
published table (:class:`~hisim.components.building.tabula_corrections.TabulaCorrections`) are in place, scales it to the floor area,
weights the U-values of the element's sub-areas, takes the transmission adjustment factors from the row, estimates a
missing door, rescales the per-direction windows, takes C_m and A_m from the heat capacity class and derives the
apartment count. Its result is a :class:`hisim.components.building.description.BuildingDescription`, the same object an
explicitly described building states by hand, plus the facts only a TABULA building has: the row itself, the scaling
factors, the per-direction window areas and where each element's values came from.

The order of every arithmetic operation is pinned: the characterization golden
(``tests/goldens/building_model_parameters.json``) holds the result of this derivation bit for bit for every code of the
catalogue.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, Dict, List, Mapping, Optional, Tuple

import pandas as pd

from hisim import log, utils
from hisim.components.building.description import (
    BuildingDescription,
    ElementDescription,
    ElementOrigin,
    OpaqueElementDescription,
    SkyFacingSurfaceDescription,
    WindowDescription,
)
from hisim.components.building.summation import left_associated_float_sum
from hisim.components.building.tabula_corrections import TabulaCorrections

if TYPE_CHECKING:
    # config.py imports this module through model_parameters.py; only the type annotations here name the configuration.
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


class UnclearRoofError(ValueError):

    """Raised for a TABULA row whose roof faces the sky but which does not say how the roof lies.

    A row says so in two places: ``Code_RoofType`` names a pitched or a flat roof, and the two estimates of its roof and
    its upper-ceiling area give the share of the element that is a roof. Without them the sun on the roof and its heat
    loss to the sky cannot be computed, and a guess would look like data. The published table has 21 such rows, all with the
    roof type of an upper ceiling beside an estimated roof area: ``FR.N.SFH.10``, ``FR.N.TH.06`` to ``.08``,
    ``HU.N.SFH.03`` and ``.04`` and ``RS.N.AB.07``, each in its three variants.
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


class TabulaBuildingDerivation:
    """The TABULA building derivation: the building description of one TABULA building specification.

    Built from a ``BuildingConfig`` that names a TABULA code, it runs one explicit ordered pipeline: the row lookup,
    the envelope areas (which produce the scaling factor), the U-values and adjustment factors (which need the areas),
    the constants of the heat capacity class, the optics and the apartment count, and last the description, which
    checks its own ranges. The flat overrides of the configuration act here and nowhere else.

    The result is :attr:`description`; the attributes beside it are the facts only a TABULA building has, which
    ``BuildingModelParameters`` hands on: the row (:attr:`buildingdata_ref`), the scaling factors, the per-direction window
    areas, the door's origins and :attr:`element_origins`.
    """

    #: Process-wide cache of the TABULA housing CSV (class-scoped per repo convention).
    #: The file is static for the lifetime of a process, so it is read at most once and
    #: shared by every instantiation instead of being re-parsed per instance.
    _housing_reference_dataframe: ClassVar[Optional[pd.DataFrame]] = None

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

    @dataclass(frozen=True)
    class EnvelopeElement:
        """One row of the class-scoped envelope-element table.

        The five envelope elements (floor, wall, roof, window, door) used to be handled by
        ten near-identical ``set_*`` methods; the per-element knowledge those methods
        duplicated lives in one frozen descriptor per element instead (cleanup phase 4).
        A descriptor names the TABULA columns of the element's reference sub-areas, actual
        U-values and transmission adjustment factors, the two ``BuildingConfig`` fields
        that override area and U-value, and the two rules that vary between elements: the
        adjustment factor used when TABULA's b_Transmission columns are not consulted, and
        the zero-reference-area guard against dividing the U-value average by zero. The
        descriptors are consumed by
        :py:meth:`TabulaBuildingDerivation._scaled_element_area_in_m2` and
        :py:meth:`TabulaBuildingDerivation._element_u_value_and_adjustment_factor`.
        """

        #: Human-readable element name; it is the key of :attr:`TabulaBuildingDerivation.element_origins`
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
        #: Name of the ``BuildingConfig`` field whose non-``None`` value replaces the
        #: scaled TABULA area for this element (the ``*_area_in_m2`` fields).
        configured_area_field: str
        #: Name of the ``BuildingConfig`` field whose non-``None`` value replaces the
        #: TABULA U-value average (the ``*_u_value_in_watt_per_m2_per_kelvin`` fields).
        configured_u_value_field: str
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

    # The envelope-element table: one descriptor per element, consumed by the explicit
    # area and heat-transfer pipelines in get_building_area_parameters and
    # get_building_heat_transfer_parameters. Adding an element means adding a descriptor
    # here plus its named attribute assignments in those two pipelines.

    #: Floor: two TABULA sub-areas, and the only element whose configured-U-value branch
    #: uses an adjustment factor other than 1 (the undocumented 0.5).
    FLOOR_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="floor",
        area_columns=("A_Floor_1", "A_Floor_2"),
        u_value_columns=("U_Actual_Floor_1", "U_Actual_Floor_2"),
        transmission_adjustment_columns=("b_Transmission_Floor_1", "b_Transmission_Floor_2"),
        configured_area_field="floor_area_in_m2",
        configured_u_value_field="floor_u_value_in_watt_per_m2_per_kelvin",
        fixed_adjustment_factor=FLOOR_ADJUSTMENT_FACTOR_FOR_CONFIGURED_U_VALUE,
    )
    #: Wall: the only element with three TABULA sub-areas. Its derived attributes and
    #: config fields are named "facade" while the TABULA columns say "Wall".
    WALL_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="wall",
        area_columns=("A_Wall_1", "A_Wall_2", "A_Wall_3"),
        u_value_columns=("U_Actual_Wall_1", "U_Actual_Wall_2", "U_Actual_Wall_3"),
        transmission_adjustment_columns=("b_Transmission_Wall_1", "b_Transmission_Wall_2", "b_Transmission_Wall_3"),
        configured_area_field="facade_area_in_m2",
        configured_u_value_field="facade_u_value_in_watt_per_m2_per_kelvin",
        fixed_adjustment_factor=1,
    )
    #: Roof: two TABULA sub-areas, adjustment factor 1 when the U-value is configured.
    ROOF_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="roof",
        area_columns=("A_Roof_1", "A_Roof_2"),
        u_value_columns=("U_Actual_Roof_1", "U_Actual_Roof_2"),
        transmission_adjustment_columns=("b_Transmission_Roof_1", "b_Transmission_Roof_2"),
        configured_area_field="roof_area_in_m2",
        configured_u_value_field="roof_u_value_in_watt_per_m2_per_kelvin",
        fixed_adjustment_factor=1,
    )
    #: Window: no b_Transmission columns (factor is always 1), and its own zero-area guard,
    #: the same rule the door's descriptor declares: a row whose reference window areas
    #: are both zero keeps the raw U_Actual_Window_1 instead of dividing the weighted
    #: average by zero (hisim-component-physics-4g9.1). The per-direction area scaling remains the one
    #: legitimate special case the table does not cover; it lives as an explicit
    #: window-specific step in get_building_area_parameters, which scales by 0 for a row
    #: with no window data anywhere and refuses a zero-reference row that states its windows
    #: per direction only, or that is given a configured window area
    #: (``ZeroReferenceWindowAreaError``). A row that reaches the U-value guard therefore
    #: has a window area of 0.
    WINDOW_ELEMENT: ClassVar[EnvelopeElement] = EnvelopeElement(
        element_name="window",
        area_columns=("A_Window_1", "A_Window_2"),
        u_value_columns=("U_Actual_Window_1", "U_Actual_Window_2"),
        transmission_adjustment_columns=(),
        configured_area_field="window_area_in_m2",
        configured_u_value_field="window_u_value_in_watt_per_m2_per_kelvin",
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
        configured_area_field="door_area_in_m2",
        configured_u_value_field="door_u_value_in_watt_per_m2_per_kelvin",
        fixed_adjustment_factor=1,
        keep_u_value_when_reference_area_is_zero=True,
    )

    #: Directions for which TABULA lists per-direction window areas (the
    #: ``A_Window_<direction>`` columns), in the order the per-direction scaling reads
    #: them and in which ``scaled_window_areas_in_m2`` is laid out.
    WINDOWS_DIRECTIONS: ClassVar[Tuple[str, ...]] = ("South", "East", "North", "West", "Horizontal")
    #: The azimuth in degrees of each TABULA window direction, 180 being south; ``None`` for the
    #: horizontal direction, which has no azimuth.
    WINDOW_DIRECTION_AZIMUTHS_IN_DEGREES: ClassVar[Mapping[str, Optional[float]]] = MappingProxyType(
        {
            "South": 180.0,
            "East": 90.0,
            "North": 0.0,
            "West": 270.0,
            "Horizontal": None,
        }
    )
    #: The name of the horizontal direction in :attr:`WINDOWS_DIRECTIONS`.
    HORIZONTAL_WINDOW_DIRECTION: ClassVar[str] = "Horizontal"
    #: The tilt against the horizontal, in degrees, of a facade with its windows and walls, and of a roof light and a
    #: flat roof.
    FACADE_TILT_IN_DEGREES: ClassVar[float] = 90.0
    HORIZONTAL_TILT_IN_DEGREES: ClassVar[float] = 0.0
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
    SKY_FACING_SURFACES_ORIGIN: ClassVar[str] = "TABULA, walls in four equal quarters south, east, north and west, also for a terraced house"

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
        """Derive the building description of a TABULA building as one explicit ordered pipeline.

        Each step below is a method called directly from here that assigns its results to
        named attributes, and the order is the data-flow order: the TABULA row lookup
        first, then the envelope areas (which need the row and produce the scaling
        factor), then the U-values and adjustment factors (which need the areas), then the
        constants of the heat capacity class, the optics and the apartment count, and the
        description last.

        Args:
            config: A building configuration that names a TABULA code.

        Raises:
            ZeroReferenceWindowAreaError: If the row's windows cannot be distributed over the directions.
            UnclearRoofError: If the row's roof faces the sky and the row does not say how it lies.
            ValueError: If the configuration names no TABULA code or one the table does not have, or the derived
                description is refused by its ranges; the message names the code.
        """
        if config.building_code is None or config.building_heat_capacity_class is None:
            raise ValueError(
                f"The building {config.component_id.name!r} names no TABULA code: an explicit building states its "
                "description itself, and no TABULA building derivation replaces it."
            )
        self.buildingconfig = config
        self.buildingcode: str = config.building_code
        self.get_building_from_tabula()
        self.get_building_area_parameters()
        self.get_building_heat_transfer_parameters()
        self.get_constants()
        self.description: BuildingDescription = self.building_description()

    @classmethod
    def read_housing_reference_dataframe(cls) -> pd.DataFrame:
        """Return the TABULA housing CSV, corrected, as a DataFrame, reading the file at most once per process.

        The corrections of ``inputs/housing/tabula_corrections.yaml`` are in place (:class:`TabulaCorrections`);
        the file itself is as published.

        ``BuildingModelParameters`` used to re-parse the 3281-row CSV on every instantiation,
        which dominated the construction cost of the class (cleanup phase 3, hazard 5).
        The parsed frame is cached in a class attribute because the file is static for the
        lifetime of a process. The cached frame is shared, so callers must never mutate
        it; :py:meth:`get_building_from_tabula` copies the selected row before exposing it.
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

    def get_building_from_tabula(
        self,
    ):
        """Take the row the building code names from the TABULA table.

        Raises:
            ValueError: If no row has that code; the message names the building and the code.
        """
        d_f = self.read_housing_reference_dataframe()

        # Gets parameters from chosen building (copied, so the shared cached frame stays untouched)
        self.buildingdata_ref = d_f.loc[d_f["Code_BuildingVariant"] == self.buildingcode].copy()
        if self.buildingdata_ref.empty:
            raise ValueError(
                f"The building {self.buildingconfig.component_id.name!r} names the TABULA code {self.buildingcode!r}, which no row of the TABULA table has."
            )

    def get_constants(
        self,
    ):
        """Derive the thermal-mass constants, the window optics and the apartment count of the TABULA building.

        The capacity C_m and the effective mass area A_m come from the heat capacity class's
        lookup tables, the total internal surface area A_tot from the fixed ratio to the
        floor area, all three multiplied with the scaled conditioned floor area; the four
        optical reduction factors of every window are the row's, and so is the shading factor
        of horizontal planes, which the roof's sky-facing surfaces take. Requires
        :py:meth:`get_building_area_parameters` to have run.

        Raises:
            ValueError: If the configured heat capacity class is not one of :class:`HeatCapacityClass`.
        """
        building_heat_capacity_class = HeatCapacityClass(self.buildingconfig.building_heat_capacity_class)
        # Room Capacitance [J/K] (TABULA: Internal heat capacity) Ref: ISO standard 12.3.1.2
        # labeled as C_m in the paper [1] (** Check header), before c_m
        self.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin = (
            self.BUILDING_HEAT_CAPACITY_CLASS_F_C_IN_JOULE_PER_M2_PER_KELVIN[building_heat_capacity_class]
            * self.scaled_conditioned_floor_area_in_m2
        )
        # before labeled as a_m
        self.effective_mass_area_in_m2 = (
            self.scaled_conditioned_floor_area_in_m2 * self.BUILDING_HEAT_CAPACITY_CLASS_F_A[building_heat_capacity_class]
        )
        # before labeled as a_t
        self.total_internal_surface_area_in_m2 = (
            self.scaled_conditioned_floor_area_in_m2 * self.RATIO_BETWEEN_INTERNAL_SURFACE_AREA_AND_FLOOR_AREA
        )

        self.reduction_factor_for_non_perpedicular_radiation = float(self.buildingdata_ref["F_w"].values[0])
        self.reduction_factor_for_frame_area_fraction_of_window = float(self.buildingdata_ref["F_f"].values[0])
        self.reduction_factor_for_external_vertical_shading = float(self.buildingdata_ref["F_sh_vert"].values[0])
        self.reduction_factor_for_external_horizontal_shading = float(self.buildingdata_ref["F_sh_hor"].values[0])
        self.total_solar_energy_transmittance_for_perpedicular_radiation = float(self.buildingdata_ref["g_gl_n"].values[0])

        # Get number of apartments; below one average apartment the truncation gives 0, and a house has at least one
        self.number_of_apartments = max(
            self.MINIMUM_NUMBER_OF_APARTMENTS,
            int(
                self.get_number_of_apartments(
                    conditioned_floor_area_in_m2=self.scaled_conditioned_floor_area_in_m2,
                    scaling_factor=self.scaling_factor_according_to_conditioned_living_area,
                    buildingdata=self.buildingdata_ref,
                )
            ),
        )

    def get_building_area_parameters(self):
        """Derive every envelope area of the building as an explicit ordered pipeline.

        The conditioned floor area and its scaling factor come first because every
        TABULA-sourced area is scaled with that factor; then each envelope element's area
        is assigned by name from the shared :py:meth:`_scaled_element_area_in_m2` helper
        and the element's table descriptor, in the order the former per-element methods
        ran. The window's per-direction scaling follows its area as the one element
        special case the table does not cover: the per-direction TABULA window areas are
        rescaled so their total matches the resulting window area, which divides by the
        TABULA reference window area — zero for some codes, for which the scaling factor
        is 0 instead of a division by zero when the row has no window data anywhere, and a
        ``ZeroReferenceWindowAreaError`` when the row states its windows per direction only
        or a window area is configured for it (findings log entries 1 and 2, hisim-component-physics-4g9.1).
        The door follows as the second special case: a row without a reference door area
        gets TABULA's estimated door area.
        """
        # Reference area [m^2] (TABULA: Reference floor area A_C_Ref )Ref: ISO standard 7.2.2.2
        self.conditioned_floor_area_in_m2_tabula_ref = float(self.buildingdata_ref["A_C_Ref"].values[0])

        (self.scaling_factor_according_to_conditioned_living_area, self.scaled_conditioned_floor_area_in_m2) = (
            self.get_scaling_factor_according_to_conditioned_living_area(
                conditioned_floor_area_in_m2_tabula_ref=self.conditioned_floor_area_in_m2_tabula_ref
            )
        )

        self.floor_area_in_m2 = self._scaled_element_area_in_m2(self.FLOOR_ELEMENT)
        self.facade_area_in_m2 = self._scaled_element_area_in_m2(self.WALL_ELEMENT)
        self.roof_area_in_m2 = self._scaled_element_area_in_m2(self.ROOF_ELEMENT)
        self.window_area_in_m2 = self._scaled_element_area_in_m2(self.WINDOW_ELEMENT)

        # Window special case: rescale the per-direction TABULA window areas so their
        # total matches the window area derived above. The divisor is the *reference*
        # window area (findings log entries 1 and 2, hisim-component-physics-4g9.1). A code whose reference
        # areas are both zero has no distribution to rescale. When the row has no window
        # data anywhere the factor is 0, consistent with the window area of 0 derived from
        # the same reference. When it states its windows per direction only, those windows
        # would vanish silently, and a configured window area would count in the
        # transmission losses but vanish from every orientation: both are refused by name.
        tabula_reference_window_area_in_m2 = self._tabula_reference_area_in_m2(self.WINDOW_ELEMENT)
        if tabula_reference_window_area_in_m2 == 0:
            self._refuse_windows_without_a_reference_window_area()
            self.window_scaling_factor = 0.0
        else:
            self.window_scaling_factor = self.window_area_in_m2 / tabula_reference_window_area_in_m2
        self.windows_directions: List[str] = list(self.WINDOWS_DIRECTIONS)
        self.scaled_window_areas_in_m2: List[float] = [
            float(self.buildingdata_ref["A_Window_" + windows_direction].iloc[0]) * self.window_scaling_factor
            for windows_direction in self.windows_directions
        ]

        # Door special case: a row without a reference door area gets TABULA's estimated
        # door instead of none (see _door_area_in_m2_and_origin).
        self.door_area_in_m2, self.door_area_origin = self._door_area_in_m2_and_origin()

    def get_building_heat_transfer_parameters(self):
        """Derive the U-value and the transmission adjustment factor of every envelope element.

        For each envelope element the U-value and transmission adjustment factor come by
        name from the shared :py:meth:`_element_u_value_and_adjustment_factor` helper and
        the element's table descriptor; the door has its own origin rules. Where each
        U-value came from is recorded in :attr:`element_origins`.
        """
        self.element_origins: Dict[str, ElementOrigin] = {}

        u_value, b_factor = self._recorded_element_values(self.FLOOR_ELEMENT)
        self.floor_u_value_in_watt_per_m2_per_kelvin = u_value
        self.floor_adjustment_factor_from_tabula = b_factor

        u_value, b_factor = self._recorded_element_values(self.WALL_ELEMENT)
        self.facade_u_value_in_watt_per_m2_per_kelvin = u_value
        self.facade_adjustment_factor_from_tabula = b_factor

        u_value, b_factor = self._recorded_element_values(self.ROOF_ELEMENT)
        self.roof_u_value_in_watt_per_m2_per_kelvin = u_value
        self.roof_adjustment_factor_from_tabula = b_factor

        u_value, _ = self._recorded_element_values(self.WINDOW_ELEMENT)
        self.window_u_value_in_watt_per_m2_per_kelvin = u_value

        u_value, b_factor, self.door_u_value_origin = self._door_u_value_adjustment_factor_and_origin()
        self._record_element_origin(self.DOOR_ELEMENT, self.door_u_value_origin)
        self.door_u_value_in_watt_per_m2_per_kelvin = u_value

    def get_sky_facing_surfaces(self) -> Tuple[SkyFacingSurfaceDescription, ...]:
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

        Raises:
            UnclearRoofError: If the roof faces the sky but the row states neither area estimate, or a ``Code_RoofType`` other
                than TR and FR; the message names the code.
        """
        vertical_azimuths = tuple(
            self.WINDOW_DIRECTION_AZIMUTHS_IN_DEGREES[direction]
            for direction in self.WINDOWS_DIRECTIONS
            if direction != self.HORIZONTAL_WINDOW_DIRECTION
        )
        surfaces: List[SkyFacingSurfaceDescription] = []
        hidden: List[SkyFacingSurfaceDescription] = []
        wall = (self.WALL_ELEMENT, self.facade_area_in_m2, self.facade_u_value_in_watt_per_m2_per_kelvin)
        for area_in_m2, u_value in self._parts(*wall, faces_outdoor_air=True):
            surfaces.extend(
                self._equal_planes(area_in_m2, u_value, self.FACADE_TILT_IN_DEGREES, vertical_azimuths, self.reduction_factor_for_external_vertical_shading)
            )
        for area_in_m2, u_value in self._parts(*wall, faces_outdoor_air=False):
            hidden.extend(self._equal_planes(area_in_m2, u_value, self.FACADE_TILT_IN_DEGREES, vertical_azimuths, 0.0, sky_view_reduction_factor=0.0))
        roof = (self.ROOF_ELEMENT, self.roof_area_in_m2, self.roof_u_value_in_watt_per_m2_per_kelvin)
        roof_parts = self._parts(*roof, faces_outdoor_air=True)
        share = self._roof_share_facing_the_sky() if roof_parts else 0.0
        if share > 0:
            roof_tilt, roof_azimuths = self._roof_tilt_and_azimuths(share, vertical_azimuths)
            for area_in_m2, u_value in roof_parts:
                surfaces.extend(
                    self._equal_planes(area_in_m2 * share, u_value, roof_tilt, roof_azimuths, self.reduction_factor_for_external_horizontal_shading)
                )
        hidden_roof_parts = [(area_in_m2 * (1 - share), u_value) for area_in_m2, u_value in roof_parts if share < 1]
        for area_in_m2, u_value in hidden_roof_parts + self._parts(*roof, faces_outdoor_air=False):
            hidden.extend(self._equal_planes(area_in_m2, u_value, self.HORIZONTAL_TILT_IN_DEGREES, (None,), 0.0, sky_view_reduction_factor=0.0))
        return tuple(surfaces + hidden)

    def _roof_tilt_and_azimuths(
        self, share_facing_the_sky: float, vertical_azimuths: Tuple[Optional[float], ...]
    ) -> Tuple[float, Tuple[Optional[float], ...]]:
        """Return the tilt of the roof and the azimuths of its planes: four planes of a pitched roof, one of a flat one.

        Args:
            share_facing_the_sky: The share of the roof element that faces the sky, for the message.
            vertical_azimuths: The four directions of a pitched roof.

        Raises:
            UnclearRoofError: If the row's ``Code_RoofType`` is neither TR nor FR; the message names the code.
        """
        roof_type = str(self.buildingdata_ref["Code_RoofType"].values[0])
        if roof_type == self.PITCHED_ROOF_TYPE:
            return self.PITCHED_ROOF_TILT_IN_DEGREES, vertical_azimuths
        if roof_type == self.FLAT_ROOF_TYPE:
            return self.HORIZONTAL_TILT_IN_DEGREES, (None,)
        raise UnclearRoofError(
            f"TABULA building {self.buildingcode}: the tilt of its roof is unknown. The row says that {100 * share_facing_the_sky:.0f} % of the "
            f"roof faces the sky, but its Code_RoofType is {roof_type!r}, neither {self.PITCHED_ROOF_TYPE} (pitched) nor "
            f"{self.FLAT_ROOF_TYPE} (flat)"
        )

    def _parts(
        self, element: EnvelopeElement, area_in_m2: float, u_value_in_watt_per_m2_per_kelvin: float, *, faces_outdoor_air: bool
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
            element: The wall or roof descriptor.
            area_in_m2: The element's area as the transmission uses it.
            u_value_in_watt_per_m2_per_kelvin: The element's U-value as the transmission uses it.
            faces_outdoor_air: Whether to return the parts that face the outdoor air, or the others.

        Returns:
            The parts in the order of the descriptor's sub-areas; empty if none.
        """
        if getattr(self.buildingconfig, element.configured_u_value_field) is not None:
            parts = [(area_in_m2, u_value_in_watt_per_m2_per_kelvin)] if faces_outdoor_air else []
        else:
            # A row without any area of the element never gets here: its mean U-value is 0 / 0, which the transmission refuses.
            area_is_configured = getattr(self.buildingconfig, element.configured_area_field) is not None
            scaling_factor = (
                area_in_m2 / self._tabula_reference_area_in_m2(element)
                if area_is_configured
                else self.scaling_factor_according_to_conditioned_living_area
            )
            parts = [
                (float(self.buildingdata_ref[area_column].values[0]) * scaling_factor, float(self.buildingdata_ref[u_value_column].values[0]))
                for area_column, u_value_column, adjustment_column in zip(
                    element.area_columns, element.u_value_columns, element.transmission_adjustment_columns, strict=True
                )
                if (float(self.buildingdata_ref[adjustment_column].values[0]) >= 1) is faces_outdoor_air
            ]
        return [(part_area_in_m2, part_u_value) for part_area_in_m2, part_u_value in parts if part_area_in_m2 > 0]

    def _roof_share_facing_the_sky(self) -> float:
        """Return the share of the roof element that is the roof itself rather than an upper ceiling under an attic.

        The share is ``A_Estim_Roof / (A_Estim_Roof + A_Estim_UpperCeiling)``: 1 where the attic is heated or absent,
        0 where the roof element is the ceiling under an unheated attic, in between for a row that has both.

        Raises:
            UnclearRoofError: If the row states neither estimate, so the share is 0 / 0; the message names the code.
        """
        roof_estimate_in_m2 = float(self.buildingdata_ref[self.ESTIMATED_ROOF_AREA_COLUMN].values[0])
        upper_ceiling_estimate_in_m2 = float(self.buildingdata_ref[self.ESTIMATED_UPPER_CEILING_AREA_COLUMN].values[0])
        if not roof_estimate_in_m2 + upper_ceiling_estimate_in_m2 > 0:  # also an empty cell of the row
            raise UnclearRoofError(
                f"TABULA building {self.buildingcode}: the share of its roof that faces the sky is unknown. The roof has an "
                f"area, but the row states neither {self.ESTIMATED_ROOF_AREA_COLUMN} nor {self.ESTIMATED_UPPER_CEILING_AREA_COLUMN}"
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

    def building_description(self) -> BuildingDescription:
        """Return the building description of the derived TABULA building, its ranges checked.

        The five elements carry the derived areas, U-values and the floor's, wall's and roof's
        adjustment factors; one solar window per TABULA direction carries the rescaled
        per-direction area, the direction's tilt and azimuth and the row's four optics
        factors, a direction without area being a window of 0 m². The sky-facing surfaces are
        those of :py:meth:`get_sky_facing_surfaces`. The air volume is the row's room height
        times the scaled floor area.

        Raises:
            UnclearRoofError: If the row's roof faces the sky without a known tilt.
            ValueError: If a derived value lies outside its range. Both messages name the code.
        """
        try:
            sky_facing_surfaces = self.get_sky_facing_surfaces()
            return BuildingDescription(
                source=self.source(),
                conditioned_floor_area_in_m2=self.scaled_conditioned_floor_area_in_m2,
                floor=OpaqueElementDescription(
                    area_in_m2=self.floor_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=self.floor_u_value_in_watt_per_m2_per_kelvin,
                    adjustment_factor=self.floor_adjustment_factor_from_tabula,
                ),
                wall=OpaqueElementDescription(
                    area_in_m2=self.facade_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=self.facade_u_value_in_watt_per_m2_per_kelvin,
                    adjustment_factor=self.facade_adjustment_factor_from_tabula,
                ),
                roof=OpaqueElementDescription(
                    area_in_m2=self.roof_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=self.roof_u_value_in_watt_per_m2_per_kelvin,
                    adjustment_factor=self.roof_adjustment_factor_from_tabula,
                ),
                window=ElementDescription(
                    area_in_m2=self.window_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=self.window_u_value_in_watt_per_m2_per_kelvin,
                ),
                door=ElementDescription(
                    area_in_m2=self.door_area_in_m2,
                    u_value_in_watt_per_m2_per_kelvin=self.door_u_value_in_watt_per_m2_per_kelvin,
                ),
                solar_windows=self._solar_windows(),
                sky_facing_surfaces=sky_facing_surfaces,
                use_air_change_rate_per_hour=float(self.buildingdata_ref["n_air_use"].values[0]),
                infiltration_air_change_rate_per_hour=float(self.buildingdata_ref["n_air_infiltration"].values[0]),
                conditioned_air_volume_in_m3=float(self.buildingdata_ref["h_room"].values[0]) * self.scaled_conditioned_floor_area_in_m2,
                thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=self.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin,
                effective_mass_area_in_m2=self.effective_mass_area_in_m2,
                total_internal_surface_area_in_m2=self.total_internal_surface_area_in_m2,
                number_of_apartments=self.number_of_apartments,
                thermal_bridging_surcharge_in_watt_per_m2_per_kelvin=self._thermal_bridging_surcharge_in_watt_per_m2_per_kelvin(),
            )
        except UnclearRoofError:
            raise  # it names the code already
        except ValueError as error:
            raise ValueError(f"TABULA building {self.buildingcode}: {error}") from error

    def source(self) -> str:
        """Return where the numbers of the description come from: the code, the class and every override that acted.

        For example ``TABULA DE.N.SFH.05.Gen.ReEx.001.002, heat capacity class medium,
        absolute_conditioned_floor_area_in_m2 = 121.2``; an override that is unset is not named.
        """
        parts = [f"TABULA {self.buildingcode}", f"heat capacity class {self.buildingconfig.building_heat_capacity_class}"]
        for field_name in self.OVERRIDE_FIELDS:
            value = getattr(self.buildingconfig, field_name)
            if value is not None:
                parts.append(f"{field_name} = {value!r}")
        return ", ".join(parts)

    def _solar_windows(self) -> Tuple[WindowDescription, ...]:
        """Return one solar window per TABULA direction, in the order of :attr:`WINDOWS_DIRECTIONS`.

        Each carries the direction's rescaled area, its tilt (90° for a facade, 0° for the
        horizontal direction) and azimuth (``None`` for the horizontal one) and the row's four
        optics factors, the same seven numbers the Building assembled before it took them from
        the description.
        """
        windows = []
        for index, windows_direction in enumerate(self.windows_directions):
            if windows_direction == self.HORIZONTAL_WINDOW_DIRECTION:
                window_tilt_angle = self.HORIZONTAL_TILT_IN_DEGREES
            else:
                window_tilt_angle = self.FACADE_TILT_IN_DEGREES
            windows.append(
                WindowDescription(
                    area_in_m2=float(self.scaled_window_areas_in_m2[index]),
                    tilt_angle_in_degrees=window_tilt_angle,
                    azimuth_angle_in_degrees=self.WINDOW_DIRECTION_AZIMUTHS_IN_DEGREES[windows_direction],
                    frame_area_fraction_reduction_factor=self.reduction_factor_for_frame_area_fraction_of_window,
                    glass_solar_transmittance=self.total_solar_energy_transmittance_for_perpedicular_radiation,
                    nonperpendicular_reduction_factor=self.reduction_factor_for_non_perpedicular_radiation,
                    external_shading_vertical_reduction_factor=self.reduction_factor_for_external_vertical_shading,
                )
            )
        return tuple(windows)

    def _thermal_bridging_surcharge_in_watt_per_m2_per_kelvin(self) -> float:
        """Return the thermal-bridging surcharge delta_U [W/(m2 K)] of the building.

        The TABULA row's ``delta_U_ThermalBridging``, or
        :py:attr:`THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_IN_WATT_PER_M2_PER_KELVIN` for a
        row that reports 0 (findings log entry 6), unless the corrections file confirms the 0
        (:py:meth:`TabulaCorrections.states`). The row is read-only after lookup: rows with
        delta_U_ThermalBridging == 0 used to be patched to 0.1 in place before being read back,
        so the object's view of the row silently differed from the file; the correction is an
        explicit value instead. Whether 0.1 W/(m2 K) is good physics is a design-review question.
        """
        column = "delta_U_ThermalBridging"
        delta_u_thermalbridging_from_tabula = self.buildingdata_ref[column].values[0]
        if delta_u_thermalbridging_from_tabula == 0 and not TabulaCorrections.shipped().states(self.buildingcode, column):
            return self.THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_IN_WATT_PER_M2_PER_KELVIN
        return float(delta_u_thermalbridging_from_tabula)

    def get_scaling_factor_according_to_conditioned_living_area(
        self, conditioned_floor_area_in_m2_tabula_ref: float
    ) -> Tuple[float, float]:
        """Calculate scaling factors for the building.

        Either the absolute conditioned floor area or the total base area should be given.
        The conditioned floor area, the envelope surface areas or window areas are scaled with a scaling factor.
        """

        if (
            self.buildingconfig.absolute_conditioned_floor_area_in_m2 is not None
            and self.buildingconfig.total_base_area_in_m2 is not None
        ):
            raise ValueError("Only one variable can be used, the other one must be None.")

        # The TABULA row is read-only after lookup: when A_C_Ref is 0, the substituted
        # floor area used to be written back into self.buildingdata_ref["A_C_Ref"]
        # (findings log entry 3). The write-back was never re-read - A_C_Ref is read
        # exactly once, before this method runs - so it is dropped here and the row keeps
        # what the TABULA file says.

        # The absolute-conditioned-floor-area and total-base-area branches used to be two
        # verbatim copies of the same arithmetic; they are one parameterized path now,
        # with the configured target area as the only difference.
        if self.buildingconfig.absolute_conditioned_floor_area_in_m2 is not None:
            target_floor_area_in_m2_from_config: Optional[float] = (
                self.buildingconfig.absolute_conditioned_floor_area_in_m2
            )
        else:
            target_floor_area_in_m2_from_config = self.buildingconfig.total_base_area_in_m2

        # scaling conditioned floor area
        if target_floor_area_in_m2_from_config is not None:
            # this is for preventing that the conditioned_floor_area is 0 (some buildings in TABULA have conditioned_floor_area (A_C_Ref) = 0)
            if conditioned_floor_area_in_m2_tabula_ref == 0:
                scaled_conditioned_floor_area_in_m2 = target_floor_area_in_m2_from_config
                factor_of_config_floor_area_to_tabula_floor_area = 1.0
            # scaling conditioned floor area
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

            # if no value for building size is provided in config, use reference value from Tabula or 500 m^2.
        else:
            if conditioned_floor_area_in_m2_tabula_ref == 0:
                scaled_conditioned_floor_area_in_m2 = self.FALLBACK_CONDITIONED_FLOOR_AREA_IN_M2
                log.warning(
                    "There is no reference given for absolute conditioned floor area in m^2, so a default of 500 m^2 is used."
                )
            else:
                scaled_conditioned_floor_area_in_m2 = conditioned_floor_area_in_m2_tabula_ref

            scaling_factor_according_to_conditioned_living_area = 1.0

        return scaling_factor_according_to_conditioned_living_area, scaled_conditioned_floor_area_in_m2

    def _scaled_element_area_in_m2(self, element: EnvelopeElement) -> float:
        """Return the area [m2] of one envelope element, from the config or from TABULA.

        A non-``None`` value in the element's configured-area field of the building config
        wins unchanged; otherwise the element's TABULA reference sub-areas (the descriptor's
        ``area_columns``) are summed and scaled with the conditioned-living-area scaling
        factor, exactly as each of the five former ``set_*_area_parameter`` methods did.
        The helper only returns the value — the pipeline in
        :py:meth:`get_building_area_parameters` assigns it to the element's named attribute.
        """
        configured_area_in_m2: Optional[float] = getattr(self.buildingconfig, element.configured_area_field)
        if configured_area_in_m2 is not None:
            return configured_area_in_m2
        return self._tabula_reference_area_in_m2(element) * self.scaling_factor_according_to_conditioned_living_area

    def _tabula_reference_area_in_m2(self, element: EnvelopeElement) -> float:
        """Return the unscaled TABULA reference area [m2] of one element: its sub-areas summed left to right."""
        return left_associated_float_sum(
            float(self.buildingdata_ref[area_column].values[0]) for area_column in element.area_columns
        )

    def _refuse_windows_without_a_reference_window_area(self) -> None:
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
        building_code = self.buildingconfig.building_code
        per_direction_window_area_in_m2 = left_associated_float_sum(
            float(self.buildingdata_ref["A_Window_" + windows_direction].iloc[0])
            for windows_direction in self.WINDOWS_DIRECTIONS
        )
        reference_columns = " and ".join(self.WINDOW_ELEMENT.area_columns)
        if per_direction_window_area_in_m2 > 0:
            raise ZeroReferenceWindowAreaError(
                f"building code {building_code}: the TABULA row's reference window areas "
                f"{reference_columns} are both zero, but its per-direction window areas add up to "
                f"{per_direction_window_area_in_m2} m2. TABULA states this row's windows only per "
                "direction, so the row cannot be simulated consistently: the window area, U-value and "
                "transmission losses come from the reference areas, which have no windows to give"
            )
        if self.window_area_in_m2 != 0:
            raise ZeroReferenceWindowAreaError(
                f"building code {building_code}: a window area of {self.window_area_in_m2} m2 is "
                f"configured, but the TABULA row's reference window areas {reference_columns} are both "
                "zero, so there is no orientation to distribute it over; name a row with window areas "
                "or leave the window area unset"
            )

    def _door_area_in_m2_and_origin(self) -> Tuple[float, str]:
        """Return the door area [m2] and, for the report, where it came from.

        A configured door area and a row's own reference door area (``A_Door_1``) are used
        as for every other element. A row whose reference door area is 0 does not make the
        building doorless when TABULA estimates a door for it: its ``A_Estim_Door`` stands
        in for the reference door area, scaled with the conditioned-living-area scaling
        factor exactly like every other element area. Only a row without an estimate either
        keeps the door area of 0.
        """
        if self.buildingconfig.door_area_in_m2 is not None:
            return self._scaled_element_area_in_m2(self.DOOR_ELEMENT), "configured"
        reference_door_columns = " + ".join(self.DOOR_ELEMENT.area_columns)
        if self._tabula_reference_area_in_m2(self.DOOR_ELEMENT) == 0:
            estimated_door_area_in_m2 = float(self.buildingdata_ref[self.ESTIMATED_DOOR_AREA_COLUMN].values[0])
            if estimated_door_area_in_m2 > 0:
                return estimated_door_area_in_m2 * self.scaling_factor_according_to_conditioned_living_area, (
                    f"TABULA's estimated door area {self.ESTIMATED_DOOR_AREA_COLUMN}, because the row's "
                    f"reference door area {reference_door_columns} is zero"
                )
            return self._scaled_element_area_in_m2(self.DOOR_ELEMENT), (
                f"the TABULA row states neither a door area {reference_door_columns} nor an estimated one "
                f"{self.ESTIMATED_DOOR_AREA_COLUMN}"
            )
        return (
            self._scaled_element_area_in_m2(self.DOOR_ELEMENT),
            f"TABULA reference door area {reference_door_columns}",
        )

    def _door_u_value_adjustment_factor_and_origin(self) -> Tuple[float, float, str]:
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
        u_value, adjustment_factor = self._element_u_value_and_adjustment_factor(self.DOOR_ELEMENT)
        u_value_column = " / ".join(self.DOOR_ELEMENT.u_value_columns)
        if self.buildingconfig.door_u_value_in_watt_per_m2_per_kelvin is not None:
            return u_value, adjustment_factor, "configured"
        if self._tabula_reference_area_in_m2(self.DOOR_ELEMENT) != 0:
            if u_value != 0:
                return u_value, adjustment_factor, f"TABULA row, {u_value_column}"
            unrefurbished_door_u_value_in_watt_per_m2_per_kelvin = float(
                self.buildingdata_ref[self.UNREFURBISHED_DOOR_U_VALUE_COLUMN].values[0]
            )
            if unrefurbished_door_u_value_in_watt_per_m2_per_kelvin > 0:
                return unrefurbished_door_u_value_in_watt_per_m2_per_kelvin, adjustment_factor, (
                    f"TABULA row, {self.UNREFURBISHED_DOOR_U_VALUE_COLUMN}, because {u_value_column} is 0 "
                    "and the row states no door measure"
                )
        elif self.door_area_in_m2 == 0:
            return u_value, adjustment_factor, f"TABULA row, {u_value_column}; unused, the door has no area"
        elif u_value > 0:
            return u_value, adjustment_factor, f"TABULA row, {u_value_column}, although the row states no door area"
        fallback_u_value, fallback_origin = self._door_u_value_and_origin_the_row_does_not_state(u_value_column)
        return fallback_u_value, adjustment_factor, fallback_origin

    def _door_u_value_and_origin_the_row_does_not_state(self, u_value_column: str) -> Tuple[float, str]:
        """Return a door U-value [W/(m2 K)] for a row that states no positive U_Actual_Door_1, and its origin.

        The mean of the country's national rows of the row's own refurbishment variant comes
        first, then the mean of all their variants, then
        :py:attr:`DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN`.
        """
        building_code = self.buildingcode
        country_match = self.COUNTRY_CODE_PATTERN.match(building_code)
        country = country_match.group("country") if country_match is not None else None
        variant_match = self.VARIANT_CODE_PATTERN.search(building_code)
        variant = variant_match.group("variant") if variant_match is not None else None
        national_means = self.national_mean_door_u_values()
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
        return self.DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN, (
            f"default, to be reviewed: neither the row nor any {country} national TABULA row states a door "
            "U-value, so the U-value of TABULA's Irish door construction IE.Door.ReEx.01.01 is used"
        )

    def _recorded_element_values(self, element: EnvelopeElement) -> Tuple[float, float]:
        """Return one element's U-value and adjustment factor, recording where they came from in :attr:`element_origins`.

        The door has its own origin rules and records itself through
        :py:meth:`_record_element_origin`.
        """
        u_value, adjustment_factor = self._element_u_value_and_adjustment_factor(element)
        if getattr(self.buildingconfig, element.configured_u_value_field) is not None:
            origin = "configured"
        else:
            origin = f"TABULA row, area-weighted {' / '.join(element.u_value_columns)}"
        self._record_element_origin(element, origin)
        return u_value, adjustment_factor

    def _record_element_origin(self, element: EnvelopeElement, origin: str) -> None:
        """Record where one element's U-value and adjustment factor came from, in :attr:`element_origins`."""
        configured = getattr(self.buildingconfig, element.configured_u_value_field) is not None
        self.element_origins[element.element_name] = ElementOrigin(
            u_value_origin=origin,
            fixed_adjustment_factor=element.fixed_adjustment_factor,
            adjustment_factor_from_tabula_row=bool(element.transmission_adjustment_columns) and not configured,
        )

    def _element_u_value_and_adjustment_factor(self, element: EnvelopeElement) -> Tuple[float, float]:
        """Return the U-value [W/(m2 K)] and transmission adjustment factor of one element.

        A non-``None`` value in the element's configured-U-value field of the building
        config is returned unchanged, paired with the descriptor's fixed adjustment
        factor. Otherwise the U-value is the TABULA sub-areas' area-weighted average of
        the ``u_value_columns`` — with the summands in column order and the reference
        areas as weights and divisor, so the float results of the former per-element
        methods are reproduced bit for bit. For the door (one column, zero-area guard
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
        configured_u_value: Optional[float] = getattr(self.buildingconfig, element.configured_u_value_field)
        if configured_u_value is not None:
            return configured_u_value, element.fixed_adjustment_factor

        u_values = [float(self.buildingdata_ref[u_value_column].values[0]) for u_value_column in element.u_value_columns]
        reference_areas_in_m2 = [
            float(self.buildingdata_ref[area_column].values[0]) for area_column in element.area_columns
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
            float(self.buildingdata_ref[adjustment_column].values[0])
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
                f"building code {self.buildingconfig.building_code}: element {element.element_name} has "
                f"zero total U-value-times-area over its positive-area sub-elements; "
                f"columns {element.u_value_columns + element.area_columns + element.transmission_adjustment_columns} "
                f"have U-values {u_values}, areas {reference_areas_in_m2} and adjustment factors {adjustment_factors}"
            )
        weighted_adjustment_sum = left_associated_float_sum(
            sub_u_value * sub_area_in_m2 * sub_adjustment_factor
            for sub_u_value, sub_area_in_m2, sub_adjustment_factor in positive_area_sub_elements
        )
        return u_value, weighted_adjustment_sum / total_weight_in_watt_per_kelvin

    def get_number_of_apartments(
        self,
        conditioned_floor_area_in_m2: float,
        scaling_factor: float,
        buildingdata: pd.DataFrame,
    ) -> float:
        """Get number of apartments.

        Either from config or from tabula or through approximation with data from
        https://www.umweltbundesamt.de/daten/private-haushalte-konsum/wohnen/wohnflaeche#zahl-der-wohnungen-gestiegen.
        The config and TABULA sources shared verbatim fallback logic; it is one
        parameterized path now. Only the TABULA source falls back on a rescaled building
        (``scaling_factor != 1``), because a rescaled reference apartment count no longer
        matches the scaled floor area - a configured count is trusted as given.
        """

        if self.buildingconfig.number_of_apartments is not None:
            number_of_apartments_origin = self.buildingconfig.number_of_apartments
            use_average_apartment_size_fallback = number_of_apartments_origin == 0
        else:
            number_of_apartments_origin = float(buildingdata["n_Apartment"].values[0])
            # if no value given or if the area given in the config is bigger than the tabula ref area
            use_average_apartment_size_fallback = number_of_apartments_origin == 0 or scaling_factor != 1

        if use_average_apartment_size_fallback:
            # check table from the link for the year 2021
            number_of_apartments = conditioned_floor_area_in_m2 / self.AVERAGE_LIVING_AREA_PER_APARTMENT_IN_2021_IN_M2
        elif number_of_apartments_origin > 0:
            number_of_apartments = number_of_apartments_origin
        else:
            raise ValueError("Number of apartments can not be negative.")

        return number_of_apartments
