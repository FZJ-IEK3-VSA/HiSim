"""Tests for the exported JSON Schema: that it is valid, current, and says what it should.

The schema is the only part of this format that runs outside HiSim — an editor loads it and
decides on its own what to underline — so the tests have to check it as a document rather than as
code: it must satisfy its own dialect's meta-schema, it must accept a file the executor accepts,
and it must reject in place each of the mistakes the executor rejects with a message. The last
one is checked class by class over every converted class rather than on one example, because a
schema generated per class can be right for the class the author of the generator had in mind
and wrong for the next one.

Two further promises are pinned here. The committed file is regenerated and compared, so a
conversion that adds a preset cannot land without the schema that offers it. And the three
normative mockups are validated as a set: the minimal one passes completely, while the two large
ones fail only on entries whose classes are not converted yet — the same gap the class-bound
validator pins, seen from the other side.
"""

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Sequence, Tuple, cast

import jsonschema
import pytest
import yaml
from dataclasses_json import LetterCase, config as dataclasses_json_config, dataclass_json

from hisim.components.building import Building
from hisim.components.generic_car import CarConfig
from hisim.config import ComponentID, ConfigBase
from hisim.energy_system import EnergySystemEmitter, load_energy_system
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.imports_model import ImportEntry, InstallationYearBounds
from hisim.energy_system.schema_classes import ComponentClassScan, JsonTypes
from hisim.energy_system.schema_export import build_schema, default_schema_path, schema_is_current
from tests.test_energy_system_classes import ExpectedFailures
from tests.test_energy_system_loader import Mockups


class Documents:
    """Builds the smallest energy-system document that can carry one entry under test.

    A schema test is only about one key at a time, so every fixture here is the same two-line
    document with a single component in it. Building them from one place keeps a test's body down
    to the key it is actually about.
    """

    #: Name every one-entry document gives its component.
    ENTRY_NAME: ClassVar[str] = "under_test"

    @classmethod
    def with_entry(cls, entry: Dict[str, Any]) -> Dict[str, Any]:
        """Wraps one component entry in a complete, otherwise valid document.

        Args:
            entry: The entry's body, class path included.

        Returns:
            The document as plain data.
        """
        return {
            "schema_version": 6,
            "name": "one entry under test",
            "setup_kind": "demo",
            "components": {cls.ENTRY_NAME: entry},
        }


#: The property schemas that remain empty in the committed export, keyed by property name with
#: ``(occurrence_count, reason)``. None remain today; adding one requires pinning both its count
#: and why the export cannot model it.
OPEN_PROPERTIES: Dict[str, Tuple[int, str]] = {}


@dataclass_json
@dataclass(frozen=True)
class _NestedWindow:
    """A nested dataclass with one mandatory field, one default, one optional and one non-init."""

    area_in_m2: float
    tilt_angle_in_degrees: int = 90
    azimuth_angle_in_degrees: Optional[int] = None
    computed_flag: bool = field(init=False, default=False)


@dataclass_json(letter_case=LetterCase.CAMEL)
@dataclass(frozen=True)
class _RenamedNested:
    """A nested dataclass whose wire keys combine a class letter case and a field_name override."""

    first_value: str
    import_key: str = field(metadata=dataclasses_json_config(field_name="import"))


@dataclass_json
@dataclass(frozen=True)
class _SelfReferencingNode:
    """A dataclass referring to itself both directly and inside a list."""

    label: str
    child: Optional["_SelfReferencingNode"] = None
    children: List["_SelfReferencingNode"] = field(default_factory=list)


@dataclass_json
@dataclass(frozen=True)
class _MutualA:
    """First dataclass of a mutually recursive pair."""

    name: str
    partner: Optional["_MutualB"] = None


@dataclass_json
@dataclass(frozen=True)
class _MutualB:
    """Second dataclass of a mutually recursive pair."""

    value: int
    back: Optional[_MutualA] = None


@dataclass_json
@dataclass
class _NestedSchemaConfig(ConfigBase):
    """A configuration carrying nested dataclasses, collections and recursive references."""

    component_id: ComponentID
    window: Optional[_NestedWindow] = None
    windows: Optional[List[_NestedWindow]] = None
    window_sequence: Sequence[_NestedWindow] = ()
    window_tuple: Tuple[_NestedWindow, ...] = ()
    windows_by_facade: Dict[str, _NestedWindow] = field(default_factory=dict)
    renamed: Optional[_RenamedNested] = None
    numbers: List[float] = field(default_factory=list)
    untyped_items: List[Any] = field(default_factory=list)
    bare_list: list = field(default_factory=list)
    self_tree: Optional[_SelfReferencingNode] = None
    mutual_tree: Optional[_MutualA] = None

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_energy_system_schema._NestedSchemaComponent"


class _NestedSchemaComponent:
    """A component-shaped holder of the nested configuration, built by the schema generator."""

    def __init__(self, config: _NestedSchemaConfig) -> None:
        """Keeps the configuration so the class-bound pairing can find it."""
        self.config = config


