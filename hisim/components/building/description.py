"""The building description: every quantity the 5R1C building's model parameters need, stated in final form.

A building description lists the envelope elements with their areas, U-values and adjustment factors, the windows
that receive solar gains, the wall and roof planes that face the sky, the air change rates and the air volume, the
ISO 13790 thermal mass and surface quantities, the apartment count and the thermal-bridging surcharge.
``BuildingModelParameters`` computes the conductances and capacities from it alone, and the maximum heating demand
from it and the design outside temperature, unless the configuration states that demand. A TABULA building gets its description from the TABULA building derivation
(``TabulaBuildingDerivation(config).description`` in ``tabula_derivation.py``).
This module imports no other module of HiSim, so every other module of the building package can import it.

Every class checks its own fields when it is built and refuses a wrong value by field name and value: a number must be
an ``int`` or a ``float`` and finite (a ``bool`` and a text are refused, not converted), and it must lie in the range its
class declares. An ``int`` is stored as a ``float``, except the number of apartments, which must be an ``int``.

Reading a description from a dictionary (``from_dict``) checks the written values first, so a text, a ``bool``, ``None``
or 1.5 apartments is refused there too and not converted to the field's type.
"""

import math
from dataclasses import dataclass, fields, is_dataclass
from types import MappingProxyType
from typing import Callable, ClassVar, Mapping, Optional, Tuple, Type, TypeVar, Union, get_args, get_origin, get_type_hints

from dataclasses_json import Undefined, dataclass_json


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
    try:
        is_finite = math.isfinite(value)
    except OverflowError:  # an integer too large for a float
        is_finite = False
    if not is_finite:
        raise ValueError(f"{owner}.{field_name} must be a finite number, not {value!r}")
    if not allowed.contains(value):
        raise ValueError(f"{owner}.{field_name} must be {allowed}, not {value!r}")


def check_and_store_as_float(description: object, field_name: str, allowed: Range) -> None:
    """Refuse a field of a description unless it is a number in its range, and store it as a ``float``.

    A record writes 1 and 1.0 differently and reads both as 1.0, so a description that kept a factor given as the
    integer 1 would give a record that another run cannot repeat line by line.

    Args:
        description: The frozen description whose ``__post_init__`` calls this.
        field_name: The name of the field.
        allowed: The interval the value must lie in.

    Raises:
        TypeError: If the value is not a number.
        ValueError: If the number is not finite or lies outside the interval.
    """
    value = getattr(description, field_name)
    require_a_number_in_range(type(description).__name__, field_name, value, allowed)
    object.__setattr__(description, field_name, float(value))


def check_and_store_azimuth(description: Union["WindowDescription", "SkyFacingSurfaceDescription"], plane: str) -> None:
    """Refuse an azimuth on a horizontal plane and none on a tilted one, and store a stated azimuth as a ``float``.

    For example, a ``WindowDescription`` with the tilt 0 and the azimuth 180 raises a ``ValueError`` that names
    ``WindowDescription.azimuth_angle_in_degrees`` and "a horizontal window (tilt 0)".

    Args:
        description: The frozen window or surface whose ``__post_init__`` calls this after it checked the tilt.
        plane: What the plane is, for the message: "window" or "surface".

    Raises:
        TypeError: If a tilted plane's azimuth is not an ``int`` or a ``float``, ``None`` among them.
        ValueError: If a horizontal plane states an azimuth, or a tilted plane's azimuth is not finite or outside
            ``Ranges.AZIMUTH_IN_DEGREES``.
    """
    if description.tilt_angle_in_degrees != 0:
        check_and_store_as_float(description, "azimuth_angle_in_degrees", Ranges.AZIMUTH_IN_DEGREES)
    elif description.azimuth_angle_in_degrees is not None:
        raise ValueError(
            f"{type(description).__name__}.azimuth_angle_in_degrees must be None for a horizontal {plane} (tilt 0), "
            f"not {description.azimuth_angle_in_degrees!r}"
        )


