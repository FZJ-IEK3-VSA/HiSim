"""The building description refuses every wrong value by field name and value, and reads back what it writes.

Each rule of the description classes has its own test: a number must be an ``int`` or a ``float`` (a ``bool`` is
refused), finite and in its range; the source must name something; every element must be of its exact class; the solar
windows must be a tuple of windows and the sky-facing surfaces a tuple of surfaces; the apartment count must be an
integer of at least one; the effective mass area must not exceed the total internal surface area; the azimuth of a window
or a sky-facing surface must be ``None`` exactly when it is horizontal; a surface's solar absorptance is ``None`` or in
[0, 1]. A dictionary with a key the classes do not know is refused, at the top level and inside a nested element, window
or surface. Reading from a dictionary converts nothing: a written value that is not of the kind its field holds is
refused by the path to it, and so is a missing field. The module of the description classes imports no other module of
HiSim. The tables of the classes cannot be changed, and an opaque element is no kind of window or door element.
"""

import ast
import dataclasses
import inspect
import math
from typing import Any, Mapping, Optional

import pytest
from dataclasses_json.undefined import UndefinedParameterError

from hisim.components.building import (
    BuildingDescription,
    ElementDescription,
    OpaqueElementDescription,
    SkyFacingSurfaceDescription,
    WindowDescription,
    description as description_module,
)
from hisim.components.building.description import (
    ElementOrigin,
    Range,
    Ranges,
    check_and_store_azimuth,
    checking_written_values,
    refuse_written_values_of_the_wrong_type,
    require_a_number,
    require_a_number_in_range,
    require_a_number_or_none,
    require_a_text,
    require_an_integer,
)

#: A south window of 6.3 m² with the optics of the default German single-family home.
SOUTH_WINDOW = WindowDescription(
    area_in_m2=6.3,
    tilt_angle_in_degrees=90.0,
    azimuth_angle_in_degrees=180.0,
    frame_area_fraction_reduction_factor=0.3,
    glass_solar_transmittance=0.6,
    nonperpendicular_reduction_factor=0.9,
    external_shading_vertical_reduction_factor=0.6,
)

#: The south quarter of the walls of the default German single-family home, with the building's absorptance.
SOUTH_WALL = SkyFacingSurfaceDescription(
    area_in_m2=35.3,
    u_value_in_watt_per_m2_per_kelvin=0.234,
    tilt_angle_in_degrees=90.0,
    azimuth_angle_in_degrees=180.0,
    external_shading_reduction_factor=0.6,
    solar_absorptance=None,
)

#: A valid description of a small house, each test changes one field of it.
VALID_DESCRIPTION = BuildingDescription(
    source="test house",
    conditioned_floor_area_in_m2=100.0,
    floor=OpaqueElementDescription(area_in_m2=80.0, u_value_in_watt_per_m2_per_kelvin=0.5, adjustment_factor=0.5),
    wall=OpaqueElementDescription(area_in_m2=150.0, u_value_in_watt_per_m2_per_kelvin=0.3, adjustment_factor=1.0),
    roof=OpaqueElementDescription(area_in_m2=90.0, u_value_in_watt_per_m2_per_kelvin=0.2, adjustment_factor=1.0),
    window=ElementDescription(area_in_m2=20.0, u_value_in_watt_per_m2_per_kelvin=1.3),
    door=ElementDescription(area_in_m2=2.0, u_value_in_watt_per_m2_per_kelvin=1.8),
    solar_windows=(SOUTH_WINDOW,),
    sky_facing_surfaces=(SOUTH_WALL,),
    use_air_change_rate_per_hour=0.4,
    infiltration_air_change_rate_per_hour=0.1,
    conditioned_air_volume_in_m3=250.0,
    thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=1.65e7,
    effective_mass_area_in_m2=250.0,
    total_internal_surface_area_in_m2=450.0,
    number_of_apartments=1,
    thermal_bridging_surcharge_in_watt_per_m2_per_kelvin=0.1,
)


@pytest.mark.base
@pytest.mark.parametrize(
    ("allowed", "inside", "outside", "text"),
    [
        (Ranges.NOT_NEGATIVE, [0.0, 1e9], [-1e-9], ">= 0"),
        (Ranges.POSITIVE, [1e-9], [0.0, -1.0], "> 0"),
        (Ranges.UNIT_INTERVAL, [0.0, 1.0], [-1e-9, 1.000001], "in [0, 1]"),
        (Ranges.TILT_IN_DEGREES, [0.0, 90.0], [-1.0, 90.1], "in [0, 90]"),
        (Ranges.AZIMUTH_IN_DEGREES, [0.0, 359.9], [360.0, -0.1], "in [0, 360)"),
        (Range(0.0, 1.0, includes_minimum=False), [0.5, 1.0], [0.0], "in (0, 1]"),
    ],
)
def test_a_range_contains_its_inside_and_names_itself(allowed: Range, inside: list, outside: list, text: str) -> None:
    """Fails if a range accepts a value outside it, refuses one inside it, or names itself wrongly."""
    assert all(allowed.contains(value) for value in inside)
    assert not any(allowed.contains(value) for value in outside)
    assert str(allowed) == text