class Twins:
    """Locates the committed energy-system documents the schema is checked against.

    A recorded twin is the file a setup records as its declarative form. It names a packaged class
    by its package path (``hisim.components.building.Building``), and the schema also keeps the
    defining-module spelling (``hisim.components.building.building.Building``) that files written
    before the package-path rule carry. The schema has to check an entry under either spelling
    equally strictly.
    """

    #: The directory of the committed documents, found from this file so that the tests do not
    #: depend on the directory pytest is started from.
    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent.parent / "energy_systems"

    #: A recorded twin whose building entry carries a sparse ``config`` block.
    WITH_BUILDING_CONFIG: ClassVar[Path] = DIRECTORY / "household_gas_solar_thermal.energy_system.yaml"

    #: A composed file whose expanded car charge controller carries a nested ``JsonReference``.
    WITH_CAR_CHARGING_STATION: ClassVar[Path] = (
        DIRECTORY / "household_heatpump_car_building_sizer.composed.energy_system.yaml"
    )

    #: The class path a run's record writes for the building: its package path.
    BUILDING_CLASS_PATH: ClassVar[str] = ComponentClassScan.path_of(Building)

    @classmethod
    def all_paths(cls) -> List[Path]:
        """Returns every committed energy-system document, sorted by file name.

        These are the hand-written reference file, the recorded twins, and their grouped and
        composed forms. The list feeds a parametrized test, and an empty parameter list would make
        pytest skip that test instead of failing it, so finding no document is an error here.

        Returns:
            The paths of the ``*.energy_system.yaml`` files in the directory.

        Raises:
            FileNotFoundError: If the directory holds no such file.
        """
        paths = sorted(cls.DIRECTORY.glob("*.energy_system.yaml"))
        if not paths:
            raise FileNotFoundError(f"No *.energy_system.yaml file in {cls.DIRECTORY}.")
        return paths

    @classmethod
    def load(cls, path: Path) -> Dict[str, Any]:
        """Reads one committed document as plain data.

        Args:
            path: The document's file, as ``all_paths`` or ``WITH_BUILDING_CONFIG`` give it.

        Returns:
            The document.
        """
        return cast(Dict[str, Any], yaml.safe_load(path.read_text(encoding="utf-8")))

    @classmethod
    def load_expanded(cls, path: Path) -> Dict[str, Any]:
        """Reads one composed document, expands its imports, and returns the flat schema-v3 mapping.

        Args:
            path: The composed energy-system file.

        Returns:
            The expanded flat document as plain data.
        """
        expanded, _ = expand_imports(load_energy_system(path), AssemblyResolver.default())
        return EnergySystemEmitter.to_document(expanded)


@pytest.fixture(name="schema", scope="module")
def fixture_schema() -> Dict[str, Any]:
    """Loads the committed schema once for the whole module."""
    return cast(Dict[str, Any], yaml.safe_load(default_schema_path().read_text(encoding="utf-8")))


@pytest.fixture(name="validator", scope="module")
def fixture_validator(schema: Dict[str, Any]) -> Any:
    """Builds one validator over the committed schema for the whole module."""
    return jsonschema.Draft202012Validator(schema)


@pytest.fixture(name="converted", scope="module")
def fixture_converted() -> Tuple[Tuple[str, Dict[str, Any]], ...]:
    """Returns each converted component class as its path and its own conditional branch."""
    classes = ComponentClassScan.collect()
    branches = build_schema(classes)["$defs"]["entry"]["allOf"]
    return tuple(
        (ComponentClassScan.path_of(component), branch["then"]["properties"])
        for component, branch in zip(classes, branches, strict=True)
    )


def errors_of(validator: Any, document: Dict[str, Any]) -> List[Any]:
    """Returns every validation error of one document, deepest path first.

    Args:
        validator: The validator to run.
        document: The document to check.

    Returns:
        The errors, ordered by their path so a test can name the entry each one is about.
    """
    return sorted(validator.iter_errors(document), key=lambda error: list(error.absolute_path))


def open_property_names(node: Any, path: str = "") -> Dict[str, List[str]]:
    """Collects every property whose schema is empty, with the paths at which it occurs.

    Args:
        node: A JSON Schema document or a nested node of one.
        path: The dotted traversal path used to record where an occurrence sits.

    Returns:
        Property name to the traversal paths where its schema is empty.
    """
    found: Dict[str, List[str]] = {}
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, schema in properties.items():
                if schema == {}:
                    found.setdefault(name, []).append(f"{path}/properties/{name}")
        for key, value in node.items():
            for name, paths in open_property_names(value, f"{path}/{key}").items():
                found.setdefault(name, []).extend(paths)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            for name, paths in open_property_names(value, f"{path}[{index}]").items():
                found.setdefault(name, []).extend(paths)
    return found