def require_a_number(owner: str, field_name: str, value: object) -> None:
    """Refuse a field's value by name unless it is a finite ``int`` or ``float``, whatever its size.

    For example, ``require_a_number("ElementDescription", "area_in_m2", "100")`` raises a ``TypeError`` that names
    ``ElementDescription.area_in_m2``, the value ``'100'`` and its type ``str``.

    Raises:
        TypeError: If the value is a ``bool``, ``None``, a string or anything else that is not an ``int`` or a ``float``.
        ValueError: If the number is not finite.
    """
    require_a_number_in_range(owner, field_name, value, Range(-math.inf))


def require_a_number_or_none(owner: str, field_name: str, value: object) -> None:
    """Refuse a field's value by name unless it is ``None`` or a finite number: a field that may be left open.

    Raises:
        TypeError: If the value is a ``bool``, a string or anything else that is neither ``None`` nor a number.
        ValueError: If the number is not finite.
    """
    if value is not None:
        require_a_number(owner, field_name, value)


def require_an_integer(owner: str, field_name: str, value: object) -> None:
    """Refuse a field's value by name unless it is an ``int``; a ``bool`` and a float such as 2.0 are refused.

    Raises:
        TypeError: If the value is not an ``int``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{owner}.{field_name} must be an integer, not {value!r} of type {type(value).__name__}")


def require_a_text(owner: str, field_name: str, value: object) -> None:
    """Refuse a field's value by name unless it is a string.

    Raises:
        TypeError: If the value is not a ``str``.
    """
    if not isinstance(value, str):
        raise TypeError(f"{owner}.{field_name} must be a text, not {value!r} of type {type(value).__name__}")


#: The check a written value must pass for each annotation a description field can have, before ``from_dict``
#: converts it. A nested description class and a tuple of them are walked into and have no entry here.
WRITTEN_VALUE_CHECKS: Mapping[object, Callable[[str, str, object], None]] = MappingProxyType(
    {
        float: require_a_number,
        Optional[float]: require_a_number_or_none,
        int: require_an_integer,
        str: require_a_text,
    }
)


def refuse_written_values_of_the_wrong_type(description_class: type, written: object, path: str) -> None:
    """Refuse a dictionary whose values ``from_dict`` would otherwise convert to the field types without a word.

    ``dataclasses_json`` passes every written value through ``int()``, ``float()`` or ``str()`` before it builds the
    class, so the checks of ``__post_init__`` never see the value as written: 1.5 apartments would arrive as 1,
    ``True`` as the area 1.0, the text ``"100"`` as the number 100 and the source 123 as ``"123"``. This check reads
    the dictionary first and walks into every element and window. An ``int`` where a float belongs passes, because it
    is that number. A key no field has is left to ``from_dict``, which refuses it.

    For example, ``{"area_in_m2": "100", "u_value_in_watt_per_m2_per_kelvin": 1.8}`` checked as an
    ``ElementDescription`` at the path ``"BuildingDescription.door"`` raises a ``TypeError`` that names
    ``BuildingDescription.door.area_in_m2``, the value ``'100'`` and its type ``str``.

    Args:
        description_class: The description class the dictionary is to be read as.
        written: The dictionary as written, for example parsed from a YAML file.
        path: Where the dictionary stands, for the message: the class name, then the field names down to it.

    Raises:
        TypeError: If a value is not of the kind its field holds: no dictionary where a class belongs, no list where
            the windows belong, no number, integer or text where one belongs.
        ValueError: If the dictionary lacks a field of the class, or a number is not finite.
        NotImplementedError: If a field has an annotation this check knows no rule for.
    """
    if not isinstance(written, Mapping):
        raise TypeError(
            f"{path} must be a mapping with the fields of {description_class.__name__}, not {written!r} of type {type(written).__name__}"
        )
    missing = [field.name for field in fields(description_class) if field.name not in written]
    if missing:
        raise ValueError(f"{path} must state {', '.join(missing)}")
    annotations = get_type_hints(description_class)
    for field in fields(description_class):
        annotation, value = annotations[field.name], written[field.name]
        if is_dataclass(annotation) and isinstance(annotation, type):
            refuse_written_values_of_the_wrong_type(annotation, value, f"{path}.{field.name}")
        elif get_origin(annotation) is tuple:
            if not isinstance(value, (list, tuple)):
                raise TypeError(f"{path}.{field.name} must be a list, not {value!r} of type {type(value).__name__}")
            for index, item in enumerate(value):
                refuse_written_values_of_the_wrong_type(get_args(annotation)[0], item, f"{path}.{field.name}[{index}]")
        elif annotation in WRITTEN_VALUE_CHECKS:
            WRITTEN_VALUE_CHECKS[annotation](path, field.name, value)
        else:
            raise NotImplementedError(f"{path}.{field.name} has the annotation {annotation!r}, for which no check of a written value exists")


DescriptionClass = TypeVar("DescriptionClass")


def checking_written_values(description_class: Type[DescriptionClass]) -> Type[DescriptionClass]:
    """Make the ``from_dict`` of a description class check the written values before it converts them; a class decorator.

    It stands above ``dataclass_json``, which adds the converting ``from_dict``, and puts
    :func:`refuse_written_values_of_the_wrong_type` in front of it. For example,
    ``ElementDescription.from_dict({"area_in_m2": True, "u_value_in_watt_per_m2_per_kelvin": 1.8})`` then raises a
    ``TypeError`` naming ``ElementDescription.area_in_m2`` and builds no element with the area 1.0.

    Args:
        description_class: A description class that ``dataclass_json`` has given its ``from_dict``.

    Returns:
        The same class, its ``from_dict`` now checking first.
    """
    converting_from_dict: Callable[..., DescriptionClass] = description_class.from_dict  # type: ignore[attr-defined]  # dataclass_json adds it

    def from_dict(cls: Type[DescriptionClass], written: object, *, infer_missing: bool = False) -> DescriptionClass:
        """Return the description a dictionary states, refusing a value that is not of the kind its field holds."""
        refuse_written_values_of_the_wrong_type(cls, written, cls.__name__)
        return converting_from_dict(written, infer_missing=infer_missing)

    description_class.from_dict = classmethod(from_dict)  # type: ignore[attr-defined]  # dataclass_json adds it
    return description_class


@checking_written_values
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
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "area_in_m2": Ranges.NOT_NEGATIVE,
            "u_value_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a field that is not a finite number in its range, naming the field and the value."""
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)


