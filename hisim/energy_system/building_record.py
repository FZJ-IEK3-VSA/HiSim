"""The building as the run computes with it: ``building.expanded.yaml``, written beside the record.

The realized record states a Building's configuration only; the envelope the run actually computes
with — every area, U-value and adjustment factor, and where each U-value came from — lives on the
constructed building's envelope information. A downstream tool that needs exactly that building
would otherwise have to rebuild it, and would get a different one the moment its rebuild drifted
from HiSim's. So HiSim writes it out itself.

Every number is read off the building information as it is: nothing is averaged, scaled, rounded
or re-derived, and a value is only cast to a plain Python number so that no pandas or numpy scalar
reaches the YAML. A missing or non-finite value is refused rather than written.

This module only builds the text and depends only on the component base protocols, never on
``hisim.components``; :func:`~hisim.energy_system.executor.write_records` writes the file.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final, Protocol, SupportsFloat, overload

import yaml

from hisim.component import ExpandedBuildingConfig, ExpandedBuildingInformation
from hisim.energy_system.metadata import RunMetadata


class ExpandedComponentProtocol(Protocol):
    """Component interface read by :func:`building_record_text`."""

    @property
    def component_name(self) -> str:
        """Return the registered component's instance name."""
        ...

    def expanded_building_source(self) -> tuple[ExpandedBuildingInformation, ExpandedBuildingConfig] | None:
        """Return the expanded building information and configuration of a Building, or ``None``."""
        ...


class WrappedComponentProtocol(Protocol):
    """Wrapper holding one registered component in a simulator."""

    @property
    def my_component(self) -> ExpandedComponentProtocol:
        """Return the wrapped component."""
        ...


class SimulatorProtocol(Protocol):
    """Simulator interface exposing its registered component wrappers."""

    @property
    def wrapped_components(self) -> Sequence[WrappedComponentProtocol]:
        """Return the wrapped components in registration order."""
        ...


class BuiltSystemProtocol(Protocol):
    """Built energy system interface read by :func:`building_record_text`."""

    @property
    def simulator(self) -> SimulatorProtocol:
        """Return the simulator holding the built components."""
        ...