def entry_of(error: Any) -> str:
    """Names the component entry one validation error is about.

    An error's path runs through the document, and a component can sit at the top level or inside
    a group, so the entry is whatever key follows the last ``components`` on the way down.

    Args:
        error: One validation error.

    Returns:
        The component's name, or the empty string for an error about the document itself.
    """
    path = [str(part) for part in error.absolute_path]
    if "components" not in path:
        return ""
    return path[len(path) - 1 - path[::-1].index("components") + 1]


@pytest.mark.base
def test_the_exported_schema_is_a_valid_schema_of_its_own_dialect(schema: Dict[str, Any]) -> None:
    """Catches a generated construct that no validator would accept in the first place."""
    jsonschema.Draft202012Validator.check_schema(schema)


@pytest.mark.base
def test_a_nested_dataclass_is_exported_as_a_closed_object_and_a_list_of_one_as_an_array() -> None:
    """Catches nested dataclasses or collections becoming open schemas an editor cannot check.

    Covers ``Optional[Nested]``, ``Optional[List[Nested]]``, ``Sequence[Nested]``,
    ``Tuple[Nested, ...]``, ``Dict[str, Nested]``, scalar lists, untyped lists (``{"type": "array"}``),
    omission of ``init=False`` fields on nested dataclasses, and omission of ``component_id`` from
    ``config.properties``.
    """
    schema = build_schema([_NestedSchemaComponent])
    jsonschema.Draft202012Validator.check_schema(schema)
    config = schema["$defs"]["entry"]["allOf"][0]["then"]["properties"]["config"]["properties"]
    window: Dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "area_in_m2": {"type": "number"},
            "tilt_angle_in_degrees": {"type": "integer"},
            "azimuth_angle_in_degrees": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        },
        "required": ["area_in_m2"],
    }

    assert "component_id" not in config
    assert "computed_flag" not in window["properties"]
    assert config["window"] == {"anyOf": [window, {"type": "null"}]}
    assert config["windows"] == {"anyOf": [{"type": "array", "items": window}, {"type": "null"}]}
    assert config["window_sequence"] == {"type": "array", "items": window}
    assert config["window_tuple"] == {"type": "array", "items": window}
    assert config["windows_by_facade"] == {"type": "object", "additionalProperties": window}
    assert config["numbers"] == {"type": "array", "items": {"type": "number"}}
    assert config["untyped_items"] == {"type": "array"}
    assert config["bare_list"] == {"type": "array"}


@pytest.mark.base
def test_nested_dataclass_and_collection_schemas_validate_valid_and_reject_invalid_values() -> None:
    """Catches nested object or collection schemas failing to reject bad keys, missing fields or bad items."""
    schema = build_schema([_NestedSchemaComponent])
    nested_validator = jsonschema.Draft202012Validator(schema)
    class_path = ComponentClassScan.path_of(_NestedSchemaComponent)

    def doc_with(config_block: Dict[str, Any]) -> Dict[str, Any]:
        return Documents.with_entry({"class": class_path, "config": config_block})

    valid = {
        "window": {"area_in_m2": 2.4, "tilt_angle_in_degrees": 90, "azimuth_angle_in_degrees": None},
        "windows": [{"area_in_m2": 1.8}],
        "window_sequence": [{"area_in_m2": 3.0}],
        "window_tuple": [{"area_in_m2": 1.2, "azimuth_angle_in_degrees": 180}],
        "windows_by_facade": {"south": {"area_in_m2": 4.0}},
        "renamed": {"firstValue": "a", "import": "b"},
        "untyped_items": [1, "x", {"any": True}],
        "bare_list": [],
    }
    assert errors_of(nested_validator, doc_with(valid)) == []
    assert errors_of(nested_validator, doc_with({"windows": None})) == []

    invalid_cases: List[Dict[str, Any]] = [
        {"component_id": {"name": "under_test"}},
        {"window": {"area_in_m2": 2.0, "unknown_key": 1}},
        {"window": {"area_in_m2": 2.0, "computed_flag": True}},
        {"window": {"tilt_angle_in_degrees": 90}},
        {"windows": ["not_an_object"]},
        {"window_sequence": [42]},
        {"window_tuple": [True]},
        {"windows_by_facade": {"south": {"tilt_angle_in_degrees": 90}}},
        {"windows_by_facade": {"south": {"area_in_m2": 2.0, "extra": 1}}},
        {"untyped_items": "not_a_list"},
        {"bare_list": 123},
    ]
    for bad_config in invalid_cases:
        assert errors_of(nested_validator, doc_with(bad_config)), f"Expected rejection for {bad_config!r}"


