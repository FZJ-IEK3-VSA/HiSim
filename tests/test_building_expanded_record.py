"""Tests for ``building.expanded.yaml``: the building as the run computes with it.

The file is only worth having if it states exactly what the building holds, so the tests here
verify both the pure formatting/validation logic (number coercion, attribute checks, typology
mapping, strict direction/area pairing, explicit configured-field selection, multi-building and
zero-building documents, and atomic failure handling in ``write_records``) and field-by-field
agreement with ``BuildingInformation``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
import yaml

from hisim.component import ExpandedBuildingConfig, ExpandedBuildingElementValues, ExpandedBuildingInformation
from hisim.energy_system.building_record import BuildingRecordFormat, _building_type, _number, _read, building_record_text, expanded_building_block
from hisim.energy_system.executor import build_energy_system, write_records
from hisim.energy_system.metadata import RunMetadata
from tests.test_energy_system_record import Fixtures


@dataclass(frozen=True)
class StubElementValues:
    """Minimal envelope element values double implementing ``ExpandedBuildingElementValues``."""

    u_value_in_watt_per_m2_per_kelvin: float
    u_value_origin: str
    adjustment_factor: float


@dataclass
class StubBuildingInformation:
    """Minimal building information double implementing ``ExpandedBuildingInformation``."""

    floor_area_in_m2: float = 80.0
    facade_area_in_m2: float = 150.0
    roof_area_in_m2: float = 95.0
    window_area_in_m2: float = 24.0
    door_area_in_m2: float = 2.0
    scaled_conditioned_floor_area_in_m2: float = 121.2
    building_heat_capacity_class: str | None = "medium"
    number_of_apartments: float = 1
    windows_directions: tuple[str, ...] = ("South", "East", "North", "West", "Horizontal")
    scaled_window_areas_in_m2: list[float] = field(default_factory=lambda: [8.0, 4.0, 6.0, 5.0, 1.0])
    total_solar_energy_transmittance_for_perpedicular_radiation: float = 0.6
    reduction_factor_for_frame_area_fraction_of_window: float = 0.7
    reduction_factor_for_non_perpedicular_radiation: float = 0.9
    reduction_factor_for_external_vertical_shading: float = 0.9
    thermal_bridging_surcharge_in_watt_per_m2_per_kelvin: float = 0.1
    elements: dict[str, ExpandedBuildingElementValues] = field(
        default_factory=lambda: {
            "floor": StubElementValues(0.45, "TABULA", 0.5),
            "wall": StubElementValues(0.28, "configured", 1.0),
            "roof": StubElementValues(0.22, "TABULA", 1.0),
            "window": StubElementValues(1.30, "TABULA", 1.0),
            "door": StubElementValues(2.00, "TABULA", 1.0),
        }
    )

    def element_values(self) -> dict[str, ExpandedBuildingElementValues]:
        """Return the configured per-element thermal values."""
        return dict(self.elements)


@dataclass
class StubBuildingConfig:
    """Minimal building config double implementing ``ExpandedBuildingConfig``."""

    building_code: str | None = "DE.N.SFH.05.Gen.ReEx.001.002"
    building_heat_capacity_class: str | None = "medium"
    absolute_conditioned_floor_area_in_m2: float | None = None
    total_base_area_in_m2: float | None = None
    number_of_apartments: float | None = None
    max_thermal_building_demand_in_watt: float | None = None
    floor_u_value_in_watt_per_m2_per_kelvin: float | None = None
    floor_area_in_m2: float | None = None
    facade_u_value_in_watt_per_m2_per_kelvin: float | None = None
    facade_area_in_m2: float | None = None
    roof_u_value_in_watt_per_m2_per_kelvin: float | None = None
    roof_area_in_m2: float | None = None
    window_u_value_in_watt_per_m2_per_kelvin: float | None = None
    window_area_in_m2: float | None = None
    door_u_value_in_watt_per_m2_per_kelvin: float | None = None
    door_area_in_m2: float | None = None
    device_co2_footprint_in_kg: float | None = None
    investment_costs_in_euro: float | None = None
    lifetime_in_years: float | None = None
    maintenance_costs_in_euro_per_year: float | None = None
    subsidy_as_percentage_of_investment_costs: float | None = None


@dataclass(frozen=True)
class StubComponent:
    """Minimal component double exposing ``expanded_building_source``."""

    component_name: str
    source: tuple[ExpandedBuildingInformation, ExpandedBuildingConfig] | None = None

    def expanded_building_source(
        self,
    ) -> tuple[ExpandedBuildingInformation, ExpandedBuildingConfig] | None:
        """Return the building source pair, or ``None`` for non-building components."""
        return self.source


@dataclass(frozen=True)
class StubWrapper:
    """Minimal simulator wrapper holding one stub component."""

    my_component: StubComponent


@dataclass(frozen=True)
class StubSimulator:
    """Minimal simulator double exposing wrapped components."""

    wrapped_components: tuple[StubWrapper, ...]


@dataclass(frozen=True)
class StubBuiltSystem:
    """Minimal built-system double exposing a simulator."""

    simulator: StubSimulator
    rerun: bool = False


def _floats(value: object) -> list[int | float]:
    """Collect every non-boolean numeric value nested in a block so scalar types can be checked."""
    if isinstance(value, dict):
        return [number for item in value.values() for number in _floats(item)]
    if isinstance(value, list):
        return [number for item in value for number in _floats(item)]
    return [value] if isinstance(value, (int, float)) and not isinstance(value, bool) else []


def _building_config(code: str = "", **fields: object) -> object:
    """Build a real ``BuildingConfig`` for the default or a TABULA code with given overrides."""
    from hisim.components.building.config import BuildingConfig

    if code:
        config = BuildingConfig.for_tabula_code("Building", building_code=code)
    else:
        config = BuildingConfig.preset_german_single_family_home("Building")
    config.heating_reference_temperature_in_celsius = -7.0
    for key, value in fields.items():
        setattr(config, key, value)
    return config


def _case_config(case: str) -> object:
    """Return a fresh ``BuildingConfig`` for one named integration test case."""
    if case == "default":
        return _building_config()
    if case == "austrian":
        return _building_config(
            "AT.N.SFH.04.Gen.ReEx.001.001",
            absolute_conditioned_floor_area_in_m2=115.0,
            facade_u_value_in_watt_per_m2_per_kelvin=0.25,
        )
    if case == "floor_factor_half":
        return _building_config("AT.N.SFH.02.Gen.ReEx.001.001")
    if case == "multi_unit":
        return _building_config("DE.N.MFH.05.Gen.ReEx.001.001", number_of_apartments=4.0)
    raise ValueError(f"Unknown test case: {case!r}")


@pytest.mark.base
def test_format_constants_are_immutable() -> None:
    """Catches accidental mutable module-level mappings on ``BuildingRecordFormat``."""
    with pytest.raises(TypeError):
        BuildingRecordFormat.BUILDING_TYPES["NEW"] = "invalid"  # type: ignore[index]  # verifying runtime immutability
    with pytest.raises(TypeError):
        BuildingRecordFormat.ELEMENT_AREA_ATTRIBUTES["chimney"] = "chimney_area_in_m2"  # type: ignore[index]  # verifying runtime immutability
    with pytest.raises(TypeError):
        BuildingRecordFormat.GLAZING_ATTRIBUTES["extra"] = "extra_attr"  # type: ignore[index]  # verifying runtime immutability


@pytest.mark.base
@pytest.mark.parametrize(
    "bad_value",
    [None, float("nan"), math.inf, -math.inf, np.nan, np.inf, True, False, "12.5", object()],
)
def test_number_refuses_missing_boolean_non_numeric_and_non_finite_values(bad_value: object) -> None:
    """Catches ``_number`` accepting missing, boolean, non-numeric or non-finite values."""
    with pytest.raises(ValueError, match="Building 'HouseA': elements.wall.area_in_m2"):
        _number("HouseA", "elements.wall.area_in_m2", bad_value)


@pytest.mark.base
def test_number_casts_numpy_scalars_to_plain_python_numbers() -> None:
    """Catches numpy scalars leaking into YAML output instead of plain Python ``float``/``int``."""
    as_float = _number("HouseA", "area_in_m2", np.float64(12.5))
    as_int = _number("HouseA", "dwelling_units.value", np.float64(3.0), int)

    assert type(as_float) is float  # pylint: disable=unidiomatic-typecheck
    assert as_float == 12.5
    assert type(as_int) is int  # pylint: disable=unidiomatic-typecheck
    assert as_int == 3


@pytest.mark.base
def test_read_returns_existing_attribute_and_refuses_missing_one() -> None:
    """Catches ``_read`` silently falling back or omitting the building name on missing attributes."""
    info = StubBuildingInformation(floor_area_in_m2=77.5)

    assert _read("HouseA", info, "floor_area_in_m2") == 77.5
    with pytest.raises(ValueError, match="Building 'HouseA': BuildingInformation has no attribute 'nonexistent'"):
        _read("HouseA", info, "nonexistent")


@pytest.mark.base
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("DE.N.SFH.05.Gen.ReEx.001.002", "detached"),
        ("DE.N.TH.05.Gen.ReEx.001.001", "terraced"),
        ("DE.N.MFH.05.Gen.ReEx.001.001", "multi_family"),
        ("DE.N.AB.05.Gen.ReEx.001.001", "apartment_block"),
        ("AT.N.SFH-TH.01-02.Gen.SyAv.001.001", None),
        ("DE.N.MFH-AB.05.Gen.ReEx.001.001", None),
        ("DE.N", None),
        ("DE", None),
        ("", None),
        (None, None),
    ],
)
def test_building_type_maps_every_typology_and_handles_short_unlisted_or_none_codes(
    code: str | None, expected: str | None
) -> None:
    """Catches missing typology mappings or crashes on short, unlisted or ``None`` building codes."""
    assert _building_type(code) == expected


@pytest.mark.base
def test_expanded_building_block_handles_configured_apartments_heat_capacity_and_excludes_economics() -> None:
    """Catches ``configured_fields`` emitting economic fields or missing heat-capacity and apartment overrides."""
    info = StubBuildingInformation(
        building_heat_capacity_class="heavy",
        number_of_apartments=np.float64(6.0),  # type: ignore[arg-type]  # numpy scalar accepted at runtime
    )
    config = StubBuildingConfig(
        building_code="DE.N.MFH.05.Gen.ReEx.001.001",
        building_heat_capacity_class="heavy",
        number_of_apartments=6.0,
        facade_u_value_in_watt_per_m2_per_kelvin=0.28,
        investment_costs_in_euro=250000.0,
        lifetime_in_years=50.0,
        maintenance_costs_in_euro_per_year=1500.0,
        subsidy_as_percentage_of_investment_costs=0.15,
        device_co2_footprint_in_kg=40000.0,
    )

    block = expanded_building_block("MainHouse", info, config)

    assert block["building_type"] == "multi_family"
    assert block["heat_capacity_class"] == "heavy"
    assert block["dwelling_units"] == {"value": 6, "configured": True}
    assert type(block["dwelling_units"]["value"]) is int  # type: ignore[index]  # pylint: disable=unidiomatic-typecheck
    assert block["configured_fields"] == [
        "building_heat_capacity_class",
        "number_of_apartments",
        "facade_u_value_in_watt_per_m2_per_kelvin",
    ]


@pytest.mark.base
def test_expanded_building_block_preserves_none_heat_capacity_class_and_building_code() -> None:
    """Catches ``None`` heat capacity class being converted to the literal string ``'None'``."""
    info = StubBuildingInformation(building_heat_capacity_class=None)
    config = StubBuildingConfig(building_code=None, building_heat_capacity_class=None)

    block = expanded_building_block("ExplicitHouse", info, config)

    assert block["hisim_building_code"] is None
    assert block["building_type"] is None
    assert block["heat_capacity_class"] is None
    assert isinstance(block["configured_fields"], list)
    assert not block["configured_fields"]


@pytest.mark.base
@pytest.mark.parametrize("window_areas", [[8.0, 4.0, 6.0], [8.0, 4.0, 6.0, 5.0, 1.0, 2.0]])
def test_expanded_building_block_refuses_window_direction_length_mismatch(window_areas: list[float]) -> None:
    """Catches silent truncation or ignored entries when directions and window areas differ in length."""
    info = StubBuildingInformation(scaled_window_areas_in_m2=window_areas)
    config = StubBuildingConfig()

    with pytest.raises(ValueError):
        expanded_building_block("Building", info, config)


@pytest.mark.base
def test_building_record_text_handles_zero_buildings_and_writes_header_and_producer() -> None:
    """Catches missing header comment, producer or empty list when a system contains no Building."""
    built = StubBuiltSystem(
        simulator=StubSimulator(wrapped_components=(StubWrapper(StubComponent("Weather")),))
    )

    text = building_record_text(built)
    version = RunMetadata.hisim_version()

    assert text.startswith(f"# {BuildingRecordFormat.FILENAME} — Generated by HiSim {version} — do not hand-edit\n")
    parsed = yaml.safe_load(text)
    assert parsed == {
        "schema": BuildingRecordFormat.SCHEMA,
        "producer": f"HiSim {version}",
        "buildings": [],
    }


@pytest.mark.base
def test_building_record_text_lists_multiple_buildings_in_registration_order() -> None:
    """Catches multi-building systems dropping entries or reordering buildings."""
    info_a = StubBuildingInformation(scaled_conditioned_floor_area_in_m2=100.0)
    config_a = StubBuildingConfig(building_code="DE.N.SFH.05.Gen.ReEx.001.001")
    info_b = StubBuildingInformation(scaled_conditioned_floor_area_in_m2=240.0)
    config_b = StubBuildingConfig(building_code="DE.N.AB.05.Gen.ReEx.001.001")
    built = StubBuiltSystem(
        simulator=StubSimulator(
            wrapped_components=(
                StubWrapper(StubComponent("BuildingA", (info_a, config_a))),
                StubWrapper(StubComponent("Weather", None)),
                StubWrapper(StubComponent("BuildingB", (info_b, config_b))),
            )
        )
    )

    parsed = yaml.safe_load(building_record_text(built))

    assert [entry["name"] for entry in parsed["buildings"]] == ["BuildingA", "BuildingB"]
    assert [entry["building_type"] for entry in parsed["buildings"]] == ["detached", "apartment_block"]


@pytest.mark.base
def test_building_record_text_fails_loudly_when_any_building_is_invalid() -> None:
    """Catches invalid values in a second building being skipped instead of aborting."""
    valid_info = StubBuildingInformation()
    invalid_info = StubBuildingInformation(roof_area_in_m2=float("nan"))
    built = StubBuiltSystem(
        simulator=StubSimulator(
            wrapped_components=(
                StubWrapper(StubComponent("BuildingA", (valid_info, StubBuildingConfig()))),
                StubWrapper(StubComponent("BuildingB", (invalid_info, StubBuildingConfig()))),
            )
        )
    )

    with pytest.raises(ValueError, match="Building 'BuildingB': elements.roof.area_in_m2"):
        building_record_text(built)


@pytest.mark.base
def test_write_records_leaves_no_partial_building_file_when_building_record_fails(tmp_path: Path) -> None:
    """Catches ``write_records`` creating a 0-byte ``building.expanded.yaml`` when serialization raises."""
    invalid_info = StubBuildingInformation(scaled_conditioned_floor_area_in_m2=float("nan"))
    built = StubBuiltSystem(
        simulator=StubSimulator(
            wrapped_components=(StubWrapper(StubComponent("BrokenBuilding", (invalid_info, StubBuildingConfig()))),)
        )
    )
    record_dir = tmp_path / "record"

    with (
        mock.patch("hisim.energy_system.executor.realize", return_value=object()),
        pytest.raises(ValueError, match="BrokenBuilding"),
    ):
        write_records(built, str(record_dir))  # type: ignore[arg-type]  # stub satisfies write_records error path

    assert not (record_dir / BuildingRecordFormat.FILENAME).exists()


@pytest.mark.base
def test_write_records_does_not_truncate_existing_building_file_when_building_record_fails(tmp_path: Path) -> None:
    """Catches ``write_records`` truncating an existing ``building.expanded.yaml`` before serialization runs."""
    invalid_info = StubBuildingInformation(scaled_conditioned_floor_area_in_m2=float("nan"))
    built = StubBuiltSystem(
        simulator=StubSimulator(
            wrapped_components=(StubWrapper(StubComponent("BrokenBuilding", (invalid_info, StubBuildingConfig()))),)
        )
    )
    record_dir = tmp_path / "record"
    record_dir.mkdir()
    existing = record_dir / BuildingRecordFormat.FILENAME
    existing.write_text("previous-content\n", encoding="utf-8")

    with (
        mock.patch("hisim.energy_system.executor.realize", return_value=object()),
        pytest.raises(ValueError, match="BrokenBuilding"),
    ):
        write_records(built, str(record_dir))  # type: ignore[arg-type]  # stub satisfies write_records error path

    assert existing.read_text(encoding="utf-8") == "previous-content\n"


@pytest.mark.base
def test_expanded_building_block_refuses_missing_required_attributes() -> None:
    """Catches missing ``element_values``, ``windows_directions`` or ``scaled_window_areas_in_m2``."""
    config = StubBuildingConfig()

    with pytest.raises(ValueError, match="Building 'House': BuildingInformation has no attribute 'element_values'"):
        expanded_building_block("House", object(), config)  # type: ignore[arg-type]  # intentionally missing attribute

    class _NoDirections:
        def element_values(self) -> dict[str, ExpandedBuildingElementValues]:
            return StubBuildingInformation().element_values()

        floor_area_in_m2 = 80.0
        facade_area_in_m2 = 150.0
        roof_area_in_m2 = 95.0
        window_area_in_m2 = 24.0
        door_area_in_m2 = 2.0

    with pytest.raises(ValueError, match="Building 'House': BuildingInformation has no attribute 'windows_directions'"):
        expanded_building_block("House", _NoDirections(), config)  # type: ignore[arg-type]  # intentionally missing attribute


@pytest.mark.base
@pytest.mark.parametrize("case", ["default", "austrian", "floor_factor_half", "multi_unit"])
def test_the_block_states_the_attributes_of_building_information(case: str) -> None:
    """Catches a block that recomputes, rounds or reorders what ``BuildingInformation`` holds."""
    from hisim.components.building.config import BuildingConfig
    from hisim.components.building.information import BuildingInformation

    config = _case_config(case)
    assert isinstance(config, BuildingConfig)
    information = BuildingInformation(config=config)

    block = expanded_building_block("Building", information, config)

    assert block["name"] == "Building"
    assert block["hisim_building_code"] == config.building_code
    expected_type = "multi_family" if case == "multi_unit" else "detached"
    assert block["building_type"] == expected_type
    assert block["conditioned_floor_area_in_m2"] == information.scaled_conditioned_floor_area_in_m2
    assert block["gross_volume_in_m3"] is None
    assert block["heat_capacity_class"] == information.building_heat_capacity_class
    assert block["dwelling_units"] == {
        "value": information.number_of_apartments,
        "configured": config.number_of_apartments is not None,
    }
    elements = block["elements"]
    assert isinstance(elements, dict)
    assert list(elements) == ["floor", "wall", "roof", "window", "door"]
    for key, element in elements.items():
        values = information.element_values()[key]
        area_attribute = "facade_area_in_m2" if key == "wall" else f"{key}_area_in_m2"
        assert element == {
            "area_in_m2": getattr(information, area_attribute),
            "u_value_in_watt_per_m2_per_kelvin": values.u_value_in_watt_per_m2_per_kelvin,
            "u_value_origin": values.u_value_origin,
            "adjustment_factor": values.adjustment_factor,
        }
    windows_by_direction = block["windows_by_direction"]
    assert isinstance(windows_by_direction, dict)
    assert list(windows_by_direction) == [direction.lower() for direction in information.windows_directions]
    assert list(windows_by_direction.values()) == information.scaled_window_areas_in_m2
    assert block["glazing"] == {
        "g_value": information.total_solar_energy_transmittance_for_perpedicular_radiation,
        "frame_factor": information.reduction_factor_for_frame_area_fraction_of_window,
        "non_perpendicular_factor": information.reduction_factor_for_non_perpedicular_radiation,
        "external_shading_factor": information.reduction_factor_for_external_vertical_shading,
    }
    assert (
        block["thermal_bridging_surcharge_in_watt_per_m2_per_kelvin"]
        == information.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin
    )
    assert block["site"] == {"climate_region": None, "elevation_in_m": None}
    assert all(type(number) in (float, int) for number in _floats(block))
    dwelling_units = block["dwelling_units"]
    assert isinstance(dwelling_units, dict)
    assert type(dwelling_units["value"]) is int  # pylint: disable=unidiomatic-typecheck
    assert yaml.safe_load(yaml.safe_dump(block, sort_keys=False, allow_unicode=True)) == block


@pytest.mark.base
def test_the_block_names_what_the_config_set() -> None:
    """Catches ``configured_fields`` and origins missing a value the author configured."""
    from hisim.components.building.config import BuildingConfig
    from hisim.components.building.information import BuildingInformation

    default_cfg = _case_config("default")
    austrian_cfg = _case_config("austrian")
    half_cfg = _case_config("floor_factor_half")
    multi_cfg = _case_config("multi_unit")
    assert isinstance(default_cfg, BuildingConfig)
    assert isinstance(austrian_cfg, BuildingConfig)
    assert isinstance(half_cfg, BuildingConfig)
    assert isinstance(multi_cfg, BuildingConfig)

    default = expanded_building_block("Building", BuildingInformation(default_cfg), default_cfg)
    austrian = expanded_building_block("Building", BuildingInformation(austrian_cfg), austrian_cfg)
    half = expanded_building_block("Building", BuildingInformation(half_cfg), half_cfg)
    multi = expanded_building_block("Building", BuildingInformation(multi_cfg), multi_cfg)

    assert default["configured_fields"] == ["absolute_conditioned_floor_area_in_m2"]
    assert austrian["configured_fields"] == [
        "absolute_conditioned_floor_area_in_m2",
        "facade_u_value_in_watt_per_m2_per_kelvin",
    ]
    assert austrian["conditioned_floor_area_in_m2"] == 115.0
    austrian_elements = austrian["elements"]
    assert isinstance(austrian_elements, dict)
    assert austrian_elements["wall"]["u_value_in_watt_per_m2_per_kelvin"] == 0.25
    assert austrian_elements["wall"]["u_value_origin"] == "configured"
    assert isinstance(half["configured_fields"], list)
    assert not half["configured_fields"]
    half_elements = half["elements"]
    assert isinstance(half_elements, dict)
    assert half_elements["floor"]["adjustment_factor"] == 0.5
    default_units = default["dwelling_units"]
    multi_units = multi["dwelling_units"]
    assert isinstance(default_units, dict)
    assert isinstance(multi_units, dict)
    assert not default_units["configured"]
    assert multi_units["configured"]


@pytest.mark.base
def test_a_code_of_an_unlisted_typology_gets_no_building_type() -> None:
    """Catches an unlisted typology refusing the block, which would stop a run HiSim can compute."""
    from hisim.components.building.config import BuildingConfig
    from hisim.components.building.information import BuildingInformation

    config = _building_config("AT.N.SFH-TH.01-02.Gen.SyAv.001.001")
    assert isinstance(config, BuildingConfig)

    block = expanded_building_block("Building", BuildingInformation(config), config)

    assert block["building_type"] is None
    assert block["hisim_building_code"] == "AT.N.SFH-TH.01-02.Gen.SyAv.001.001"


@pytest.mark.base
def test_write_records_writes_the_expanded_building(tmp_path: Path) -> None:
    """Catches ``write_records`` not writing the file, or writing a building other than the built one."""
    # The fixture is a pinned record; without its metadata block it builds as an authored file.
    source = yaml.safe_load(Fixtures.GOLDEN.read_text(encoding="utf-8"))
    del source["metadata"]
    authored = tmp_path / "uc1.energy_system.yaml"
    authored.write_text(yaml.safe_dump(source, sort_keys=False, allow_unicode=True), encoding="utf-8")
    built = build_energy_system(authored, Fixtures.parameters(tmp_path), simulation_parameters_path=Fixtures.PARAMETERS)

    write_records(built, str(tmp_path / "record"))

    path = tmp_path / "record" / BuildingRecordFormat.FILENAME
    assert path.is_file()
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert written["schema"] == BuildingRecordFormat.SCHEMA
    expected = []
    for wrapped in built.simulator.wrapped_components:
        building_source = wrapped.my_component.expanded_building_source()
        if building_source is not None:
            expected.append(
                expanded_building_block(wrapped.my_component.component_name, building_source[0], building_source[1])
            )
    assert written["buildings"] == expected