@pytest.mark.base
@pytest.mark.parametrize("value", [0, 2, 0.0, 2.5])
def test_a_number_in_range_passes(value: float) -> None:
    """Fails if an ``int`` or a ``float`` in its range is refused."""
    require_a_number_in_range("Owner", "field", value, Ranges.NOT_NEGATIVE)


@pytest.mark.base
@pytest.mark.parametrize("value", [True, False, "1", None, [1.0]])
def test_what_is_no_number_is_refused(value: Any) -> None:
    """Fails if a bool, a text, ``None`` or a list passes as a number."""
    with pytest.raises(TypeError, match=r"Owner\.field must be a number"):
        require_a_number_in_range("Owner", "field", value, Ranges.NOT_NEGATIVE)


@pytest.mark.base
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_a_number_that_is_not_finite_is_refused(value: float) -> None:
    """Fails if NaN or an infinity passes, which no range comparison would catch for NaN."""
    with pytest.raises(ValueError, match=r"Owner\.field must be a finite number"):
        require_a_number_in_range("Owner", "field", value, Ranges.NOT_NEGATIVE)


@pytest.mark.base
def test_a_refusal_names_field_range_and_value() -> None:
    """Fails if the refusal of a number out of range does not say which field, which range and which value."""
    with pytest.raises(ValueError, match=r"^Owner\.field must be >= 0, not -1\.0$"):
        require_a_number_in_range("Owner", "field", -1.0, Ranges.NOT_NEGATIVE)


@pytest.mark.base
@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("conditioned_floor_area_in_m2", 0.0),
        ("use_air_change_rate_per_hour", -0.1),
        ("infiltration_air_change_rate_per_hour", -0.1),
        ("conditioned_air_volume_in_m3", 0.0),
        ("thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin", 0.0),
        ("effective_mass_area_in_m2", 0.0),
        ("total_internal_surface_area_in_m2", 0.0),
        ("thermal_bridging_surcharge_in_watt_per_m2_per_kelvin", -0.1),
    ],
)
def test_a_description_number_outside_its_range_is_refused(field_name: str, value: Any) -> None:
    """Fails if a number of the description outside its range passes."""
    with pytest.raises(ValueError, match=rf"BuildingDescription\.{field_name} must be"):
        dataclasses.replace(VALID_DESCRIPTION, **{field_name: value})


@pytest.mark.base
@pytest.mark.parametrize(("value", "error"), [(True, TypeError), ("100", TypeError), (None, TypeError), (math.nan, ValueError), (math.inf, ValueError)])
def test_a_description_number_of_the_wrong_kind_is_refused(value: Any, error: type) -> None:
    """Fails if a bool, a text, ``None``, NaN or an infinity passes as the floor area."""
    with pytest.raises(error, match=r"BuildingDescription\.conditioned_floor_area_in_m2 must be"):
        dataclasses.replace(VALID_DESCRIPTION, conditioned_floor_area_in_m2=value)


@pytest.mark.base
@pytest.mark.parametrize("source", ["", "   "])
def test_an_empty_source_is_refused(source: str) -> None:
    """Fails if a description that names no origin of its numbers passes."""
    with pytest.raises(ValueError, match=r"BuildingDescription\.source must name where the numbers come from"):
        dataclasses.replace(VALID_DESCRIPTION, source=source)


@pytest.mark.base
def test_a_source_that_is_no_text_is_refused() -> None:
    """Fails if ``None`` passes as the source."""
    with pytest.raises(TypeError, match=r"BuildingDescription\.source must be a text"):
        dataclasses.replace(VALID_DESCRIPTION, source=None)  # type: ignore[arg-type]  # the wrong type is the case under test


@pytest.mark.base
@pytest.mark.parametrize(
    ("field_name", "element"),
    [
        ("floor", VALID_DESCRIPTION.window),
        ("wall", None),
        ("window", VALID_DESCRIPTION.roof),
        ("door", {"area_in_m2": 2.0, "u_value_in_watt_per_m2_per_kelvin": 1.8}),
    ],
)
def test_an_element_of_the_wrong_class_is_refused(field_name: str, element: Any) -> None:
    """Fails if an opaque element lacks its adjustment factor, a window or door carries one, or an element is no element."""
    with pytest.raises(TypeError, match=rf"BuildingDescription\.{field_name} must be a"):
        dataclasses.replace(VALID_DESCRIPTION, **{field_name: element})