@pytest.mark.base
def test_recursive_dataclasses_export_without_recursion_error_and_validate_outer_levels() -> None:
    """Catches a self-referential or mutually recursive dataclass looping during schema export."""
    schema = build_schema([_NestedSchemaComponent])
    jsonschema.Draft202012Validator.check_schema(schema)
    nested_validator = jsonschema.Draft202012Validator(schema)
    class_path = ComponentClassScan.path_of(_NestedSchemaComponent)
    config = schema["$defs"]["entry"]["allOf"][0]["then"]["properties"]["config"]["properties"]

    self_node = config["self_tree"]["anyOf"][0]
    assert self_node == {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "label": {"type": "string"},
            "child": {},
            "children": {"type": "array"},
        },
        "required": ["label"],
    }

    mutual_a = config["mutual_tree"]["anyOf"][0]
    mutual_b = mutual_a["properties"]["partner"]["anyOf"][0]
    assert mutual_a["additionalProperties"] is False
    assert mutual_b == {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "value": {"type": "integer"},
            "back": {},
        },
        "required": ["value"],
    }

    valid = Documents.with_entry(
        {
            "class": class_path,
            "config": {
                "self_tree": {"label": "root", "child": {"label": "leaf"}, "children": [{"label": "c1"}]},
                "mutual_tree": {"name": "a", "partner": {"value": 3, "back": {"name": "a2"}}},
            },
        }
    )
    assert errors_of(nested_validator, valid) == []
    assert errors_of(
        nested_validator,
        Documents.with_entry({"class": class_path, "config": {"self_tree": {"label": "root", "extra": 1}}}),
    )
    assert errors_of(
        nested_validator,
        Documents.with_entry({"class": class_path, "config": {"self_tree": {"label": "root", "children": "bad"}}}),
    )
    assert errors_of(
        nested_validator,
        Documents.with_entry(
            {"class": class_path, "config": {"mutual_tree": {"name": "a", "partner": {"value": 3, "bad": 1}}}}
        ),
    )


@pytest.mark.base
def test_a_nested_dataclass_uses_the_property_names_its_codec_reads() -> None:
    """Catches the nested schema ignoring the class letter case or a field's field_name metadata."""
    schema = build_schema([_NestedSchemaComponent])
    config = schema["$defs"]["entry"]["allOf"][0]["then"]["properties"]["config"]["properties"]
    renamed = config["renamed"]["anyOf"][0]

    assert set(renamed["properties"]) == {"firstValue", "import"}
    assert renamed["required"] == ["firstValue", "import"]
    assert renamed["additionalProperties"] is False


@pytest.mark.base
def test_every_remaining_empty_property_schema_is_pinned_with_its_reason(schema: Dict[str, Any]) -> None:
    """Catches an unnoticed annotation the export still leaves as the empty schema.

    Every empty property schema in the committed file has to match :data:`OPEN_PROPERTIES` in both
    name and occurrence count; a new one means a dataclass or collection shape rendered as nothing
    and an editor checking nothing.
    """
    open_names = open_property_names(schema)
    observed = {name: len(paths) for name, paths in open_names.items()}
    expected = {name: count for name, (count, _reason) in OPEN_PROPERTIES.items()}

    assert observed == expected
    assert all(reason for _count, reason in OPEN_PROPERTIES.values())


@pytest.mark.base
def test_component_id_is_omitted_from_config_properties_and_refused_by_the_schema(
    validator: Any, converted: Tuple[Tuple[str, Dict[str, Any]], ...]
) -> None:
    """Catches ``component_id`` leaking into ``config.properties`` in contradiction to rule EF-17."""
    for class_path, properties in converted:
        assert "component_id" not in properties["config"]["properties"], (
            f"{class_path} exposes component_id inside config.properties"
        )
        entry: Dict[str, Any] = {"class": class_path, "config": {"component_id": {"name": "under_test"}}}
        if properties["preset"] is not False:
            entry["preset"] = list(properties["preset"]["enum"])[0]
        assert errors_of(validator, Documents.with_entry(entry)), (
            f"{class_path} accepts component_id inside config"
        )


@pytest.mark.base
def test_car_twin_charging_station_set_and_json_reference_fields_are_validated(validator: Any) -> None:
    """Catches ``JsonReference`` fields accepting unknown keys or scalar shorthands on real components."""
    expanded_entry = Twins.load_expanded(Twins.WITH_CAR_CHARGING_STATION)["components"]["car-L1EVChargeControl"]
    base_entry: Dict[str, Any] = {
        "class": expanded_entry["class"],
        "config": copy.deepcopy(expanded_entry["config"]),
    }
    assert errors_of(validator, Documents.with_entry(base_entry)) == []

    bad_outer = copy.deepcopy(base_entry)
    bad_outer["config"]["charging_station_set"]["UnknownKey"] = "bad"
    assert errors_of(validator, Documents.with_entry(bad_outer))

    bad_guid = copy.deepcopy(base_entry)
    bad_guid["config"]["charging_station_set"]["Guid"]["BadKey"] = "bad"
    assert errors_of(validator, Documents.with_entry(bad_guid))

    shorthand = copy.deepcopy(base_entry)
    shorthand["config"]["charging_station_set"] = "Charging At Home with 11 kW"
    assert errors_of(validator, Documents.with_entry(shorthand))

    occupancy_class = "hisim.components.lpg_household.LpgHousehold"
    valid_list = Documents.with_entry(
        {
            "class": occupancy_class,
            "preset": "couple_both_at_work",
            "config": {
                "household": [
                    {"Name": "CHR01 Couple both at Work", "Guid": {"StrVal": "00000000-0000-0000-0000-000000000001"}}
                ]
            },
        }
    )
    bad_list_item = Documents.with_entry(
        {
            "class": occupancy_class,
            "preset": "couple_both_at_work",
            "config": {"household": ["CHR01 Couple both at Work"]},
        }
    )
    assert errors_of(validator, valid_list) == []
    assert errors_of(validator, bad_list_item)


