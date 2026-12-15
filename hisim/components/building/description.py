"""The building description: every quantity the 5R1C building's model parameters need, stated in final form.

A building description lists the envelope elements with their areas, U-values and adjustment factors, the windows
that receive solar gains, the wall and roof planes that face the sky, the air change rates and the air volume, the
ISO 13790 thermal mass and surface quantities, the apartment count and the thermal-bridging surcharge.
``BuildingModelParameters`` computes the conductances, capacities and the maximum heating demand from it and from
nothing else of the building. A TABULA building gets its description
from the TABULA building derivation (:meth:`BuildingDescription.from_tabula`).

Every class checks its own fields when it is built and refuses a wrong value by field name and value: a number must be
an ``int`` or a ``float`` and finite (a ``bool`` is refused, nothing is coerced), and it must lie in the range its class
declares.
"""

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Mapping, Optional, Tuple

from dataclasses_json import Undefined, dataclass_json

if TYPE_CHECKING:
    from hisim.components.building.config import BuildingConfig


@dataclass(frozen=True)
class Range:
    """An interval a number of a building description must lie in, closed or open at either end.

    For example, ``Range(0.0, 360.0, includes_maximum=False)`` accepts an azimuth of 0° and of 359.9°, not of 360°.
    """

    #: The lower end of the interval, in the unit of the field it checks.
    minimum: float
    #: The upper end of the interval, in the unit of the field it checks; ``math.inf`` for none.
    maximum: float = math.inf
    #: Whether the lower end itself is accepted.
    includes_minimum: bool = True
    #: Whether the upper end itself is accepted.
    includes_maximum: bool = True

    def contains(self, value: float) -> bool:
        """Return whether a number lies in the interval."""
        above_minimum = value >= self.minimum if self.includes_minimum else value > self.minimum
        below_maximum = value <= self.maximum if self.includes_maximum else value < self.maximum
        return above_minimum and below_maximum

    def __str__(self) -> str:
        """Return the interval as a refusal names it, for example ``>= 0``, ``> 0`` or ``in [0, 360)``."""
        lower = ">=" if self.includes_minimum else ">"
        if self.maximum == math.inf:
            return f"{lower} {self.minimum:g}"
        opening = "[" if self.includes_minimum else "("
        closing = "]" if self.includes_maximum else ")"
        return f"in {opening}{self.minimum:g}, {self.maximum:g}{closing}"


class Ranges:
    """The intervals the classes of a building description share, named once."""

    #: Zero or more: areas, U-values, air change rates, the thermal-bridging surcharge.
    NOT_NEGATIVE: ClassVar[Range] = Range(0.0)
    #: More than zero: the floor area, the air volume and the three ISO 13790 mass and surface quantities.
    POSITIVE: ClassVar[Range] = Range(0.0, includes_minimum=False)
    #: From zero to one, both included: adjustment factors, reduction factors and solar absorptances.
    UNIT_INTERVAL: ClassVar[Range] = Range(0.0, 1.0)
    #: The tilt of a window or a sky-facing surface against the horizontal in degrees: 0 horizontal, 90 vertical.
    TILT_IN_DEGREES: ClassVar[Range] = Range(0.0, 90.0)
    #: The azimuth of a window or a sky-facing surface in degrees, 180 being south; 360 is north again and is stated as 0.
    AZIMUTH_IN_DEGREES: ClassVar[Range] = Range(0.0, 360.0, includes_maximum=False)


