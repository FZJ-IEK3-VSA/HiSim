"""Tests for the ``$derived`` assembly placeholder (``instance_index`` and ``instance_key``)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import jsonschema
import pytest
import yaml

from hisim.energy_system.assemblies.model import AssemblyFile, MemberTemplate
from hisim.energy_system.assemblies.reader import AssemblyReader
from hisim.energy_system.assemblies.resolver import ResolvedAssembly
from hisim.energy_system.assemblies.schema import AssemblySchemaBuilder
from hisim.energy_system.errors import EnergySystemFormatError
from hisim.energy_system.imports_model import DerivedPlaceholder, DerivedReference
from hisim.energy_system.model import ComponentEntry
from hisim.energy_system.rules.assemblies import LibraryChecker
from hisim.energy_system.source_lines import LineIndex
from tests.assemblies.helpers import EMPTY_CONTRACT, Library, Mocks, expand_text, read_system, site

#: Minimal assembly template for ``$derived`` reader checks.
MINIMAL = f"""\
schema_version: 6
kind: assembly
name: test/derived_minimal
components:
  Device: {{class: {Mocks.CLASSES}.MockWeather, preset: standard}}
{EMPTY_CONTRACT}"""


# ---------------------------------------------------------------------------- pure unit tests


@pytest.mark.assemblies
def test_derived_placeholder_vocabulary_is_closed_and_exact() -> None:
    """Catches accidental renaming or additions to the closed ``DerivedPlaceholder`` vocabulary."""
    assert [member.value for member in DerivedPlaceholder] == ["instance_index", "instance_key"]


@pytest.mark.assemblies
def test_derived_reference_name_of_recognizes_only_exact_single_key_string_mappings() -> None:
    """Catches ``DerivedReference.name_of`` accepting malformed mappings, non-strings, or ``$param``."""
    assert DerivedReference.name_of({"$derived": "instance_index"}) == "instance_index"
    assert DerivedReference.name_of({"$derived": "instance_key"}) == "instance_key"
    assert DerivedReference.name_of({"$derived": "unknown"}) == "unknown"
    assert DerivedReference.name_of({"$derived": 1}) is None
    assert DerivedReference.name_of({"$derived": "instance_index", "extra": 1}) is None
    assert DerivedReference.name_of({"$param": "instance_index"}) is None
    assert DerivedReference.name_of("instance_index") is None


@pytest.mark.assemblies
def test_derived_reference_walk_finds_nested_and_malformed_placeholders_in_order() -> None:
    """Catches ``DerivedReference.walk`` missing nested placeholders, confusing ``$param``, or dropping malformed ones."""
    tree = {
        "weight": {"$derived": "instance_index"},
        "param": {"$param": "power"},
        "nested": {"label": {"$derived": "instance_key"}, "bad": {"$derived": 42}},
        "items": [{"$derived": "instance_index"}, ({"$derived": "instance_key"},)],
    }
    assert DerivedReference.walk(tree) == (
        ("instance_index", ("weight",)),
        ("instance_key", ("nested", "label")),
        (None, ("nested", "bad")),
        ("instance_index", ("items", "0")),
        ("instance_key", ("items", "1", "0")),
    )


@pytest.mark.assemblies
def test_derived_reference_values_for_handles_single_named_and_invalid_indices() -> None:
    """Catches wrong fallback for single-instance ``instance_key`` or acceptance of 0/negative/bool ``instance_index``."""
    assert DerivedReference.values_for("car", None, 1) == {
        DerivedPlaceholder.INSTANCE_INDEX: 1,
        DerivedPlaceholder.INSTANCE_KEY: "car",
    }
    assert DerivedReference.values_for("car", "car_b", 2) == {
        DerivedPlaceholder.INSTANCE_INDEX: 2,
        DerivedPlaceholder.INSTANCE_KEY: "car_b",
    }
    for invalid in (0, -1, True, False):
        with pytest.raises(ValueError, match="1-based integer"):
            DerivedReference.values_for("car", None, invalid)


@pytest.mark.assemblies
def test_derived_reference_substitute_replaces_nested_structures_without_mutating_input() -> None:
    """Catches mutation of the input tree, missed list/tuple/dict nesting, or silent fallback on unknown keys."""
    values = DerivedReference.values_for("ev", "garage", 3)
    original = {
        "index": {"$derived": "instance_index"},
        "nested": {"key": {"$derived": "instance_key"}, "keep": {"$param": "p"}},
        "list": [{"$derived": "instance_index"}, "plain"],
        "tuple": ({"$derived": "instance_key"},),
    }
    result = DerivedReference.substitute(original, values)
    assert result == {
        "index": 3,
        "nested": {"key": "garage", "keep": {"$param": "p"}},
        "list": [3, "plain"],
        "tuple": ("garage",),
    }
    assert original["index"] == {"$derived": "instance_index"}
    with pytest.raises(ValueError, match="unknown \\$derived placeholder 'bogus'"):
        DerivedReference.substitute({"$derived": "bogus"}, values)
    with pytest.raises(KeyError):
        DerivedReference.substitute({"$derived": "instance_index"}, {})


# ---------------------------------------------------------------------------- reader & library checks


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "snippet",
    [
        "preset: standard, config: {source_weight: {$derived: instance_index}, label: {$derived: instance_key}}",
        "preset: standard, config: {nested: {idx: {$derived: instance_index}, items: [{$derived: instance_key}]}}",
        "constructor: {build: {index: {$derived: instance_index}, key: {$derived: instance_key}}}",
    ],
    ids=["top-level-config", "nested-config", "constructor-args"],
)
def test_reader_and_schema_accept_valid_derived_placeholders(snippet: str) -> None:
    """Catches ``AssemblyReader`` or the assembly JSON schema rejecting valid ``$derived`` placeholders."""
    text = MINIMAL.replace("preset: standard}", snippet + "}")
    model, _lines = AssemblyReader.read_text(text, "test/derived_minimal.assembly.yaml")
    jsonschema.validate(yaml.safe_load(text), AssemblySchemaBuilder().build())
    assert "Device" in model.components


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("{$derived: unknown_name}", ("EF-70", "'unknown_name' is not a derived placeholder", "instance_index, instance_key")),
        ("{$derived: instance_idx}", ("EF-70", "Did you mean: instance_index", "instance_index, instance_key")),
        ("{$derived: '$derived'}", ("EF-70", "'$derived' is not a derived placeholder")),
        ("{$derived: 123}", ("EF-70", "a derived reference is written {$derived: <name>}, alone.")),
        ("{$derived: instance_index, extra: 1}", ("EF-70", "a derived reference is written {$derived: <name>}, alone.")),
    ],
    ids=["unknown", "typo-hint", "literal-key", "non-string", "extra-key"],
)
def test_reader_refuses_unknown_and_malformed_derived_placeholders_with_ef70(
    written: str, expected: tuple[str, ...]
) -> None:
    """Catches unknown or malformed ``$derived`` placeholders slipping past the reader or failing with the wrong code."""
    text = MINIMAL.replace("preset: standard}", f"preset: standard, config: {{a: {written}}}}}")
    with pytest.raises(EnergySystemFormatError) as refusal:
        AssemblyReader.read_text(text, "test/derived_minimal.assembly.yaml")
    message = str(refusal.value)
    for fragment in expected:
        assert fragment in message, f"{fragment!r} missing from {message!r}"


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "text",
    [
        site(Mocks.WEATHER, imports="pv: {assembly: pv/array, parameters: {tilt_in_degree: {$derived: instance_index}}}"),
        site(Mocks.WEATHER, imports="pv: {assembly: pv/array, instances: {east: {tilt_in_degree: {$derived: instance_key}}}}"),
        site(
            Mocks.WEATHER.replace(
                "}", ", ports: {extra: {partner: MockOccupancy, optional: {$derived: instance_index}}}}"
            )
        ),
    ],
    ids=["import-parameters", "instance-parameters", "site-port"],
)
def test_energy_system_file_refuses_derived_placeholders_with_ef70(text: str) -> None:
    """Catches ``$derived`` being accepted outside assembly member templates in an energy-system file."""
    with pytest.raises(EnergySystemFormatError, match="EF-70"):
        read_system(text)


@pytest.mark.assemblies
def test_library_checker_accepts_valid_derived_and_refuses_invalid_programmatic_derived() -> None:
    """Catches ``LibraryChecker`` flagging valid ``$derived`` (e.g. unit checks) or missing invalid programmatic ones."""
    valid_text = textwrap.dedent(
        f"""\
        schema_version: 6
        kind: assembly
        name: test/derived_valid
        components:
          Device:
            class: {Mocks.CLASSES}.MockBoiler
            preset: condensing
            config:
              installation_year: {{$derived: instance_index}}
        tests: {{bounds: [], monotone: []}}
        """
    )
    model, lines = AssemblyReader.read_text(valid_text, "test/derived_valid.assembly.yaml")
    valid_resolved = ResolvedAssembly("test/derived_valid", Path("test/derived_valid.assembly.yaml"), "0" * 64, model, lines)
    assert not LibraryChecker(valid_resolved).check()

    bad_entry = ComponentEntry(
        name="Device",
        class_path=f"{Mocks.CLASSES}.MockBoiler",
        preset="condensing",
        config={"a": {"$derived": "bogus"}, "b": {"$derived": 99}},
    )
    bad_model = AssemblyFile(
        name="test/derived_bad",
        components={"Device": MemberTemplate(entry=bad_entry, source_path=("components", "Device"))},
        tests=model.tests,
    )
    bad_resolved = ResolvedAssembly(
        "test/derived_bad",
        Path("test/derived_bad.assembly.yaml"),
        "0" * 64,
        bad_model,
        LineIndex.empty("test/derived_bad.assembly.yaml"),
    )
    problems = " | ".join(LibraryChecker(bad_resolved).check())
    assert "'bogus', which is not a derived placeholder" in problems
    assert "malformed $derived placeholder" in problems


# ---------------------------------------------------------------------------- expansion tests


def _derived_ev_library(tmp_path: Path) -> Library:
    """Temporary library with an assembly using ``$derived`` in top-level, nested, and constructor fields."""
    library = Library(tmp_path)
    library.add(
        "test/derived_ev",
        """\
        schema_version: 6
        kind: assembly
        name: test/derived_ev
        description: Multi-instance assembly exercising $derived in config, nested structures, and constructors.
        parameters:
          label_prefix:
            {type: string, default: "ev", description: Prefix beside derived values.}
        components:
          Battery:
            class: hisim.components.advanced_ev_battery_bslib.CarBattery
            preset: standard
            config:
              source_weight: {$derived: instance_index}
              name: {$derived: instance_key}
              nested:
                index: {$derived: instance_index}
                key: {$derived: instance_key}
                prefix: {$param: label_prefix}
              tags:
                - {$derived: instance_index}
                - {$derived: instance_key}
                - {$param: label_prefix}
          Loader:
            class: hisim.components.csvloader.CSVLoader
            constructor:
              for_csv_file:
                csv_filename: wind.csv
                column: {$derived: instance_index}
                loadtype: ELECTRICITY
                unit: WATT
                column_name: {$derived: instance_key}
                sep: ","
        tests: {bounds: [], monotone: []}
        """,
    )
    return library


@pytest.mark.assemblies
def test_single_instance_import_derives_index_one_and_import_key(tmp_path: Path) -> None:
    """Catches single-instance expansion without ``instances:`` failing to derive index 1 and the import key."""
    library = _derived_ev_library(tmp_path)
    flat, _record = expand_text(
        site(Mocks.WEATHER, imports="car: {assembly: test/derived_ev}"),
        library.resolver(),
    )
    battery_config = flat.components["car-Battery"].config
    assert battery_config["source_weight"] == 1
    assert battery_config["name"] == "car"
    assert battery_config["nested"] == {"index": 1, "key": "car", "prefix": "ev"}
    assert battery_config["tags"] == [1, "car", "ev"]
    loader_ctor = flat.components["car-Loader"].constructor
    assert loader_ctor is not None
    assert loader_ctor.arguments["column"] == 1
    assert loader_ctor.arguments["column_name"] == "car"


@pytest.mark.assemblies
def test_multi_instance_import_derives_one_based_declaration_order_and_instance_keys(tmp_path: Path) -> None:
    """Catches wrong numbering (0-based or sorted instead of declaration order) or wrong ``instance_key`` across instances."""
    library = _derived_ev_library(tmp_path)
    imports_text = textwrap.dedent(
        """\
        car:
          assembly: test/derived_ev
          instances:
            car_zeta: {label_prefix: "first"}
            car_alpha: {label_prefix: "second"}
            car_mid: {}
        """
    )
    flat, _record = expand_text(site(Mocks.WEATHER, imports=imports_text), library.resolver())

    expected = [
        ("car_zeta", 1, "first"),
        ("car_alpha", 2, "second"),
        ("car_mid", 3, "ev"),
    ]
    for instance_key, expected_index, expected_prefix in expected:
        battery_config = flat.components[f"car-{instance_key}-Battery"].config
        assert battery_config["source_weight"] == expected_index
        assert battery_config["name"] == instance_key
        assert battery_config["nested"] == {
            "index": expected_index,
            "key": instance_key,
            "prefix": expected_prefix,
        }
        assert battery_config["tags"] == [expected_index, instance_key, expected_prefix]
        loader_ctor = flat.components[f"car-{instance_key}-Loader"].constructor
        assert loader_ctor is not None
        assert loader_ctor.arguments["column"] == expected_index
        assert loader_ctor.arguments["column_name"] == instance_key


@pytest.mark.assemblies
def test_separate_imports_reset_instance_index_independently(tmp_path: Path) -> None:
    """Catches ``instance_index`` leaking across separate imports instead of counting per import."""
    library = _derived_ev_library(tmp_path)
    imports_text = textwrap.dedent(
        """\
        car_one: {assembly: test/derived_ev}
        car_two: {assembly: test/derived_ev}
        """
    )
    flat, _record = expand_text(site(Mocks.WEATHER, imports=imports_text), library.resolver())
    assert flat.components["car_one-Battery"].config["source_weight"] == 1
    assert flat.components["car_one-Battery"].config["name"] == "car_one"
    assert flat.components["car_two-Battery"].config["source_weight"] == 1
    assert flat.components["car_two-Battery"].config["name"] == "car_two"