@pytest.mark.base
@pytest.mark.parametrize("solar_windows", [[SOUTH_WINDOW], (SOUTH_WINDOW, VALID_DESCRIPTION.window), (dataclasses.asdict(SOUTH_WINDOW),)])
def test_solar_windows_that_are_not_a_tuple_of_windows_are_refused(solar_windows: Any) -> None:
    """Fails if a list, an element or a dictionary passes as the solar windows."""
    with pytest.raises(TypeError, match=r"BuildingDescription\.solar_windows must be a tuple of WindowDescription"):
        dataclasses.replace(VALID_DESCRIPTION, solar_windows=solar_windows)


@pytest.mark.base
def test_a_description_without_solar_windows_is_accepted() -> None:
    """Fails if a building with no window receiving solar gains is refused."""
    assert not dataclasses.replace(VALID_DESCRIPTION, solar_windows=()).solar_windows


@pytest.mark.base
@pytest.mark.parametrize("surfaces", [[SOUTH_WALL], (SOUTH_WALL, SOUTH_WINDOW), (dataclasses.asdict(SOUTH_WALL),)])
def test_sky_facing_surfaces_that_are_not_a_tuple_of_surfaces_are_refused(surfaces: Any) -> None:
    """Fails if a list, a window or a dictionary passes as the sky-facing surfaces."""
    with pytest.raises(TypeError, match=r"BuildingDescription\.sky_facing_surfaces must be a tuple of SkyFacingSurfaceDescription"):
        dataclasses.replace(VALID_DESCRIPTION, sky_facing_surfaces=surfaces)


@pytest.mark.base
def test_a_description_without_sky_facing_surfaces_is_accepted() -> None:
    """Fails if a building with no opaque surface facing the sky is refused (D4 of the opaque-solar spec)."""
    assert not dataclasses.replace(VALID_DESCRIPTION, sky_facing_surfaces=()).sky_facing_surfaces


@pytest.mark.base
@pytest.mark.parametrize(("value", "error"), [(1.0, TypeError), (True, TypeError), (0, ValueError), (-1, ValueError)])
def test_an_apartment_count_that_is_no_integer_of_at_least_one_is_refused(value: Any, error: type) -> None:
    """Fails if a float, a bool, zero or a negative count passes as the apartment count."""
    with pytest.raises(error, match=r"BuildingDescription\.number_of_apartments must be"):
        dataclasses.replace(VALID_DESCRIPTION, number_of_apartments=value)


@pytest.mark.base
@pytest.mark.parametrize(
    ("element", "field_name", "value"),
    [
        (VALID_DESCRIPTION.window, "area_in_m2", -1.0),
        (VALID_DESCRIPTION.window, "u_value_in_watt_per_m2_per_kelvin", -0.1),
        (VALID_DESCRIPTION.floor, "adjustment_factor", 1.1),
        (VALID_DESCRIPTION.floor, "adjustment_factor", -0.1),
    ],
)
def test_an_element_number_outside_its_range_is_refused(element: Any, field_name: str, value: float) -> None:
    """Fails if a negative area or U-value, or an adjustment factor outside [0, 1], passes."""
    with pytest.raises(ValueError, match=rf"{type(element).__name__}\.{field_name} must be"):
        dataclasses.replace(element, **{field_name: value})


@pytest.mark.base
def test_an_element_with_zero_area_and_zero_u_value_is_accepted() -> None:
    """Fails if a doorless building or the U-value 0 the TABULA catalogue states is refused."""
    assert ElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.0).area_in_m2 == 0.0


@pytest.mark.base
@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("area_in_m2", -1.0),
        ("tilt_angle_in_degrees", 90.5),
        ("tilt_angle_in_degrees", -1.0),
        ("azimuth_angle_in_degrees", 360.0),
        ("azimuth_angle_in_degrees", -1.0),
        ("frame_area_fraction_reduction_factor", 1.5),
        ("glass_solar_transmittance", -0.1),
        ("nonperpendicular_reduction_factor", 1.1),
        ("external_shading_vertical_reduction_factor", -0.1),
    ],
)
def test_a_window_number_outside_its_range_is_refused(field_name: str, value: float) -> None:
    """Fails if a window number outside its range passes."""
    with pytest.raises(ValueError, match=rf"WindowDescription\.{field_name} must be"):
        dataclasses.replace(SOUTH_WINDOW, **{field_name: value})


@pytest.mark.base
def test_a_horizontal_window_has_no_azimuth() -> None:
    """Fails if a horizontal window is refused without an azimuth, or accepted with one."""
    horizontal = dataclasses.replace(SOUTH_WINDOW, tilt_angle_in_degrees=0.0, azimuth_angle_in_degrees=None)
    assert horizontal.azimuth_angle_in_degrees is None
    with pytest.raises(ValueError, match=r"WindowDescription\.azimuth_angle_in_degrees must be None for a horizontal window"):
        dataclasses.replace(SOUTH_WINDOW, tilt_angle_in_degrees=0.0, azimuth_angle_in_degrees=180.0)