@checking_written_values
@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class OpaqueElementDescription:
    """A floor, wall or roof element of the envelope: area, U-value and the adjustment factor b of ISO 13790.

    The adjustment factor scales the element's conductance for what lies behind it: 1 for outdoor air, less for an
    unheated cellar or the ground. The class stands beside :class:`ElementDescription` and is no kind of it: a floor
    is not accepted where a window belongs, nor a window where a floor belongs.
    """

    #: The element's area, in m².
    area_in_m2: float
    #: The element's U-value, in W/(m²K). 0 is accepted: the TABULA catalogue states it beside positive areas.
    u_value_in_watt_per_m2_per_kelvin: float
    #: The adjustment factor b, dimensionless, from 0 to 1.
    adjustment_factor: float

    #: The interval of every numeric field.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "area_in_m2": Ranges.NOT_NEGATIVE,
            "u_value_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
            "adjustment_factor": Ranges.UNIT_INTERVAL,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a field that is not a finite number in its range, naming the field and the value."""
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)


@checking_written_values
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
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "area_in_m2": Ranges.NOT_NEGATIVE,
            "tilt_angle_in_degrees": Ranges.TILT_IN_DEGREES,
            "frame_area_fraction_reduction_factor": Ranges.UNIT_INTERVAL,
            "glass_solar_transmittance": Ranges.UNIT_INTERVAL,
            "nonperpendicular_reduction_factor": Ranges.UNIT_INTERVAL,
            "external_shading_vertical_reduction_factor": Ranges.UNIT_INTERVAL,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a field outside its range, and an azimuth on a horizontal window or none on a tilted one.

        Raises:
            TypeError: If a number is not an ``int`` or a ``float``, among them a tilted window's azimuth of ``None``.
            ValueError: If a number is not finite or outside its range, or a horizontal window states an azimuth.
        """
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)
        check_and_store_azimuth(self, "window")