@pytest.mark.base
def test_the_committed_schema_is_what_an_export_writes_today() -> None:
    """Catches a conversion that added a preset, a field or a class without re-exporting.

    The committed file is what an editor loads, so a stale one silently offers the wrong
    completions and underlines correct files; regenerating it belongs in the change that made it
    stale, which is exactly what this failure asks for.
    """
    assert schema_is_current(), (
        "hisim/energy_system_v3.schema.json is out of date; regenerate it with "
        "'hisim energy-system schema'."
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("class_path", "field_name", "accepted", "refused"),
    [
        ("hisim.components.transformer_rectifier.Transformer", "received_carrier", ["ELECTRICITY", "WIND_ELECTRICITY"], "VEHICLE_DIESEL"),
        ("hisim.components.generic_car.Car", "fuel", ["ELECTRICITY", "DIESEL"], "GAS"),
        ("hisim.components.generic_car.Car", "consumption_per_km", [0.05], 0.0),
        ("hisim.components.window_controller.WindowController", "window_closing_temperature_in_celsius", [0.0, 22.0, 50.0], 100.0),
    ],
)
def test_the_committed_schema_offers_only_the_values_a_configuration_accepts(
    validator: Any, class_path: str, field_name: str, accepted: List[Any], refused: Any
) -> None:
    """Catches a schema that offers a member of an enumeration that the configuration refuses, or lacks one it accepts."""
    preset = "diesel" if class_path.endswith("Car") else "standard"
    for value, is_accepted in [*((value, True) for value in accepted), (refused, False)]:
        document = Documents.with_entry({"class": class_path, "preset": preset, "config": {field_name: value}})
        assert (errors_of(validator, document) == []) is is_accepted, value


@pytest.mark.base
def test_a_field_gets_the_limits_of_its_metadata_also_in_a_nested_class() -> None:
    """Catches a limit that reaches the schema of a configuration's own fields and not that of a nested class."""
    limited = JsonTypes.limited({"type": "number"}, {"exclusiveMinimum": 0.0, "unit": "W"})
    assert limited == {"type": "number", "exclusiveMinimum": 0.0}
    assert JsonTypes.limited({"enum": ["A", "B"]}, {"enum": ["A"]}) == {"enum": ["A"]}
    nested = JsonTypes.of(CarConfig, sizable=False)["properties"]
    assert nested["fuel"] == {"enum": ["ELECTRICITY", "DIESEL"]} and nested["consumption_per_km"] == limited


@pytest.mark.base
def test_the_committed_schema_refuses_import_level_fields_beside_instances(validator: Any) -> None:
    """Catches a schema that accepts imports the reader refuses with EF-70 for instances beside import-level fields."""
    def document(extra: Dict[str, Any]) -> Dict[str, Any]:
        """Build a document with an import carrying extra import-level keys beside instances."""
        return {
            "schema_version": 6,
            "name": "imports under test",
            "setup_kind": "demo",
            "imports": {
                "pv": {
                    "assembly": "mock/labelled_array",
                    "instances": {"east": {}},
                    **extra,
                }
            },
        }

    assert errors_of(validator, document({})) == []
    for extra in (
        {"parameters": {"power_in_watt": 3000}},
        {"installation_year": 2025},
        {"quote": {"source": "mock"}},
    ):
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(document(extra))


@pytest.mark.base
@pytest.mark.parametrize("imports", [{}, {"imports": {"pv": {"assembly": "mock/labelled_array"}}}], ids=["flat", "with imports"])
def test_the_committed_schema_accepts_the_one_format_number_with_and_without_imports(validator: Any, imports: Dict[str, Any]) -> None:
    """Catches a schema that still ties the format number to the imports, or accepts a retired number."""
    document = {"name": "format number", "setup_kind": "demo", "components": {}, **imports}

    assert errors_of(validator, {"schema_version": 6, **document}) == []
    for retired in (3, 4, 5):
        assert errors_of(validator, {"schema_version": retired, **document})


@pytest.mark.base
@pytest.mark.parametrize("reserved", ImportEntry.RESERVED_KEYS)
def test_the_committed_schema_refuses_reserved_keys_inside_import_parameters(
    validator: Any, reserved: str
) -> None:
    """Catches the schema accepting a reserved field written as an ordinary import parameter."""
    document = {
        "schema_version": 6,
        "name": "imports under test",
        "setup_kind": "demo",
        "imports": {
            "boiler": {
                "assembly": "mock/labelled_array",
                "parameters": {reserved: 2025},
            }
        },
    }
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(document)