@pytest.mark.base
def test_a_tilted_window_needs_an_azimuth() -> None:
    """Fails if a tilted window passes without an azimuth."""
    with pytest.raises(TypeError, match=r"WindowDescription\.azimuth_angle_in_degrees must be a number, not None"):
        dataclasses.replace(SOUTH_WINDOW, azimuth_angle_in_degrees=None)


@dataclasses.dataclass(frozen=True)
class Owner:
    """A plane with the two fields the azimuth's check reads."""

    #: The tilt against the horizontal, in degrees.
    tilt_angle_in_degrees: float
    #: The azimuth as a test states it.
    azimuth_angle_in_degrees: Any


@pytest.mark.base
@pytest.mark.parametrize(("tilt", "azimuth"), [(0.0, None), (0, None), (45.0, 0.0), (90.0, 359.9), (1e-9, 180)])
def test_an_azimuth_stated_exactly_when_tilted_passes(tilt: float, azimuth: Any) -> None:
    """Fails if a horizontal plane without an azimuth, or a tilted one with an azimuth in range, is refused or not stored as a float."""
    owner = Owner(tilt, azimuth)
    check_and_store_azimuth(owner, "plane")
    assert owner.azimuth_angle_in_degrees == azimuth
    assert azimuth is None or isinstance(owner.azimuth_angle_in_degrees, float)


@pytest.mark.base
@pytest.mark.parametrize(
    ("tilt", "azimuth", "error", "text"),
    [
        (0.0, 180.0, ValueError, r"^Owner\.azimuth_angle_in_degrees must be None for a horizontal plane \(tilt 0\), not 180\.0$"),
        (90.0, None, TypeError, r"^Owner\.azimuth_angle_in_degrees must be a number, not None"),
        (90.0, 360.0, ValueError, r"^Owner\.azimuth_angle_in_degrees must be in \[0, 360\), not 360\.0$"),
        (90.0, math.nan, ValueError, r"^Owner\.azimuth_angle_in_degrees must be a finite number"),
    ],
)
def test_an_azimuth_on_a_horizontal_plane_or_none_on_a_tilted_one_is_refused(tilt: float, azimuth: Any, error: type, text: str) -> None:
    """Fails if a horizontal plane passes with an azimuth, or a tilted one without a finite azimuth in [0, 360)."""
    with pytest.raises(error, match=text):
        check_and_store_azimuth(Owner(tilt, azimuth), "plane")


@pytest.mark.base
@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("area_in_m2", -1.0),
        ("u_value_in_watt_per_m2_per_kelvin", -0.1),
        ("tilt_angle_in_degrees", 90.5),
        ("tilt_angle_in_degrees", -1.0),
        ("azimuth_angle_in_degrees", 360.0),
        ("azimuth_angle_in_degrees", -1.0),
        ("external_shading_reduction_factor", 1.1),
        ("external_shading_reduction_factor", -0.1),
        ("solar_absorptance", 1.1),
        ("solar_absorptance", -0.1),
        ("solar_absorptance", math.nan),
    ],
)
def test_a_surface_number_outside_its_range_is_refused(field_name: str, value: float) -> None:
    """Fails if a number of a sky-facing surface outside its range, or a solar absorptance outside [0, 1], passes."""
    with pytest.raises(ValueError, match=rf"SkyFacingSurfaceDescription\.{field_name} must be"):
        dataclasses.replace(SOUTH_WALL, **{field_name: value})


@pytest.mark.base
@pytest.mark.parametrize("value", [True, "0.6"])
def test_a_surface_absorptance_that_is_no_number_is_refused(value: Any) -> None:
    """Fails if a bool or a text passes as a surface's solar absorptance, which only ``None`` may replace."""
    with pytest.raises(TypeError, match=r"SkyFacingSurfaceDescription\.solar_absorptance must be a number"):
        dataclasses.replace(SOUTH_WALL, solar_absorptance=value)


@pytest.mark.base
@pytest.mark.parametrize("absorptance", [None, 0.0, 0.9, 1])
def test_a_surface_states_its_absorptance_or_none(absorptance: Any) -> None:
    """Fails if a surface is refused with no absorptance of its own or with one in [0, 1] (D13)."""
    assert dataclasses.replace(SOUTH_WALL, solar_absorptance=absorptance).solar_absorptance == absorptance