def require_a_number_in_range(owner: str, field_name: str, value: object, allowed: Range) -> None:
    """Refuse a field's value by name unless it is a finite number in its allowed range; runs when a class is built.

    For example, ``require_a_number_in_range("ElementDescription", "area_in_m2", -1.0, Ranges.NOT_NEGATIVE)`` raises a
    ``ValueError`` that names ``ElementDescription.area_in_m2``, the value -1.0 and the range ``>= 0``.

    Args:
        owner: The class whose field is checked, for the message.
        field_name: The field's name, for the message.
        value: The value as given; nothing is coerced.
        allowed: The interval the value must lie in.

    Raises:
        TypeError: If the value is a ``bool``, ``None``, a string or anything else that is not an ``int`` or a ``float``.
        ValueError: If the number is not finite or lies outside the interval.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{owner}.{field_name} must be a number, not {value!r} of type {type(value).__name__}")
    if not math.isfinite(value):
        raise ValueError(f"{owner}.{field_name} must be a finite number, not {value!r}")
    if not allowed.contains(value):
        raise ValueError(f"{owner}.{field_name} must be {allowed}, not {value!r}")


def require_an_azimuth_exactly_when_tilted(owner: str, plane: str, tilt_angle_in_degrees: float, azimuth_angle_in_degrees: object) -> None:
    """Refuse an azimuth on a horizontal plane and none on a tilted one; the tilt is checked before.

    For example, ``require_an_azimuth_exactly_when_tilted("WindowDescription", "window", 0.0, 180.0)`` raises a
    ``ValueError`` that names ``WindowDescription.azimuth_angle_in_degrees`` and "a horizontal window (tilt 0)".

    Args:
        owner: The class whose azimuth is checked, for the message.
        plane: What the plane is, for the message: "window" or "surface".
        tilt_angle_in_degrees: The plane's tilt, already checked to lie in its range.
        azimuth_angle_in_degrees: The azimuth as given; nothing is coerced.

    Raises:
        TypeError: If a tilted plane's azimuth is not an ``int`` or a ``float``, ``None`` among them.
        ValueError: If a horizontal plane states an azimuth, or a tilted plane's azimuth is not finite or outside
            ``Ranges.AZIMUTH_IN_DEGREES``.
    """
    if tilt_angle_in_degrees == 0:
        if azimuth_angle_in_degrees is not None:
            raise ValueError(
                f"{owner}.azimuth_angle_in_degrees must be None for a horizontal {plane} (tilt 0), not {azimuth_angle_in_degrees!r}"
            )
        return
    require_a_number_in_range(owner, "azimuth_angle_in_degrees", azimuth_angle_in_degrees, Ranges.AZIMUTH_IN_DEGREES)


@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class ElementDescription:
    """A window or a door element of the envelope: its area and U-value, with no adjustment factor.

    Window and door lose their heat to the outdoor air, so their adjustment factor is 1. The window element's area is
    the area its transmission conductance multiplies; the windows that receive solar gains are stated apart, in
    :attr:`BuildingDescription.solar_windows`.
    """

    #: The element's area, in m²; a building without a door states 0.
    area_in_m2: float
    #: The element's U-value, in W/(m²K). 0 is accepted: the TABULA catalogue states it beside positive areas.
    u_value_in_watt_per_m2_per_kelvin: float

    #: The interval of every numeric field.
    RANGES: ClassVar[Mapping[str, Range]] = {
        "area_in_m2": Ranges.NOT_NEGATIVE,
        "u_value_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
    }

    def __post_init__(self) -> None:
        """Refuse a field that is not a finite number in its range, naming the field and the value."""
        for field_name, allowed in self.RANGES.items():
            require_a_number_in_range(type(self).__name__, field_name, getattr(self, field_name), allowed)


@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class OpaqueElementDescription(ElementDescription):
    """A floor, wall or roof element of the envelope: area, U-value and the adjustment factor b of ISO 13790.

    The adjustment factor scales the element's conductance for what lies behind it: 1 for outdoor air, less for an
    unheated cellar or the ground.
    """

    #: The adjustment factor b, dimensionless, from 0 to 1.
    adjustment_factor: float

    #: The interval of every numeric field.
    RANGES: ClassVar[Mapping[str, Range]] = {
        **ElementDescription.RANGES,
        "adjustment_factor": Ranges.UNIT_INTERVAL,
    }


@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class WindowDescription:
    """One window that receives solar gains: its area, its orientation and its four optical reduction factors.

    A horizontal window (tilt 0) has no azimuth and states ``None``; a tilted one states its azimuth. The optics
    multiply the solar radiation on the window by the glazed share ``1 - frame_area_fraction_reduction_factor``, the
    glass transmittance and the two reduction factors.
    """

    #: The window's area including the frame, in m².
    area_in_m2: float
    #: The tilt against the horizontal, in degrees: 0 horizontal, 90 vertical.
    tilt_angle_in_degrees: float
    #: The azimuth in degrees, 180 being south; ``None`` exactly when the tilt is 0.
    azimuth_angle_in_degrees: Optional[float]
    #: The share of the area the frame takes, dimensionless (TABULA ``F_f``): 0 is frameless, 0.3 leaves 70 % glass.
    frame_area_fraction_reduction_factor: float
    #: The total solar energy transmittance of the glass for perpendicular radiation, dimensionless (``g_gl_n``).
    glass_solar_transmittance: float
    #: The reduction factor for radiation that is not perpendicular, dimensionless (``F_w``).
    nonperpendicular_reduction_factor: float
    #: The reduction factor for external vertical shading, dimensionless (``F_sh_vert``); 1 means no shading.
    external_shading_vertical_reduction_factor: float

    #: The interval of every numeric field but the azimuth, which depends on the tilt.
    RANGES: ClassVar[Mapping[str, Range]] = {
        "area_in_m2": Ranges.NOT_NEGATIVE,
        "tilt_angle_in_degrees": Ranges.TILT_IN_DEGREES,
        "frame_area_fraction_reduction_factor": Ranges.UNIT_INTERVAL,
        "glass_solar_transmittance": Ranges.UNIT_INTERVAL,
        "nonperpendicular_reduction_factor": Ranges.UNIT_INTERVAL,
        "external_shading_vertical_reduction_factor": Ranges.UNIT_INTERVAL,
    }

    def __post_init__(self) -> None:
        """Refuse a field outside its range, and an azimuth on a horizontal window or none on a tilted one.

        Raises:
            TypeError: If a number is not an ``int`` or a ``float``, among them a tilted window's azimuth of ``None``.
            ValueError: If a number is not finite or outside its range, or a horizontal window states an azimuth.
        """
        owner = type(self).__name__
        for field_name, allowed in self.RANGES.items():
            require_a_number_in_range(owner, field_name, getattr(self, field_name), allowed)
        require_an_azimuth_exactly_when_tilted(owner, "window", self.tilt_angle_in_degrees, self.azimuth_angle_in_degrees)


@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class SkyFacingSurfaceDescription:
    """One opaque plane of the envelope that absorbs solar radiation and radiates heat to the sky (ISO 13790 11.3).

    A wall or roof plane with its area, U-value, orientation and shading factor, and its solar absorptance where its
    source states one; ``None`` takes the building's absorptance (D13 of
    ``roadmap/opaque_solar_and_sky_radiation_spec.md``). The windows and the door are no such surface: their sky term
    follows from :attr:`BuildingDescription.solar_windows`, the window element and the door, and they absorb nothing
    (D6). A horizontal surface (tilt 0) has no azimuth and states ``None``; a tilted one states its azimuth.

    Example: a south quarter of the walls of the default German single-family home is ``area_in_m2=35.3,
    u_value_in_watt_per_m2_per_kelvin=0.234, tilt_angle_in_degrees=90, azimuth_angle_in_degrees=180,
    external_shading_reduction_factor=0.6, solar_absorptance=None``.
    """

    #: The surface's area, in m².
    area_in_m2: float
    #: The surface's U-value U_c of ISO 13790 Eq. 46 and 47, in W/(m²K), without the thermal-bridging surcharge (D9).
    u_value_in_watt_per_m2_per_kelvin: float
    #: The tilt against the horizontal, in degrees: 0 horizontal, 90 vertical.
    tilt_angle_in_degrees: float
    #: The azimuth in degrees, 180 being south; ``None`` exactly when the tilt is 0.
    azimuth_angle_in_degrees: Optional[float]
    #: The shading reduction factor for external obstacles F_sh,ob of ISO 13790 11.4.4, dimensionless; 1 means none.
    external_shading_reduction_factor: float
    #: The solar absorptance α of the outer surface, dimensionless; ``None`` for the building's (D13).
    solar_absorptance: Optional[float]

    #: The interval of every numeric field but the azimuth, which depends on the tilt, and the absorptance, which may
    #: be ``None``.
    RANGES: ClassVar[Mapping[str, Range]] = {
        "area_in_m2": Ranges.NOT_NEGATIVE,
        "u_value_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
        "tilt_angle_in_degrees": Ranges.TILT_IN_DEGREES,
        "external_shading_reduction_factor": Ranges.UNIT_INTERVAL,
    }

    def __post_init__(self) -> None:
        """Refuse a field outside its range, an azimuth on a horizontal surface or none on a tilted one.

        Raises:
            TypeError: If a number is not an ``int`` or a ``float``, among them a tilted surface's azimuth of ``None``.
            ValueError: If a number is not finite or outside its range, or a horizontal surface states an azimuth.
        """
        owner = type(self).__name__
        for field_name, allowed in self.RANGES.items():
            require_a_number_in_range(owner, field_name, getattr(self, field_name), allowed)
        require_an_azimuth_exactly_when_tilted(owner, "surface", self.tilt_angle_in_degrees, self.azimuth_angle_in_degrees)
        if self.solar_absorptance is not None:
            require_a_number_in_range(owner, "solar_absorptance", self.solar_absorptance, Ranges.UNIT_INTERVAL)


@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class BuildingDescription:
    """Every quantity the model parameters of a building need, in final form, with the source of the numbers.

    The model parameters (``BuildingModelParameters``) compute from it the element conductances U · A · b, the ventilation
    conductance 0.34 Wh/(m³K) · (use + infiltration air change rate) · air volume, the thermal-bridging conductance,
    the ISO 13790 network constants and the maximum heating demand. Terms: A_f is the conditioned floor area; C_m, A_m
    and A_tot are the thermal capacity, the effective mass area and the total internal surface area of ISO 13790.

    Example: the TABULA row ``DE.N.SFH.05.Gen.ReEx.001.002`` at 121.2 m² gives a description with five solar windows
    (south, east, north, west, horizontal), eight sky-facing surfaces (four wall and four roof quarters) and the source
    ``TABULA DE.N.SFH.05.Gen.ReEx.001.002, heat capacity class medium, absolute_conditioned_floor_area_in_m2 = 121.2``.
    """

    #: Where the numbers come from, one statement for the whole description; not empty.
    source: str
    #: The conditioned floor area A_f, in m². It sizes the specific heating load and the KPIs per area; it does not
    #: enter the 5R1C network.
    conditioned_floor_area_in_m2: float
    #: The floor element.
    floor: OpaqueElementDescription
    #: The wall element (the façade).
    wall: OpaqueElementDescription
    #: The roof element.
    roof: OpaqueElementDescription
    #: The window element; its area is the one the window conductance multiplies.
    window: ElementDescription
    #: The door element.
    door: ElementDescription
    #: The windows that receive solar gains, possibly none. Their areas need not add up to the window element's area.
    solar_windows: Tuple[WindowDescription, ...]
    #: The wall and roof planes that absorb solar radiation and radiate heat to the sky, possibly none (D4 of
    #: ``roadmap/opaque_solar_and_sky_radiation_spec.md``); the windows and the door are none of them.
    sky_facing_surfaces: Tuple[SkyFacingSurfaceDescription, ...]
    #: The air change rate of use, in 1/h.
    use_air_change_rate_per_hour: float
    #: The air change rate of infiltration, in 1/h.
    infiltration_air_change_rate_per_hour: float
    #: The conditioned air volume V, in m³.
    conditioned_air_volume_in_m3: float
    #: The thermal capacity C_m of the building's thermal mass, in J/K.
    thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: float
    #: The effective mass area A_m, in m².
    effective_mass_area_in_m2: float
    #: The total internal surface area A_tot, in m².
    total_internal_surface_area_in_m2: float
    #: The number of apartments, an integer of at least one.
    number_of_apartments: int
    #: The thermal-bridging surcharge on every element's U-value, in W/(m²K); it enters the maximum demand only.
    thermal_bridging_surcharge_in_watt_per_m2_per_kelvin: float

    #: The interval of every plain numeric field; the apartment count is checked as an integer of its own.
    RANGES: ClassVar[Mapping[str, Range]] = {
        "conditioned_floor_area_in_m2": Ranges.POSITIVE,
        "use_air_change_rate_per_hour": Ranges.NOT_NEGATIVE,
        "infiltration_air_change_rate_per_hour": Ranges.NOT_NEGATIVE,
        "conditioned_air_volume_in_m3": Ranges.POSITIVE,
        "thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin": Ranges.POSITIVE,
        "effective_mass_area_in_m2": Ranges.POSITIVE,
        "total_internal_surface_area_in_m2": Ranges.POSITIVE,
        "thermal_bridging_surcharge_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
    }
    #: The class each element field must hold exactly: an opaque element carries an adjustment factor, a window or a
    #: door none.
    ELEMENT_CLASSES: ClassVar[Mapping[str, type]] = {
        "floor": OpaqueElementDescription,
        "wall": OpaqueElementDescription,
        "roof": OpaqueElementDescription,
        "window": ElementDescription,
        "door": ElementDescription,
    }

    def __post_init__(self) -> None:
        """Refuse an empty source, a wrong element, a solar window or surface that is not one, and a number out of its range.

        Raises:
            TypeError: If a field holds a value of the wrong type: the source not a string, an element not of its
                class, the solar windows not a tuple of :class:`WindowDescription`, the sky-facing surfaces not a tuple
                of :class:`SkyFacingSurfaceDescription`, a number not an ``int`` or a ``float``, the apartment count not
                an ``int``.
            ValueError: If the source is empty, or a number is not finite or outside its range.
        """
        owner = type(self).__name__
        if not isinstance(self.source, str):
            raise TypeError(f"{owner}.source must be a text, not {self.source!r} of type {type(self.source).__name__}")
        if not self.source.strip():
            raise ValueError(f"{owner}.source must name where the numbers come from, not {self.source!r}")
        for field_name, element_class in self.ELEMENT_CLASSES.items():
            element = getattr(self, field_name)
            if type(element) is not element_class:  # pylint: disable=unidiomatic-typecheck  # an opaque element is no window
                raise TypeError(f"{owner}.{field_name} must be a {element_class.__name__}, not {element!r}")
        if not isinstance(self.solar_windows, tuple) or not all(isinstance(window, WindowDescription) for window in self.solar_windows):
            raise TypeError(f"{owner}.solar_windows must be a tuple of WindowDescription, not {self.solar_windows!r}")
        surfaces = self.sky_facing_surfaces
        if not isinstance(surfaces, tuple) or not all(isinstance(surface, SkyFacingSurfaceDescription) for surface in surfaces):
            raise TypeError(f"{owner}.sky_facing_surfaces must be a tuple of SkyFacingSurfaceDescription, not {surfaces!r}")
        for field_name, allowed in self.RANGES.items():
            require_a_number_in_range(owner, field_name, getattr(self, field_name), allowed)
        if isinstance(self.number_of_apartments, bool) or not isinstance(self.number_of_apartments, int):
            raise TypeError(
                f"{owner}.number_of_apartments must be an integer, not {self.number_of_apartments!r} "
                f"of type {type(self.number_of_apartments).__name__}"
            )
        if self.number_of_apartments < 1:
            raise ValueError(f"{owner}.number_of_apartments must be >= 1, not {self.number_of_apartments!r}")

    @classmethod
    def from_tabula(cls, config: "BuildingConfig") -> "BuildingDescription":
        """Return the description of the TABULA building a configuration specifies: the TABULA building derivation.

        The derivation reads the TABULA row the configuration's ``building_code`` names, scales it to the configured
        floor area, applies the configured area, U-value and apartment overrides and takes C_m and A_m from the
        configured heat capacity class. Its ``source`` names the code, the class and every override that acted.

        Args:
            config: A building configuration that names a TABULA code.

        Returns:
            The building description of that TABULA building.

        Raises:
            ValueError: If the row has no consistent windows, or the derived description is refused by its ranges.
        """
        # Imported here because the derivation module builds descriptions and therefore imports this one.
        from hisim.components.building.tabula_derivation import (  # pylint: disable=import-outside-toplevel
            TabulaBuildingDerivation,
        )

        return TabulaBuildingDerivation(config).description