@pytest.mark.base
@pytest.mark.parametrize("form", ["import", "instance"])
@pytest.mark.parametrize(
    "year", [0, -1, 199, InstallationYearBounds.MINIMUM - 1, InstallationYearBounds.MAXIMUM + 1]
)
def test_the_committed_schema_bounds_an_installation_year(validator: Any, form: str, year: int) -> None:
    """Catches the published schema accepting a typo year the reader refuses."""
    def document(installation_year: int) -> Dict[str, Any]:
        """Build a document with an import or an instance carrying ``installation_year``."""
        entry: Dict[str, Any] = {"assembly": "mock/labelled_array"}
        if form == "import":
            entry["installation_year"] = installation_year
        else:
            entry["instances"] = {"east": {"installation_year": installation_year}}
        return {
            "schema_version": 6,
            "name": "imports under test",
            "setup_kind": "demo",
            "imports": {"boiler": entry},
        }

    with pytest.raises(jsonschema.ValidationError):
        validator.validate(document(year))
    assert errors_of(validator, document(InstallationYearBounds.MINIMUM)) == []
    assert errors_of(validator, document(InstallationYearBounds.MAXIMUM)) == []


@pytest.mark.base
def test_the_minimal_mockup_validates_completely(validator: Any) -> None:
    """Catches a schema that rejects the one mockup every class of which is converted."""
    document = yaml.safe_load(Mockups.path(Mockups.NAMES[0]).read_text(encoding="utf-8"))

    assert errors_of(validator, document) == []


@pytest.mark.base
@pytest.mark.parametrize("name", Mockups.NAMES[1:])
def test_the_large_mockups_fail_only_on_entries_the_class_pin_lists(validator: Any, name: str) -> None:
    """Catches the schema rejecting an entry the classes themselves would accept.

    The two large mockups are written against classes P4 has still to convert, so a rejection of
    one of their entries is expected; a rejection of any *other* entry would mean the schema is
    stricter than the executor, which is the one thing a schema must never be. Two value-level
    mismatches in the normative mockups are sanctioned exceptions because the schema checks
    constructor argument values while the class-bound validator only checks argument names:
    ``weather`` names a location not in the enumeration, and the ``*occupancy`` entries write a
    bare string shorthand for ``household`` that ``ConfigValueCodec`` refuses with ``EF-1A``
    (it expects a ``JsonReference`` mapping).

    The two sides look at different sets, which the comparison has to account for: a schema reads
    the file as written, switched-off groups included, while the class-bound validator runs after
    group expansion and never sees them. So the entries of a disabled group join the accepted set
    rather than the pin.
    """
    value_level_exceptions: Dict[str, set[str]] = {
        "energy_system_mockup.yaml": {"weather", "occupancy"},
        "energy_system_mockup_mfh.yaml": {"apt1_occupancy", "apt2_occupancy", "apt3_occupancy"},
    }
    document = yaml.safe_load(Mockups.path(name).read_text(encoding="utf-8"))
    pinned = set(ExpectedFailures.BY_MOCKUP[name])
    switched_off = {
        entry
        for group in document.get("groups", {}).values()
        if not group["enabled"]
        for entry in group["components"]
    }
    errors = errors_of(validator, document)
    rejected = {entry_of(error) for error in errors}

    for error in errors:
        if entry_of(error) in value_level_exceptions[name] - {"weather"}:
            assert tuple(error.absolute_path)[-3:] == ("constructor", "for_household", "household")
    assert rejected - value_level_exceptions[name] - switched_off <= pinned
    assert pinned - rejected == set()


@pytest.mark.base
def test_every_converted_class_rejects_an_unknown_preset(
    validator: Any, converted: Tuple[Tuple[str, Dict[str, Any]], ...]
) -> None:
    """Catches a class whose branch forgot to close the preset list (AC-P2.6).

    A converted class may legitimately have no preset at all — ``CarDrivingConfig`` has none, because
    its builder needs the names of the occupancy and of the car whose driving it publishes.
    The schema then spells its ``preset`` member as ``false``, forbidding the key outright,
    and the closed-list promise still has to hold: *every* preset name must be refused, not
    merely the unknown ones.
    """
    for class_path, properties in converted:
        document = Documents.with_entry({"class": class_path, "preset": "no_such_preset"})
        assert errors_of(validator, document), f"{class_path} accepts an unknown preset"

        if properties["preset"] is False:
            continue
        known = list(properties["preset"]["enum"])
        assert errors_of(
            validator, Documents.with_entry({"class": class_path, "preset": known[0]})
        ) == [], f"{class_path} rejects its own preset {known[0]}"


@pytest.mark.base
def test_every_converted_class_rejects_an_unknown_config_field(
    validator: Any, converted: Tuple[Tuple[str, Dict[str, Any]], ...]
) -> None:
    """Catches a class whose branch left the ``config`` block open (AC-P2.6).

    A class without presets is checked with a bare ``config`` block, since naming a preset it
    does not have would make the entry fail for the wrong reason.
    """
    for class_path, properties in converted:
        entry: Dict[str, Any] = {"class": class_path, "config": {"no_such_field": 1}}
        if properties["preset"] is not False:
            entry["preset"] = list(properties["preset"]["enum"])[0]

        assert errors_of(validator, Documents.with_entry(entry)), (
            f"{class_path} accepts a config key that is not one of its fields"
        )