@pytest.mark.base
def test_a_horizontal_surface_has_no_azimuth_and_a_tilted_one_needs_one() -> None:
    """Fails if a flat roof is refused without an azimuth or accepted with one, or a wall passes without one."""
    flat_roof = dataclasses.replace(SOUTH_WALL, tilt_angle_in_degrees=0.0, azimuth_angle_in_degrees=None)
    assert flat_roof.azimuth_angle_in_degrees is None
    with pytest.raises(ValueError, match=r"SkyFacingSurfaceDescription\.azimuth_angle_in_degrees must be None for a horizontal surface"):
        dataclasses.replace(SOUTH_WALL, tilt_angle_in_degrees=0.0)
    with pytest.raises(TypeError, match=r"SkyFacingSurfaceDescription\.azimuth_angle_in_degrees must be a number, not None"):
        dataclasses.replace(SOUTH_WALL, azimuth_angle_in_degrees=None)


@pytest.mark.base
@pytest.mark.parametrize("surface", [SOUTH_WALL, dataclasses.replace(SOUTH_WALL, solar_absorptance=0.9)])
def test_a_surface_reads_back_what_it_writes(surface: SkyFacingSurfaceDescription) -> None:
    """Fails if ``to_dict`` and ``from_dict`` lose a value of a surface, its absorptance of ``None`` included."""
    assert SkyFacingSurfaceDescription.from_dict(surface.to_dict()) == surface  # type: ignore[attr-defined]


@pytest.mark.base
def test_a_surface_refuses_an_unknown_key() -> None:
    """Fails if a misspelt key of a surface is dropped silently."""
    raw = SOUTH_WALL.to_dict()  # type: ignore[attr-defined]
    raw["absorptance"] = 0.9
    with pytest.raises(UndefinedParameterError, match="absorptance"):
        SkyFacingSurfaceDescription.from_dict(raw)  # type: ignore[attr-defined]


@pytest.mark.base
def test_a_description_reads_back_what_it_writes() -> None:
    """Fails if ``to_dict`` and ``from_dict`` lose a value, a tuple of windows or surfaces or an element's class."""
    read_back = BuildingDescription.from_dict(VALID_DESCRIPTION.to_dict())  # type: ignore[attr-defined]  # dataclass_json adds this method, mypy does not see it
    assert read_back == VALID_DESCRIPTION
    assert isinstance(read_back.solar_windows, tuple)
    assert isinstance(read_back.sky_facing_surfaces, tuple)
    assert isinstance(read_back.floor, OpaqueElementDescription)


@pytest.mark.base
@pytest.mark.parametrize("path", [(), ("floor",), ("door",), ("solar_windows", 0), ("sky_facing_surfaces", 0)])
def test_an_unknown_key_is_refused_at_every_level(path: tuple) -> None:
    """Fails if a misspelt key is dropped silently, at the top level or inside an element, a window or a surface."""
    raw = VALID_DESCRIPTION.to_dict()  # type: ignore[attr-defined]  # dataclass_json adds this method, mypy does not see it
    target = raw
    for key in path:
        target = target[key]
    target["unknown_key"] = 1.0
    with pytest.raises(UndefinedParameterError, match="unknown_key"):
        BuildingDescription.from_dict(raw)  # type: ignore[attr-defined]  # dataclass_json adds this method, mypy does not see it


@pytest.mark.base
def test_a_value_read_from_a_dictionary_is_checked() -> None:
    """Fails if ``from_dict`` builds a description around a value its ranges refuse."""
    raw = VALID_DESCRIPTION.to_dict()  # type: ignore[attr-defined]  # dataclass_json adds this method, mypy does not see it
    raw["wall"]["adjustment_factor"] = 2.0
    with pytest.raises(ValueError, match=r"OpaqueElementDescription\.adjustment_factor must be in \[0, 1\], not 2\.0"):
        BuildingDescription.from_dict(raw)  # type: ignore[attr-defined]  # dataclass_json adds this method, mypy does not see it


def written_description() -> Any:
    """Return the valid description as the dictionary a file would state, fresh for every test to change."""
    return VALID_DESCRIPTION.to_dict()  # type: ignore[attr-defined]  # dataclass_json adds to_dict, mypy does not see it


def read(description_class: Any, written: Any) -> Any:
    """Read a dictionary through the class's ``from_dict``, which ``dataclass_json`` adds and mypy does not see."""
    return description_class.from_dict(written)


def written_with(path: tuple, value: Any) -> Any:
    """Return the valid description's dictionary with the value at one path replaced, for example ``("floor", "area_in_m2")``."""
    written = written_description()
    target = written
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return written


@pytest.mark.base
@pytest.mark.parametrize("value", [0, 2, -3.5, 1e9])
def test_a_finite_number_of_any_size_passes(value: float) -> None:
    """Fails if an ``int`` or a ``float`` is refused for its size, which only a range may do."""
    require_a_number("Owner", "field", value)
    require_a_number_or_none("Owner", "field", value)


