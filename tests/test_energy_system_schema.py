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

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Tuple, cast

import jsonschema
import pytest
import yaml
from dataclasses_json import LetterCase, config as dataclasses_json_config, dataclass_json

from hisim.components.building import Building
from hisim.config import ComponentID, ConfigBase
from hisim.energy_system.imports_model import ImportEntry, InstallationYearBounds
from hisim.energy_system.schema_classes import ComponentClassScan
from hisim.energy_system.schema_export import (
    build_schema,
    default_schema_path,
    schema_is_current,
)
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
            "schema_version": 3,
            "name": "one entry under test",
            "setup_kind": "demo",
            "components": {cls.ENTRY_NAME: entry},
        }


#: The property schemas that remain empty in the committed export, and why each is open.
OPEN_PROPERTIES: Dict[str, str] = {
    "charging_station_set": "JsonReference is an installed utspclient dataclass, left to that package's wire format",
    "household": "JsonReference (single or list) is an installed utspclient dataclass, left to that package's wire format",
    "path": "ComponentID.path is a Tuple, a shape the schema export does not render",
    "transportation_device_set": "JsonReference is an installed utspclient dataclass, left to that package's wire format",
    "travel_route_set": "JsonReference is an installed utspclient dataclass, left to that package's wire format",
}


@dataclass_json
@dataclass(frozen=True)
class _NestedWindow:
    """A nested dataclass with one mandatory field, one default and one optional."""

    area_in_m2: float
    tilt_angle_in_degrees: int = 90
    azimuth_angle_in_degrees: Optional[int] = None


@dataclass_json(letter_case=LetterCase.CAMEL)
@dataclass(frozen=True)
class _RenamedNested:
    """A nested dataclass whose wire keys combine a class letter case and a field_name override."""

    first_value: str
    import_key: str = field(metadata=dataclasses_json_config(field_name="import"))


@dataclass_json
@dataclass
class _NestedSchemaConfig(ConfigBase):
    """A configuration carrying a nested dataclass, a list of one, an optional and a scalar list."""

    component_id: ComponentID
    window: Optional[_NestedWindow] = None
    windows: List[_NestedWindow] = field(default_factory=list)
    renamed: Optional[_RenamedNested] = None
    numbers: List[float] = field(default_factory=list)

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
    WITH_BUILDING_CONFIG: ClassVar[Path] = DIRECTORY / "household_gas_building_sizer.energy_system.yaml"

    #: The class path the recorder writes for the building: its package path.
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
        for component, branch in zip(classes, branches)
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
    """Catches a nested dataclass field becoming the empty schema an editor cannot complete.

    ``window`` is optional and must add ``null``, ``windows`` is a list and must be an array of
    the same object, and the object must name its fields, require the one without a default and
    refuse any other key. ``numbers`` pins that a scalar list is rendered item by item too.
    """
    schema = build_schema([_NestedSchemaComponent])
    config = schema["$defs"]["entry"]["allOf"][0]["then"]["properties"]["config"]["properties"]
    window = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "area_in_m2": {"type": "number"},
            "tilt_angle_in_degrees": {"type": "integer"},
            "azimuth_angle_in_degrees": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        },
        "required": ["area_in_m2"],
    }

    assert config["window"] == {"anyOf": [window, {"type": "null"}]}
    assert config["windows"] == {"type": "array", "items": window}
    assert config["numbers"] == {"type": "array", "items": {"type": "number"}}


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

    Every empty property schema in the committed file has to be one of :data:`OPEN_PROPERTIES`;
    a new one means a dataclass or list shape rendered as nothing and an editor checking nothing.
    """
    open_names = open_property_names(schema)

    assert sorted(open_names) == sorted(OPEN_PROPERTIES)
    assert all(reason for reason in OPEN_PROPERTIES.values())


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
def test_the_committed_schema_refuses_import_level_fields_beside_instances(validator: Any) -> None:
    """Catches a schema that accepts imports the reader refuses with EF-70 for instances beside import-level fields."""
    def document(extra: Dict[str, Any]) -> Dict[str, Any]:
        """Build a schema v4 import document carrying extra import-level keys beside instances."""
        return {
            "schema_version": 4,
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
@pytest.mark.parametrize("reserved", ImportEntry.RESERVED_KEYS)
def test_the_committed_schema_refuses_reserved_keys_inside_import_parameters(
    validator: Any, reserved: str
) -> None:
    """Catches the schema accepting a reserved field written as an ordinary import parameter."""
    document = {
        "schema_version": 4,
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
        """Build a schema v4 import or instance document carrying ``installation_year``."""
        entry: Dict[str, Any] = {"assembly": "mock/labelled_array"}
        if form == "import":
            entry["installation_year"] = installation_year
        else:
            entry["instances"] = {"east": {"installation_year": installation_year}}
        return {
            "schema_version": 4,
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
    stricter than the executor, which is the one thing a schema must never be. The weather entry
    of the heat-pump mockup is the sanctioned exception: it names a location the enumeration does
    not carry, which the schema can see and the class-bound validator — which checks argument
    names and not yet their values — cannot.

    The two sides look at different sets, which the comparison has to account for: a schema reads
    the file as written, switched-off groups included, while the class-bound validator runs after
    group expansion and never sees them. So the entries of a disabled group join the accepted set
    rather than the pin.
    """
    document = yaml.safe_load(Mockups.path(name).read_text(encoding="utf-8"))
    pinned = set(ExpectedFailures.BY_MOCKUP[name])
    switched_off = {
        entry
        for group in document.get("groups", {}).values()
        if not group["enabled"]
        for entry in group["components"]
    }
    rejected = {entry_of(error) for error in errors_of(validator, document)}

    assert rejected - {"weather"} - switched_off <= pinned
    assert pinned - rejected == set()


@pytest.mark.base
def test_every_converted_class_rejects_an_unknown_preset(
    validator: Any, converted: Tuple[Tuple[str, Dict[str, Any]], ...]
) -> None:
    """Catches a class whose branch forgot to close the preset list (AC-P2.6).

    A converted class may legitimately have no preset at all — ``CarConfig`` has none, because
    every one of its builders needs the name of the LoadProfileGenerator profile the car drives
    by. The schema then spells its ``preset`` member as ``false``, forbidding the key outright,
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
    from hisim.components.generic_boiler import GenericBoiler  # noqa: PLC0415  (one test only)
    from hisim.components.weather import Weather  # noqa: PLC0415  (one test only)

    schema = build_schema([GenericBoiler, Weather])
    entry = schema["$defs"]["entry"]

    assert len(entry["allOf"]) == 2
    assert entry["properties"]["class"]["enum"] == [
        "hisim.components.generic_boiler.GenericBoiler",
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