@pytest.mark.base
def test_an_unknown_component_class_is_rejected(validator: Any) -> None:
    """Catches a schema that leaves the class list open, which would give no completion at all."""
    document = Documents.with_entry({"class": "hisim.components.nowhere.Nothing"})

    assert errors_of(validator, document)


@pytest.mark.base
def test_a_dispatch_target_component_needs_a_target_input(validator: Any) -> None:
    """Catches a schema that marks valid the pair-less dispatch block the loader and the model refuse.

    ``target_component`` names the component whose input the control signal feeds, so without ``target_input`` it
    names no input at all; an editor bound to the schema has to underline it as the loader would.
    """
    def manager_with(dispatch: Dict[str, Any]) -> Dict[str, Any]:
        feed = {"from": "battery.AcBatteryPowerUsed", "tags": ["ELECTRICITY_CONSUMPTION_EMS_CONTROLLED"], "weight": 6, "dispatch": dispatch}
        return Documents.with_entry(
            {
                "class": "hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem",
                "preset": "optimize_own_consumption",
                "inputs": [feed],
            }
        )

    paired = {"target_input": "ElectricityOfferFromEMSInWatt", "target_component": "controller"}
    assert errors_of(validator, manager_with(paired)) == []
    assert errors_of(validator, manager_with({"target_component": "controller"}))


@pytest.mark.base
def test_auto_is_accepted_on_a_sizable_field_and_refused_elsewhere(validator: Any) -> None:
    """Catches the sizing sentinel leaking into fields no law can size.

    ``AUTO`` is the one value whose legality depends on a declaration rather than on a type, so
    the schema has to carry that declaration; a boiler's power band takes it and its efficiency,
    which nothing sizes, does not.
    """
    boiler = "hisim.components.generic_boiler.GenericBoiler"
    sizable = {"class": boiler, "preset": "condensing_gas", "config": {"maximal_thermal_power_in_watt": "AUTO"}}
    plain = {"class": boiler, "preset": "condensing_gas", "config": {"seasonal_efficiency": "AUTO"}}

    assert errors_of(validator, Documents.with_entry(sizable)) == []
    assert errors_of(validator, Documents.with_entry(plain))


@pytest.mark.base
def test_a_named_constructor_and_its_parameters_are_in_the_schema(validator: Any) -> None:
    """Catches the constructor form being missing from the schema (AC-P2.15).

    The weather is the class the format's constructor form exists for: a station is an open
    identifier space, so the file writes ``constructor: {for_location: {location: AACHEN,
    heating_reference_temperature_in_celsius: -7.0}}`` and the schema has to accept exactly that,
    name and parameter alike. Both parameters are mandatory -- the station names the time series
    and the number names the design condition of the place (D-21) -- so a call missing either is
    a schema error, which is what the last case pins.
    """
    weather = "hisim.components.weather.Weather"
    arguments = {"location": "AACHEN", "heating_reference_temperature_in_celsius": -7.0}
    good = {"class": weather, "constructor": {"for_location": arguments}}
    wrong_name = {"class": weather, "constructor": {"for_place": arguments}}
    wrong_argument = {
        "class": weather,
        "constructor": {"for_location": {"place": "AACHEN", "heating_reference_temperature_in_celsius": -7.0}},
    }
    missing_argument = {"class": weather, "constructor": {"for_location": {"location": "AACHEN"}}}

    assert errors_of(validator, Documents.with_entry(good)) == []
    assert errors_of(validator, Documents.with_entry(wrong_name))
    assert errors_of(validator, Documents.with_entry(wrong_argument))
    assert errors_of(validator, Documents.with_entry(missing_argument))


@pytest.mark.base
def test_a_sizing_source_naming_a_fact_the_class_does_not_read_is_rejected(validator: Any) -> None:
    """Catches the sizing-source keys being left open, which is where a typo hides longest."""
    boiler = "hisim.components.generic_boiler.GenericBoiler"
    good = {
        "class": boiler,
        "preset": "condensing_gas",
        "sizing_sources": {"heating_load_in_watt": "building.heating_load_in_watt"},
    }
    typo = {
        "class": boiler,
        "preset": "condensing_gas",
        "sizing_sources": {"heating_load_in_wat": "building.heating_load_in_watt"},
    }

    assert errors_of(validator, Documents.with_entry(good)) == []
    assert errors_of(validator, Documents.with_entry(typo))