@pytest.mark.base
@pytest.mark.parametrize(("value", "error"), [(True, TypeError), ("1", TypeError), (None, TypeError), (math.nan, ValueError), (math.inf, ValueError)])
def test_what_is_no_finite_number_is_refused_whatever_the_range(value: Any, error: type) -> None:
    """Fails if a bool, a text, ``None``, NaN or an infinity passes as a number."""
    with pytest.raises(error, match=r"Owner\.field must be a"):
        require_a_number("Owner", "field", value)


@pytest.mark.base
def test_a_field_that_may_be_left_open_accepts_none_and_no_text() -> None:
    """Fails if ``None`` is refused where a number may be left open, or a text or a bool passes there."""
    require_a_number_or_none("Owner", "field", None)
    for value in ("180", True):
        with pytest.raises(TypeError, match=r"Owner\.field must be a number"):
            require_a_number_or_none("Owner", "field", value)


@pytest.mark.base
@pytest.mark.parametrize("value", [1.5, 2.0, "2", True, None])
def test_what_is_no_integer_is_refused(value: Any) -> None:
    """Fails if a float (also a whole one), a text, a bool or ``None`` passes as an integer."""
    require_an_integer("Owner", "field", 2)
    with pytest.raises(TypeError, match=r"Owner\.field must be an integer"):
        require_an_integer("Owner", "field", value)


@pytest.mark.base
@pytest.mark.parametrize("value", [123, None, 1.0, True])
def test_what_is_no_text_is_refused(value: Any) -> None:
    """Fails if a number, ``None`` or a bool passes as a text."""
    require_a_text("Owner", "field", "a text")
    with pytest.raises(TypeError, match=r"Owner\.field must be a text"):
        require_a_text("Owner", "field", value)


@pytest.mark.base
@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("number_of_apartments",), 1.5, r"BuildingDescription\.number_of_apartments must be an integer, not 1\.5 of type float"),
        (("number_of_apartments",), 2.0, r"BuildingDescription\.number_of_apartments must be an integer, not 2\.0 of type float"),
        (("number_of_apartments",), "2", r"BuildingDescription\.number_of_apartments must be an integer, not '2' of type str"),
        (("number_of_apartments",), True, r"BuildingDescription\.number_of_apartments must be an integer, not True of type bool"),
        (("conditioned_floor_area_in_m2",), True, r"BuildingDescription\.conditioned_floor_area_in_m2 must be a number, not True of type bool"),
        (("conditioned_floor_area_in_m2",), "100.0", r"BuildingDescription\.conditioned_floor_area_in_m2 must be a number, not '100\.0' of type str"),
        (("conditioned_floor_area_in_m2",), "AUTO", r"BuildingDescription\.conditioned_floor_area_in_m2 must be a number, not 'AUTO' of type str"),
        (("conditioned_floor_area_in_m2",), None, r"BuildingDescription\.conditioned_floor_area_in_m2 must be a number, not None of type NoneType"),
        (("source",), 123, r"BuildingDescription\.source must be a text, not 123 of type int"),
        (("source",), None, r"BuildingDescription\.source must be a text, not None of type NoneType"),
        (("floor", "area_in_m2"), "100", r"BuildingDescription\.floor\.area_in_m2 must be a number, not '100' of type str"),
        (("wall", "adjustment_factor"), True, r"BuildingDescription\.wall\.adjustment_factor must be a number, not True of type bool"),
        (("door", "u_value_in_watt_per_m2_per_kelvin"), None, r"BuildingDescription\.door\.u_value_in_watt_per_m2_per_kelvin must be a number, not None"),
        (("solar_windows", 0, "area_in_m2"), "6.3", r"BuildingDescription\.solar_windows\[0\]\.area_in_m2 must be a number, not '6\.3' of type str"),
        (("solar_windows", 0, "azimuth_angle_in_degrees"), True, r"BuildingDescription\.solar_windows\[0\]\.azimuth_angle_in_degrees must be a number, not True"),
        (("roof",), 90.0, r"BuildingDescription\.roof must be a mapping with the fields of OpaqueElementDescription, not 90\.0 of type float"),
        (("window",), None, r"BuildingDescription\.window must be a mapping with the fields of ElementDescription, not None"),
        (("solar_windows",), {}, r"BuildingDescription\.solar_windows must be a list, not \{\} of type dict"),
        (("solar_windows",), "none", r"BuildingDescription\.solar_windows must be a list, not 'none' of type str"),
        (("solar_windows", 0), 6.3, r"BuildingDescription\.solar_windows\[0\] must be a mapping with the fields of WindowDescription, not 6\.3"),
    ],
)
def test_a_written_value_of_the_wrong_kind_is_refused_and_not_converted(path: tuple, value: Any, message: str) -> None:
    """Fails if ``from_dict`` converts a written value to the field's type: 1.5 apartments to 1, ``True`` to 1.0, a text to a number."""
    with pytest.raises(TypeError, match=message):
        read(BuildingDescription, written_with(path, value))