@checking_written_values
@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class SkyFacingSurfaceDescription:
    """One opaque plane of the envelope that absorbs solar radiation and radiates heat to the sky (ISO 13790 11.3).

    A wall or roof plane with its area, U-value, orientation and shading factor, and its solar absorptance where its
    source states one; ``None`` takes the building's absorptance. The windows and the door are no such surface: their
    sky term follows from :attr:`BuildingDescription.solar_windows`, the window element and the door, and they absorb
    nothing. A horizontal surface (tilt 0) has no azimuth and states ``None``; a tilted one states its azimuth.

    A part of the wall or the roof without sun and sky is a surface too, with both reduction factors 0: a wall against a
    neighbouring house or an unheated space, or the ceiling under an unheated attic.

    Example: a south quarter of the walls of the default German single-family home is ``area_in_m2=35.3,
    u_value_in_watt_per_m2_per_kelvin=0.234, tilt_angle_in_degrees=90, azimuth_angle_in_degrees=180,
    external_shading_reduction_factor=0.6, sky_view_reduction_factor=1, solar_absorptance=None``.
    """

    #: The surface's area, in m².
    area_in_m2: float
    #: The surface's U-value U_c of ISO 13790 Eq. 46 and 47, in W/(m²K), without the thermal-bridging surcharge.
    u_value_in_watt_per_m2_per_kelvin: float
    #: The tilt against the horizontal, in degrees: 0 horizontal, 90 vertical.
    tilt_angle_in_degrees: float
    #: The azimuth in degrees, 180 being south; ``None`` exactly when the tilt is 0.
    azimuth_angle_in_degrees: Optional[float]
    #: The shading reduction factor for external obstacles F_sh,ob of ISO 13790 11.4.4, dimensionless; 1 means none, 0
    #: that no sun reaches the surface. It acts on the sun only.
    external_shading_reduction_factor: float
    #: The share of the radiation to the sky that obstacles leave to a surface of this tilt, dimensionless; 1 means that
    #: nothing hides the sky, 0 that the surface sees none of it. It multiplies the form factor F_r of ISO 13790 11.4.6.
    sky_view_reduction_factor: float
    #: The solar absorptance α of the outer surface, dimensionless; ``None`` for the building's.
    solar_absorptance: Optional[float]

    #: The interval of every numeric field but the azimuth, which depends on the tilt, and the absorptance, which may
    #: be ``None``.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "area_in_m2": Ranges.NOT_NEGATIVE,
            "u_value_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
            "tilt_angle_in_degrees": Ranges.TILT_IN_DEGREES,
            "external_shading_reduction_factor": Ranges.UNIT_INTERVAL,
            "sky_view_reduction_factor": Ranges.UNIT_INTERVAL,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a field outside its range, an azimuth on a horizontal surface or none on a tilted one.

        Raises:
            TypeError: If a number is not an ``int`` or a ``float``, among them a tilted surface's azimuth of ``None``.
            ValueError: If a number is not finite or outside its range, or a horizontal surface states an azimuth.
        """
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)
        check_and_store_azimuth(self, "surface")
        if self.solar_absorptance is not None:
            check_and_store_as_float(self, "solar_absorptance", Ranges.UNIT_INTERVAL)


@dataclass(frozen=True)
class ElementOrigin:
    """Where the U-value and the adjustment factor of one element of a building came from.

    The values themselves are in the description; this record says how they got there. For example, the wall of a
    TABULA building with a configured U-value has the origin ``configured``, the fixed factor 1 and no factor from
    the row.
    """

    #: Where the U-value came from: ``configured``, the TABULA row's columns, or for a door
    #: the row does not state the estimate that replaced it.
    u_value_origin: str
    #: The element's fixed adjustment factor, the one used whenever the U-value is configured.
    fixed_adjustment_factor: float
    #: Whether the adjustment factor is the row's U-value-times-area-weighted
    #: ``b_Transmission`` factor rather than the fixed factor: true for floor, wall and roof
    #: with a U-value from TABULA.
    adjustment_factor_from_tabula_row: bool


@dataclass(frozen=True)
class ElementOrigins:
    """Where the values of the five envelope elements of a building came from, one :class:`ElementOrigin` for each."""

    floor: ElementOrigin
    wall: ElementOrigin
    roof: ElementOrigin
    window: ElementOrigin
    door: ElementOrigin


@checking_written_values
@dataclass_json(undefined=Undefined.RAISE)
@dataclass(frozen=True)
class BuildingDescription:
    """Every quantity the model parameters of a building need, in final form, with the source of the numbers.

    The model parameters (``BuildingModelParameters``) compute from it the element conductances U · A · b, the ventilation
    conductance 0.34 Wh/(m³K) · (use + infiltration air change rate) · air volume, the thermal-bridging conductance,
    the ISO 13790 network constants and the maximum heating demand. Terms: A_f is the conditioned floor area; C_m, A_m
    and A_tot are the thermal capacity, the effective mass area and the total internal surface area of ISO 13790.

    Example: the TABULA row ``DE.N.SFH.05.Gen.ReEx.001.002`` at 121.2 m² gives a description with five solar windows
    (south, east, north, west, horizontal), twelve sky-facing surfaces (four quarters each of the
    outer wall, the roof and the wall against an unheated space) and the source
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
    #: All planes of the wall and the roof, those without sun and sky included; the windows and the door are none of them.
    sky_facing_surfaces: Tuple[SkyFacingSurfaceDescription, ...]
    #: The air change rate of use, in 1/h.
    use_air_change_rate_per_hour: float
    #: The air change rate of infiltration, in 1/h.
    infiltration_air_change_rate_per_hour: float
    #: The conditioned air volume V, in m³.
    conditioned_air_volume_in_m3: float
    #: The thermal capacity C_m of the building's thermal mass, in J/K.
    thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: float
    #: The effective mass area A_m, in m²; at most A_tot, because the share A_m / A_tot of the gains goes to the
    #: thermal mass and the rest of them to the internal surfaces.
    effective_mass_area_in_m2: float
    #: The total internal surface area A_tot, in m².
    total_internal_surface_area_in_m2: float
    #: The number of apartments, an integer of at least one.
    number_of_apartments: int
    #: The thermal-bridging surcharge on every element's U-value, in W/(m²K); it enters the maximum demand only.
    thermal_bridging_surcharge_in_watt_per_m2_per_kelvin: float

    #: The interval of every plain numeric field; the apartment count is checked as an integer of its own.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "conditioned_floor_area_in_m2": Ranges.POSITIVE,
            "use_air_change_rate_per_hour": Ranges.NOT_NEGATIVE,
            "infiltration_air_change_rate_per_hour": Ranges.NOT_NEGATIVE,
            "conditioned_air_volume_in_m3": Ranges.POSITIVE,
            "thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin": Ranges.POSITIVE,
            "effective_mass_area_in_m2": Ranges.POSITIVE,
            "total_internal_surface_area_in_m2": Ranges.POSITIVE,
            "thermal_bridging_surcharge_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
        }
    )
    #: How many times the window element's area the solar windows may have together. The two come from different
    #: columns of a TABULA row and differ there by a factor of 2 at most (the Swedish rows), so only more than that is
    #: a mistake.
    MAXIMUM_SOLAR_WINDOW_AREA_PER_WINDOW_AREA: ClassVar[float] = 2.5
    #: How many times the area of the wall and the roof together the sky-facing surfaces may have. They are all parts of the
    #: wall and the roof, so in every TABULA row the factor is 1; a twentieth less or more leaves room for rounded areas.
    SKY_FACING_AREA_PER_WALL_AND_ROOF_AREA: ClassVar[Range] = Range(0.95, 1.05)
    #: How many times the conductance U · A of the wall and the roof together the sky-facing surfaces may have. In every
    #: TABULA row the factor is 1; a tenth less or more leaves room for rounded U-values.
    SKY_FACING_CONDUCTANCE_PER_WALL_AND_ROOF_CONDUCTANCE: ClassVar[Range] = Range(0.9, 1.1)
    #: The room heights an air volume per floor area can mean, in m: lower than 1.8 m nobody can stand in, and above 6 m
    #: is no home. Every TABULA row that states a room height states 2.5 m.
    ROOM_HEIGHTS_IN_M: ClassVar[Range] = Range(1.8, 6.0)
    #: The class each element field must hold: an opaque element carries an adjustment factor, a window or a door
    #: none.
    ELEMENT_CLASSES: ClassVar[Mapping[str, type]] = MappingProxyType(
        {
            "floor": OpaqueElementDescription,
            "wall": OpaqueElementDescription,
            "roof": OpaqueElementDescription,
            "window": ElementDescription,
            "door": ElementDescription,
        }
    )

    def __post_init__(self) -> None:
        """Refuse an empty source, a wrong element, window or surface, a number out of its range and A_m above A_tot.

        Raises:
            TypeError: If a field holds a value of the wrong type: the source not a string, an element not of its
                class, the solar windows not a tuple of :class:`WindowDescription`, the sky-facing surfaces not a tuple
                of :class:`SkyFacingSurfaceDescription`, a number not an ``int`` or a ``float``, the apartment count not
                an ``int``.
            ValueError: If the source is empty, a number is not finite or outside its range, or the effective mass
                area exceeds the total internal surface area.
        """
        owner = type(self).__name__
        require_a_text(owner, "source", self.source)
        if not self.source.strip():
            raise ValueError(f"{owner}.source must name where the numbers come from, not {self.source!r}")
        for field_name, element_class in self.ELEMENT_CLASSES.items():
            element = getattr(self, field_name)
            if not isinstance(element, element_class):
                raise TypeError(f"{owner}.{field_name} must be a {element_class.__name__}, not {element!r}")
        if not isinstance(self.solar_windows, tuple) or not all(isinstance(window, WindowDescription) for window in self.solar_windows):
            raise TypeError(f"{owner}.solar_windows must be a tuple of WindowDescription, not {self.solar_windows!r}")
        surfaces = self.sky_facing_surfaces
        if not isinstance(surfaces, tuple) or not all(isinstance(surface, SkyFacingSurfaceDescription) for surface in surfaces):
            raise TypeError(f"{owner}.sky_facing_surfaces must be a tuple of SkyFacingSurfaceDescription, not {surfaces!r}")
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)
        require_an_integer(owner, "number_of_apartments", self.number_of_apartments)
        if self.number_of_apartments < 1:
            raise ValueError(f"{owner}.number_of_apartments must be >= 1, not {self.number_of_apartments!r}")
        if self.use_air_change_rate_per_hour + self.infiltration_air_change_rate_per_hour <= 0:
            raise ValueError(
                f"{owner}.use_air_change_rate_per_hour and infiltration_air_change_rate_per_hour must not both be 0: "
                "the 5R1C network divides by the ventilation conductance"
            )
        if self.effective_mass_area_in_m2 > self.total_internal_surface_area_in_m2:
            raise ValueError(
                f"{owner}.effective_mass_area_in_m2 must be at most total_internal_surface_area_in_m2 "
                f"({self.total_internal_surface_area_in_m2!r}), not {self.effective_mass_area_in_m2!r}"
            )

    def refuse_contradictions(self, building: str) -> None:
        """Refuse a description two of whose values cannot both be true of one building.

        Each value alone passed its range before. The check is for a building whose author stated the description, so
        it refuses only what no house explains. For example, 303 m³ of air over 121.2 m² of floor are rooms of 2.5 m and
        pass, while 3030 m³ would be rooms of 25 m and are refused.

        A window element with an area but without any entry in ``solar_windows`` is refused, because the house would get no sun without
        a word. A house that really gets none states its windows with 0 m², as the Norwegian rows of TABULA do, which name no
        orientation.

        The sky-facing surfaces are all parts of the wall and the roof, so their areas add up to those of the two elements. A
        list that is too short is refused as well as one that is too long, because the house would lose sun and sky without
        a word. For example, 100 m² of roof alone beside 150 m² of wall is refused. A part that gets neither, such as a wall
        against a neighbouring house, is listed with the reduction factors 0.

        Args:
            building: The name of the building, for the message.

        Raises:
            ValueError: If solar windows have an area and the window element has none, the window element has an area
                and no solar window is stated, the solar windows are much larger than the window element
                (:attr:`MAXIMUM_SOLAR_WINDOW_AREA_PER_WINDOW_AREA`), the sky-facing surfaces have less or more area than the
                wall and the roof (:attr:`SKY_FACING_AREA_PER_WALL_AND_ROOF_AREA`) or less or more conductance
                (:attr:`SKY_FACING_CONDUCTANCE_PER_WALL_AND_ROOF_CONDUCTANCE`), or the air volume over the floor area
                is no room height (:attr:`ROOM_HEIGHTS_IN_M`). The message names both values.
        """
        start = f"The description of the building {building!r} contradicts itself:"
        window_area_in_m2 = self.window.area_in_m2
        solar_window_area_in_m2 = sum(window.area_in_m2 for window in self.solar_windows)
        if window_area_in_m2 > 0 and not self.solar_windows:
            raise ValueError(
                f"{start} window.area_in_m2 is {window_area_in_m2:g}, but solar_windows is empty, so no sun would reach the "
                "house. State the windows by orientation; windows that get no sun have 0 m2 there."
            )
        if solar_window_area_in_m2 > self.MAXIMUM_SOLAR_WINDOW_AREA_PER_WINDOW_AREA * window_area_in_m2:
            raise ValueError(
                f"{start} the areas of solar_windows add up to {solar_window_area_in_m2:g} m2, but window.area_in_m2 is "
                f"{window_area_in_m2:g}. Both state the windows of the same house, so the sum may be at most "
                f"{self.MAXIMUM_SOLAR_WINDOW_AREA_PER_WINDOW_AREA:g} times as large."
            )
        elements, surfaces = (self.wall, self.roof), self.sky_facing_surfaces
        element_area_in_m2 = sum(element.area_in_m2 for element in elements)
        surface_area_in_m2 = sum(surface.area_in_m2 for surface in surfaces)
        least, most = self.SKY_FACING_AREA_PER_WALL_AND_ROOF_AREA.minimum, self.SKY_FACING_AREA_PER_WALL_AND_ROOF_AREA.maximum
        if not least * element_area_in_m2 <= surface_area_in_m2 <= most * element_area_in_m2:
            raise ValueError(
                f"{start} the areas of sky_facing_surfaces add up to {surface_area_in_m2:g} m2, but those of wall and roof to "
                f"{element_area_in_m2:g} m2. The surfaces are all parts of the wall and the roof, so the sum must be {least:g} to "
                f"{most:g} times as large. A part without sun and sky, such as a wall against a neighbouring house, is listed with "
                "external_shading_reduction_factor 0 and sky_view_reduction_factor 0."
            )
        element_conductance_in_watt_per_kelvin = sum(element.area_in_m2 * element.u_value_in_watt_per_m2_per_kelvin for element in elements)
        surface_conductance_in_watt_per_kelvin = sum(surface.area_in_m2 * surface.u_value_in_watt_per_m2_per_kelvin for surface in surfaces)
        conductance_range = self.SKY_FACING_CONDUCTANCE_PER_WALL_AND_ROOF_CONDUCTANCE
        least, most = conductance_range.minimum, conductance_range.maximum
        if not least * element_conductance_in_watt_per_kelvin <= surface_conductance_in_watt_per_kelvin <= most * element_conductance_in_watt_per_kelvin:
            raise ValueError(
                f"{start} the conductances (area times U-value) of sky_facing_surfaces add up to {surface_conductance_in_watt_per_kelvin:g} W/K, but those "
                f"of wall and roof to {element_conductance_in_watt_per_kelvin:g} W/K. The surfaces are parts of the wall and the roof, so the sum must be "
                f"{least:g} to {most:g} times as large."
            )
        room_height_in_m = self.conditioned_air_volume_in_m3 / self.conditioned_floor_area_in_m2
        lowest_in_m, highest_in_m = self.ROOM_HEIGHTS_IN_M.minimum, self.ROOM_HEIGHTS_IN_M.maximum
        if not self.ROOM_HEIGHTS_IN_M.contains(room_height_in_m):
            raise ValueError(
                f"{start} conditioned_air_volume_in_m3 is {self.conditioned_air_volume_in_m3:g} and "
                f"conditioned_floor_area_in_m2 is {self.conditioned_floor_area_in_m2:g}, which would be rooms {room_height_in_m:.3g} m "
                f"high. Between {lowest_in_m:g} m and {highest_in_m:g} m are possible."
            )