@pytest.mark.base
def test_a_schema_of_two_classes_carries_one_conditional_branch_each() -> None:
    """Catches the generator collapsing per-class knowledge into one shared constraint.

    Built over two classes rather than over the repository, so that the shape of what the
    generator produces is checked without the result depending on how far the conversion has got.
    """
    from hisim.components.generic_boiler import GenericBoiler  # pylint: disable=import-outside-toplevel  # one test only
    from hisim.components.weather import Weather  # pylint: disable=import-outside-toplevel  # one test only

    schema = build_schema([GenericBoiler, Weather])
    entry = schema["$defs"]["entry"]

    assert len(entry["allOf"]) == 2
    assert entry["properties"]["class"]["enum"] == [
        "hisim.components.generic_boiler.GenericBoiler",
        "hisim.components.generic_boiler.boiler.GenericBoiler",
        "hisim.components.weather.Weather",
    ]
    assert entry["allOf"][0]["then"]["properties"]["constructor"] is False
    assert "for_location" in entry["allOf"][1]["then"]["properties"]["constructor"]["properties"]


@pytest.mark.base
def test_every_class_spelling_the_schema_accepts_carries_exactly_one_class_branch(schema: Dict[str, Any]) -> None:
    """Catches a class spelling that the schema accepts but checks nothing else about.

    A class reachable under two dotted paths is listed under both in the ``class`` enumeration. If
    only one of them opened the class's conditional branch, an entry written with the other would
    pass with any preset and any ``config`` at all; a spelling in two branches would apply two
    classes' rules to one entry.
    """
    entry = schema["$defs"]["entry"]
    accepted = entry["properties"]["class"]["enum"]
    branched: List[str] = []
    for branch in entry["allOf"]:
        branched.extend(branch["if"]["properties"]["class"]["enum"])

    assert sorted(branched) == sorted(accepted)
    assert Twins.BUILDING_CLASS_PATH in branched


@pytest.mark.base
def test_a_recorded_twin_with_a_bad_building_config_is_refused(validator: Any) -> None:
    """Catches the building entry of a twin escaping the schema's check of its ``config``.

    The recorded twins name the building by its package path. The unchanged twin has to validate,
    and the same twin with a field the building does not have and a number written as a word has to
    be refused at exactly those two places.
    """
    twin = Twins.load(Twins.WITH_BUILDING_CONFIG)
    building = twin["components"]["Building"]
    assert building["class"] == Twins.BUILDING_CLASS_PATH
    assert errors_of(validator, twin) == []

    building["config"]["number_of_apartments"] = "many"
    building["config"]["no_such_field_in_m2"] = 1.0

    refused = {tuple(error.absolute_path) for error in errors_of(validator, twin)}
    assert refused == {
        ("components", "Building", "config"),
        ("components", "Building", "config", "number_of_apartments"),
    }


@pytest.mark.base
@pytest.mark.parametrize("path", Twins.all_paths(), ids=lambda path: path.name)
def test_every_committed_twin_validates_except_on_a_class_the_schema_does_not_offer(
    validator: Any, schema: Dict[str, Any], path: Path
) -> None:
    """Catches the schema refusing a twin the executor runs, or a twin drifting out of the schema.

    The schema only describes the converted classes, so an entry naming any other class is refused
    on its ``class`` key, and nowhere else; every entry whose class the schema offers, the
    building's ``config`` included, has to validate. The refused class has to be a dotted path
    written as a string: a ``class`` that is not a string is a broken file, not a class the schema
    leaves out.
    """
    offered = set(schema["$defs"]["entry"]["properties"]["class"]["enum"])
    document = Twins.load(path)

    for error in errors_of(validator, document):
        assert error.absolute_path and error.absolute_path[-1] == "class", error.message
        assert isinstance(error.instance, str) and error.instance not in offered, error.message


@pytest.mark.base
def test_component_class_scan_skips_lazy_facade_attribute_whose_submodule_cannot_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a missing optional dependency behind a lazy package's __getattr__ aborting schema discovery."""
    import importlib  # pylint: disable=import-outside-toplevel
    import pkgutil  # pylint: disable=import-outside-toplevel
    import types  # pylint: disable=import-outside-toplevel

    from hisim.components.generic_boiler import GenericBoiler  # pylint: disable=import-outside-toplevel

    class PartiallyBrokenLazyPackage(types.ModuleType):
        """Stand-in lazy package with one broken attribute and one working component."""

        def __dir__(self) -> list[str]:
            return ["BrokenBattery", "GenericBoiler"]

        def __getattr__(self, name: str) -> object:
            if name == "BrokenBattery":
                raise ImportError("optional dependency bslib missing")
            if name == "GenericBoiler":
                return GenericBoiler
            raise AttributeError(name)

    fake_pkg = PartiallyBrokenLazyPackage("hisim.components.generic_boiler.boiler")
    real_import = importlib.import_module
    monkeypatch.setattr(
        pkgutil,
        "walk_packages",
        lambda _path, _prefix: [pkgutil.ModuleInfo(None, "hisim.components.generic_boiler.boiler", False)],  # type: ignore[arg-type]
    )
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name, *args, **kwargs: fake_pkg if name == "hisim.components.generic_boiler.boiler" else real_import(name, *args, **kwargs),
    )

    assert ComponentClassScan.collect() == (GenericBoiler,)