@pytest.mark.base
@pytest.mark.parametrize("value", [math.nan, math.inf])
def test_a_written_number_that_is_not_finite_is_refused_by_its_path(value: float) -> None:
    """Fails if a written NaN or infinity passes, or its refusal does not name the element it stands in."""
    with pytest.raises(ValueError, match=r"BuildingDescription\.roof\.area_in_m2 must be a finite number"):
        read(BuildingDescription, written_with(("roof", "area_in_m2"), value))


@pytest.mark.base
@pytest.mark.parametrize(
    ("path", "message"),
    [
        (("roof",), r"^BuildingDescription must state roof$"),
        (("source",), r"^BuildingDescription must state source$"),
        (("floor", "area_in_m2"), r"^BuildingDescription\.floor must state area_in_m2$"),
        (("solar_windows", 0, "glass_solar_transmittance"), r"^BuildingDescription\.solar_windows\[0\] must state glass_solar_transmittance$"),
    ],
)
def test_a_missing_field_is_refused_by_name(path: tuple, message: str) -> None:
    """Fails if a dictionary that lacks a field is read, or the refusal does not say which field where."""
    written = written_description()
    target = written
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    with pytest.raises(ValueError, match=message):
        read(BuildingDescription, written)


@pytest.mark.base
def test_every_missing_field_is_named_at_once() -> None:
    """Fails if only the first of several missing fields is reported."""
    written = written_description()
    del written["source"]
    del written["door"]
    with pytest.raises(ValueError, match=r"^BuildingDescription must state source, door$"):
        read(BuildingDescription, written)


@pytest.mark.base
def test_a_written_integer_is_read_as_the_float_it_is() -> None:
    """Fails if an ``int`` where a float belongs is refused, as YAML writes ``100`` for 100.0, or changes the description."""
    written = written_with(("conditioned_floor_area_in_m2",), 100)
    written["wall"]["area_in_m2"] = 150
    written["solar_windows"][0]["azimuth_angle_in_degrees"] = 180
    read_back = read(BuildingDescription, written)
    assert read_back == VALID_DESCRIPTION
    assert isinstance(read_back.conditioned_floor_area_in_m2, float)
    assert isinstance(read_back.wall.area_in_m2, float)
    assert isinstance(read_back.solar_windows[0].azimuth_angle_in_degrees, float)


@pytest.mark.base
def test_a_written_horizontal_window_states_no_azimuth() -> None:
    """Fails if ``null`` is refused as the azimuth of a written horizontal window, the one field that may be left open."""
    written = written_with(("solar_windows", 0, "tilt_angle_in_degrees"), 0.0)
    written["solar_windows"][0]["azimuth_angle_in_degrees"] = None
    assert read(BuildingDescription, written).solar_windows[0].azimuth_angle_in_degrees is None


@pytest.mark.base
@pytest.mark.parametrize(
    ("description_class", "written", "message"),
    [
        (ElementDescription, {"area_in_m2": True, "u_value_in_watt_per_m2_per_kelvin": 1.8}, r"ElementDescription\.area_in_m2 must be a number"),
        (
            OpaqueElementDescription,
            {"area_in_m2": 80.0, "u_value_in_watt_per_m2_per_kelvin": 0.5, "adjustment_factor": "0.5"},
            r"OpaqueElementDescription\.adjustment_factor must be a number",
        ),
        (WindowDescription, {**dataclasses.asdict(SOUTH_WINDOW), "tilt_angle_in_degrees": "90"}, r"WindowDescription\.tilt_angle_in_degrees must be a number"),
        (WindowDescription, [6.3, 90.0], r"WindowDescription must be a mapping with the fields of WindowDescription"),
    ],
)
def test_every_description_class_checks_what_it_reads(description_class: type, written: Any, message: str) -> None:
    """Fails if an element or a window read on its own converts a written value, which the building's check would not see."""
    with pytest.raises(TypeError, match=message):
        read(description_class, written)


@pytest.mark.base
def test_a_field_annotation_without_a_check_is_refused() -> None:
    """Fails if a field of a kind the check knows no rule for is read unchecked, as a later field of a new type would be."""

    @dataclasses.dataclass(frozen=True)
    class WithAnOptionalText:
        """A class with a field kind no description has."""

        note: Optional[str]

    with pytest.raises(NotImplementedError, match=r"WithAnOptionalText\.note has the annotation"):
        refuse_written_values_of_the_wrong_type(WithAnOptionalText, {"note": "a text"}, "WithAnOptionalText")