class BuildingRecordFormat:
    """Immutable constants defining the ``building.expanded.yaml`` schema and attribute mappings."""

    #: The file the expanded buildings are written to, beside ``realized.energy_system.yaml``.
    FILENAME: Final[str] = "building.expanded.yaml"

    #: The format of the file, so a reader can refuse one it does not understand.
    SCHEMA: Final[str] = "building-expanded/1"

    #: Default TABULA thermal-mass class on ``BuildingConfig``; other non-``None`` values count as configured.
    DEFAULT_HEAT_CAPACITY_CLASS: Final[str] = "medium"

    #: The typology segment of a TABULA code -> the building type the file states. A code whose segment
    #: is not listed (``SFH-TH``, ``MFH-AB``, the district and national-variant typologies) still runs
    #: and gets ``building_type: null``; refusing it is the reader's decision.
    BUILDING_TYPES: Final[Mapping[str, str]] = MappingProxyType(
        {
            "SFH": "detached",
            "TH": "terraced",
            "MFH": "multi_family",
            "AB": "apartment_block",
        }
    )

    #: File key of each envelope element -> the building information attribute holding its area, in m².
    ELEMENT_AREA_ATTRIBUTES: Final[Mapping[str, str]] = MappingProxyType(
        {
            "floor": "floor_area_in_m2",
            "wall": "facade_area_in_m2",
            "roof": "roof_area_in_m2",
            "window": "window_area_in_m2",
            "door": "door_area_in_m2",
        }
    )

    #: File key of each glazing parameter -> the building information attribute holding it.
    GLAZING_ATTRIBUTES: Final[Mapping[str, str]] = MappingProxyType(
        {
            "g_value": "total_solar_energy_transmittance_for_perpedicular_radiation",
            "frame_factor": "reduction_factor_for_frame_area_fraction_of_window",
            "non_perpendicular_factor": "reduction_factor_for_non_perpedicular_radiation",
            "external_shading_factor": "reduction_factor_for_external_vertical_shading",
        }
    )

    #: Optional ``BuildingConfig`` override fields that replace a TABULA-derived building quantity.
    #: Listed explicitly so unrelated economic or identification fields are never emitted as overrides.
    CONFIGURED_ENVELOPE_FIELDS: Final[tuple[str, ...]] = (
        "absolute_conditioned_floor_area_in_m2",
        "total_base_area_in_m2",
        "number_of_apartments",
        "max_thermal_building_demand_in_watt",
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


@overload
def _number(name: str, field_name: str, value: object) -> float: ...


@overload
def _number(name: str, field_name: str, value: object, cast: type[int]) -> int: ...


@overload
def _number(name: str, field_name: str, value: object, cast: type[float]) -> float: ...


def _number(name: str, field_name: str, value: object, cast: type[int | float] = float) -> int | float:
    """Cast one value read off a building to a plain Python number, refusing invalid values.

    Rejects ``None``, booleans, non-numeric objects, ``NaN`` and infinities so no pandas or numpy
    scalar or non-finite value reaches ``building.expanded.yaml``.

    Args:
        name: The Building component's name, for the error message.
        field_name: The field of the file the value goes to, for the error message.
        value: The value as the building holds it.
        cast: ``float`` or ``int``.

    Returns:
        The value as a plain Python ``float`` or ``int``.

    Raises:
        ValueError: When the value is missing, boolean, non-numeric or not finite.
    """
    if value is None or isinstance(value, bool) or not isinstance(value, SupportsFloat):
        raise ValueError(f"Building '{name}': {field_name} is {value!r}, not a finite number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"Building '{name}': {field_name} is {value!r}, not a finite number.")
    return cast(numeric)


def _building_type(building_code: str | None) -> str | None:
    """Return the building type of a TABULA code's typology segment, or ``None`` when absent or unlisted.

    Args:
        building_code: Dot-separated TABULA building code, or ``None``.

    Returns:
        The mapped building type string, or ``None`` when ``building_code`` is ``None``, has fewer
        than three segments, or names an unlisted typology.
    """
    if building_code is None:
        return None
    segments = building_code.split(".")
    return BuildingRecordFormat.BUILDING_TYPES.get(segments[2]) if len(segments) > 2 else None


def _read(name: str, building_information: object, attribute: str) -> object:
    """Read one attribute off a building information object, refusing a missing one with the building's name.

    Args:
        name: The Building component's name, for the error message.
        building_information: The building information object to inspect.
        attribute: Attribute name to read.

    Returns:
        The attribute value.

    Raises:
        ValueError: When ``building_information`` has no such attribute.
    """
    if not hasattr(building_information, attribute):
        raise ValueError(f"Building '{name}': BuildingInformation has no attribute '{attribute}'.")
    return getattr(building_information, attribute)


def _configured_fields(building_config: ExpandedBuildingConfig) -> list[str]:
    """Return the building envelope and thermal-mass override field names explicitly set on a configuration.

    Inspects only :attr:`BuildingRecordFormat.CONFIGURED_ENVELOPE_FIELDS` and non-default
    ``building_heat_capacity_class`` so unrelated economic or identification fields are excluded.

    Args:
        building_config: The Building's configuration.

    Returns:
        Field names set on the configuration, in canonical order.
    """
    configured: list[str] = []
    heat_capacity = building_config.building_heat_capacity_class
    if heat_capacity is not None and heat_capacity != BuildingRecordFormat.DEFAULT_HEAT_CAPACITY_CLASS:
        configured.append("building_heat_capacity_class")
    for field_name in BuildingRecordFormat.CONFIGURED_ENVELOPE_FIELDS:
        if getattr(building_config, field_name, None) is not None:
            configured.append(field_name)
    return configured


def expanded_building_block(
    name: str,
    building_information: ExpandedBuildingInformation,
    building_config: ExpandedBuildingConfig,
) -> dict[str, object]:
    """Build the YAML mapping entry for one Building in ``building.expanded.yaml``.

    Pure: reads the building information and configuration without recomputing or mutating state.

    Args:
        name: The Building component's name in the record.
        building_information: The building envelope information the run computes with.
        building_config: The Building's configuration.

    Returns:
        The entry dictionary, in the file's key order.

    Raises:
        ValueError: When a required attribute is missing, a numeric value is not finite, or
            window directions and per-direction window areas differ in length.
    """
    code = building_config.building_code
    if not hasattr(building_information, "element_values"):
        raise ValueError(f"Building '{name}': BuildingInformation has no attribute 'element_values'.")
    element_values = building_information.element_values()
    elements: dict[str, dict[str, object]] = {}
    for key, area_attribute in BuildingRecordFormat.ELEMENT_AREA_ATTRIBUTES.items():
        values = element_values[key]
        area = _read(name, building_information, area_attribute)
        elements[key] = {
            "area_in_m2": _number(name, f"elements.{key}.area_in_m2", area),
            "u_value_in_watt_per_m2_per_kelvin": _number(
                name,
                f"elements.{key}.u_value_in_watt_per_m2_per_kelvin",
                values.u_value_in_watt_per_m2_per_kelvin,
            ),
            "u_value_origin": str(values.u_value_origin),
            "adjustment_factor": _number(name, f"elements.{key}.adjustment_factor", values.adjustment_factor),
        }
    if not hasattr(building_information, "windows_directions"):
        raise ValueError(f"Building '{name}': BuildingInformation has no attribute 'windows_directions'.")
    if not hasattr(building_information, "scaled_window_areas_in_m2"):
        raise ValueError(f"Building '{name}': BuildingInformation has no attribute 'scaled_window_areas_in_m2'.")
    window_directions = building_information.windows_directions
    window_areas = building_information.scaled_window_areas_in_m2
    raw_heat_capacity = _read(name, building_information, "building_heat_capacity_class")
    heat_capacity_class = None if raw_heat_capacity is None else str(raw_heat_capacity)
    return {
        "name": name,
        "hisim_building_code": code,
        "building_type": _building_type(code),
        "conditioned_floor_area_in_m2": _number(
            name,
            "conditioned_floor_area_in_m2",
            _read(name, building_information, "scaled_conditioned_floor_area_in_m2"),
        ),
        "gross_volume_in_m3": None,
        "heat_capacity_class": heat_capacity_class,
        "dwelling_units": {
            "value": _number(
                name, "dwelling_units.value", _read(name, building_information, "number_of_apartments"), int
            ),
            "configured": building_config.number_of_apartments is not None,
        },
        "elements": elements,
        "windows_by_direction": {
            direction.lower(): _number(name, f"windows_by_direction.{direction.lower()}", area)
            for direction, area in zip(window_directions, window_areas, strict=True)
        },
        "glazing": {
            key: _number(name, f"glazing.{key}", _read(name, building_information, attribute))
            for key, attribute in BuildingRecordFormat.GLAZING_ATTRIBUTES.items()
        },
        "thermal_bridging_surcharge_in_watt_per_m2_per_kelvin": _number(
            name,
            "thermal_bridging_surcharge_in_watt_per_m2_per_kelvin",
            _read(name, building_information, "thermal_bridging_surcharge_in_watt_per_m2_per_kelvin"),
        ),
        "site": {"climate_region": None, "elevation_in_m": None},
        "configured_fields": _configured_fields(building_config),
    }


def building_record_text(built: BuiltSystemProtocol) -> str:
    """Return the YAML text of ``building.expanded.yaml`` with one entry per Building of the built system.

    Every entry is built before the text is serialized, so a building that cannot be stated yields
    no partial file. A system without a Building still gets the text, with an empty entries list.

    Args:
        built: The finished built energy system.

    Returns:
        The file's text, header comment included.

    Raises:
        ValueError: When a Building cannot be stated completely.
    """
    buildings: list[dict[str, object]] = []
    for wrapped in built.simulator.wrapped_components:
        source = wrapped.my_component.expanded_building_source()
        if source is not None:
            building_information, building_config = source
            buildings.append(
                expanded_building_block(
                    wrapped.my_component.component_name,
                    building_information,
                    building_config,
                )
            )
    version = RunMetadata.hisim_version()
    document = {
        "schema": BuildingRecordFormat.SCHEMA,
        "producer": f"HiSim {version}",
        "buildings": buildings,
    }
    body: str = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
    return f"# {BuildingRecordFormat.FILENAME} — Generated by HiSim {version} — do not hand-edit\n" + body