@pytest.mark.base
def test_the_decorator_puts_the_check_in_front_of_the_class_own_reader() -> None:
    """Fails if the decorated ``from_dict`` skips the check, or no longer returns what the class's own reader builds."""

    @checking_written_values
    @dataclasses.dataclass(frozen=True)
    class Length:
        """A class with a reader that would convert, as the one ``dataclass_json`` adds does."""

        length_in_m: float

        @classmethod
        def from_dict(cls, written: Any, *, infer_missing: bool = False) -> "Length":
            """Convert whatever is written, to show that the check runs before."""
            del infer_missing
            return cls(float(written["length_in_m"]))

    assert read(Length, {"length_in_m": 2}) == Length(2.0)
    with pytest.raises(TypeError, match=r"Length\.length_in_m must be a number, not '2' of type str"):
        read(Length, {"length_in_m": "2"})


@pytest.mark.base
def test_an_effective_mass_area_above_the_total_internal_surface_area_is_refused() -> None:
    """Fails if A_m above A_tot passes, as two swapped areas would: the gains' share for the internal surfaces would be negative."""
    with pytest.raises(
        ValueError, match=r"^BuildingDescription\.effective_mass_area_in_m2 must be at most total_internal_surface_area_in_m2 \(250\.0\), not 450\.0$"
    ):
        dataclasses.replace(VALID_DESCRIPTION, effective_mass_area_in_m2=450.0, total_internal_surface_area_in_m2=250.0)


@pytest.mark.base
def test_an_effective_mass_area_equal_to_the_total_internal_surface_area_is_accepted() -> None:
    """Fails if the limit itself is refused: the rule is at most, not less than."""
    equal = dataclasses.replace(VALID_DESCRIPTION, effective_mass_area_in_m2=450.0)
    assert equal.effective_mass_area_in_m2 == equal.total_internal_surface_area_in_m2


@pytest.mark.base
def test_a_written_effective_mass_area_above_the_total_internal_surface_area_is_refused() -> None:
    """Fails if the rule holds for a description built in Python and not for one read from a dictionary."""
    with pytest.raises(ValueError, match=r"BuildingDescription\.effective_mass_area_in_m2 must be at most"):
        read(BuildingDescription, written_with(("effective_mass_area_in_m2",), 900.0))


@pytest.mark.base
def test_the_description_module_imports_no_other_module_of_hisim() -> None:
    """Fails if ``description.py`` imports a HiSim module, also inside a function or for type checking only.

    Every other module of the building package imports the description classes; an import back would close a circle.
    """
    tree = ast.parse(inspect.getsource(description_module))
    imported = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
    imported += [node.module or "." for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert not [name for name in imported if name.startswith(("hisim", "."))]


@pytest.mark.base
@pytest.mark.parametrize(
    "table",
    [ElementDescription.RANGES, OpaqueElementDescription.RANGES, WindowDescription.RANGES, BuildingDescription.RANGES, BuildingDescription.ELEMENT_CLASSES],
)
def test_the_tables_of_the_description_classes_cannot_be_changed(table: Mapping) -> None:
    """Fails if a range or an element class can be replaced at run time, which would change the checks of every building."""
    with pytest.raises(TypeError):
        table["area_in_m2"] = Ranges.POSITIVE  # type: ignore[index]  # the refused assignment is the case under test


@pytest.mark.base
def test_an_opaque_element_is_no_kind_of_window_or_door_element() -> None:
    """Fails if one element class inherits from the other, so that a floor would pass where a window belongs."""
    assert not isinstance(VALID_DESCRIPTION.floor, ElementDescription)
    assert not isinstance(VALID_DESCRIPTION.window, OpaqueElementDescription)
    assert set(OpaqueElementDescription.RANGES) == set(ElementDescription.RANGES) | {"adjustment_factor"}


@pytest.mark.base
def test_an_element_origin_cannot_be_changed_after_it_is_recorded() -> None:
    """Fails if the record of where an element's values came from can be rewritten."""
    origin = ElementOrigin(u_value_origin="configured", fixed_adjustment_factor=1.0, adjustment_factor_from_tabula_row=False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        origin.u_value_origin = "U_Actual_Wall_1"  # type: ignore[misc]  # the refused assignment is the case under test


@pytest.mark.base
def test_a_number_given_as_an_integer_is_stored_as_a_float() -> None:
    """A record writes 1 and 1.0 differently, so a kept integer would make the record of a run differ from the one of its repetition."""
    element = OpaqueElementDescription(area_in_m2=100, u_value_in_watt_per_m2_per_kelvin=1, adjustment_factor=1)
    window = WindowDescription(
        area_in_m2=10,
        tilt_angle_in_degrees=90,
        azimuth_angle_in_degrees=180,
        frame_area_fraction_reduction_factor=0,
        glass_solar_transmittance=1,
        nonperpendicular_reduction_factor=1,
        external_shading_vertical_reduction_factor=1,
    )

    assert {type(value) for description in (element, window) for value in vars(description).values()} == {float}
