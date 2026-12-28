"""Tests for the ``$`` placeholders of an assembly: where one may stand, and what ``$derived`` becomes per instance."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, ClassVar, Dict, FrozenSet, Iterator, Optional, Tuple

import pytest

from hisim.config.base import AddressStep
from hisim.energy_system.assemblies.addresses import member_units
from hisim.energy_system.assemblies.parameters import select
from hisim.energy_system.assemblies.reader import AssemblyReader
from hisim.energy_system.assemblies.resolver import ResolvedAssembly
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.document import RawDocument
from hisim.energy_system.errors import EnergySystemErrorId, EnergySystemFormatError
from hisim.energy_system.imports_model import DerivedPlaceholder, ValuePlaceholder
from hisim.energy_system.loader import EnergySystemReader
from hisim.energy_system.rules.assemblies import LibraryChecker
from hisim.energy_system.source_lines import LineIndex
from tests.assemblies.helpers import EMPTY_CONTRACT, Library, Mocks, Real, expand_text, site

KeyPath = Tuple[Any, ...]


class Files:
    """One file of each kind that writes every block of its format, for putting a placeholder at each place in turn."""

    ASSEMBLY: ClassVar[str] = f"""\
schema_version: 6
kind: assembly
name: test/places
description: text
parameters:
  points: {{type: records, default: [{{a: 1}}], description: text}}
  power: {{type: float, unit: WATT, default: 1, values: [1, 2], range: {{min: 0, max: 5}}, description: text}}
  mode: {{type: enum, values: [x], default: x, description: text}}
constraints: [{{all_or_none_of: [power, mode]}}]
components:
  Boiler:
    class: {Mocks.CLASSES}.MockBoiler
    preset: condensing
    display: text
    config: {{a: 1, b: {{c: 2}}, d: [3]}}
    inputs: [Tank, {{$port: weather}}, {{input: x, from: Tank.y}}, {{from: Tank, tags: [t], weight: 1}}]
    sizing_sources: {{fact: Tank.fact}}
  Tank: {{class: {Mocks.CLASSES}.MockTank, constructor: {{build: {{a: 1, b: [2]}}}}}}
variants:
  kind:
    selected_by: mode
    options:
      first: {{when: [x], components: {{Heater: {{class: {Mocks.CLASSES}.MockHeater, config: {{a: 1}}}}}}}}
interface:
  needs: {{weather: {{into: [Boiler], partner: MockWeather, wires: {{x: y}}, active_when: {{mode: [x]}}}}}}
  provides: {{heat: {{output: Boiler.Heat, controllable: {{target_input: x}}}}}}
tests:
  day: "2021-01-01"
  partners: [Weather]
  bounds: [{{output: Boiler.Heat, unit: WATT, min: 0}}]
  monotone: [{{parameter: power, kpi: k, direction: increasing, applies_when: {{mode: [x]}}}}]
  expect: [{{kpi: k, min: 0}}]
"""

    ENERGY_SYSTEM: ClassVar[str] = f"""\
schema_version: 6
name: places
setup_kind: demo
description: text
components:
  Weather: {{class: {Mocks.CLASSES}.MockWeather, preset: standard, config: {{a: 1, b: {{c: [2]}}}}, order: 1}}
  Tank:
    class: {Mocks.CLASSES}.MockTank
    constructor: {{build: {{a: 1}}}}
    inputs: [Weather, {{$port: heat}}]
    sizing_sources: {{fact: Weather.fact}}
    ports: {{heat: {{partner: MockBoiler, optional: true}}}}
    optional-bind: {{heat: boiler}}
imports:
  boiler: {{assembly: test/places, parameters: {{power: 1, points: [{{a: 1}}]}}, quote: {{total: 1}}, bind: {{weather: Weather}}}}
  arrays: {{assembly: pv/array, instances: {{east: {{tilt: 1, installation_year: 2020, quote: {{total: 1}}}}}}}}
groups:
  extra: {{enabled: true, components: {{A: {{class: x.A, config: {{a: 1}}, constructor: {{build: {{a: 1}}}}}}}}}}
variants:
  choice: {{selected: one, options: {{one: {{components: {{B: {{class: x.B, config: {{a: 1}}}}}}}}}}}}
"""

    #: The places of the assembly file at which the expansion replaces a placeholder of either kind.
    VALUES: ClassVar[FrozenSet[KeyPath]] = frozenset(
        {
            ("components", "Boiler", "config", "a"),
            ("components", "Boiler", "config", "b"),
            ("components", "Boiler", "config", "b", "c"),
            ("components", "Boiler", "config", "d"),
            ("components", "Boiler", "config", "d", 0),
            ("components", "Tank", "constructor", "build", "a"),
            ("components", "Tank", "constructor", "build", "b"),
            ("components", "Tank", "constructor", "build", "b", 0),
            ("variants", "kind", "options", "first", "components", "Heater", "config", "a"),
        }
    )

    #: The place that takes a parameter alone.
    PRESET: ClassVar[KeyPath] = ("components", "Boiler", "preset")

    @classmethod
    def places(cls, value: Any, path: KeyPath = ()) -> Iterator[KeyPath]:
        """Yield the key path of every value of a document except its two header keys, which are read before the rest."""
        items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
        for key, item in items:
            if path or key not in ("schema_version", "kind"):
                yield path + (key,)
                yield from cls.places(item, path + (key,))

    @classmethod
    def with_value(cls, document: Dict[str, Any], path: KeyPath, value: Any) -> Dict[str, Any]:
        """Return a copy of a document with another value at one place."""
        changed = copy.deepcopy(document)
        block: Any = changed
        for key in path[:-1]:
            block = block[key]
        block[path[-1]] = value
        return changed

    @classmethod
    def refusal(cls, text: str, path: KeyPath, value: Any) -> Optional[EnergySystemFormatError]:
        """Return how the reader refuses a file with a value put at one place, or ``None`` when it reads it."""
        document = cls.with_value(RawDocument.parse_text(text, "file"), path, value)
        try:
            (AssemblyReader if text == cls.ASSEMBLY else EnergySystemReader).build(document, "file")
        except EnergySystemFormatError as error:
            return error
        return None


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("text", "placeholder", "accepted", "error_id"),
    [
        (Files.ASSEMBLY, {"$derived": "instance_index"}, Files.VALUES, EnergySystemErrorId.ASSEMBLY_SHAPE),
        (Files.ASSEMBLY, {"$param": "power"}, Files.VALUES | {Files.PRESET}, EnergySystemErrorId.ASSEMBLY_SHAPE),
        (Files.ASSEMBLY, {"$fact": "area"}, frozenset(), EnergySystemErrorId.NOT_IN_V1),
        (Files.ENERGY_SYSTEM, {"$derived": "instance_index"}, frozenset(), EnergySystemErrorId.ASSEMBLY_SHAPE),
        (Files.ENERGY_SYSTEM, {"$param": "power"}, frozenset(), EnergySystemErrorId.ASSEMBLY_SHAPE),
        (Files.ENERGY_SYSTEM, {"$fact": "area"}, frozenset(), EnergySystemErrorId.NOT_IN_V1),
    ],
    ids=["assembly-derived", "assembly-param", "assembly-fact", "system-derived", "system-param", "system-fact"],
)
def test_a_placeholder_is_read_where_it_is_replaced_and_refused_at_every_other_place(
    text: str, placeholder: Dict[str, str], accepted: FrozenSet[KeyPath], error_id: EnergySystemErrorId
) -> None:
    """Catches a place at which a placeholder is neither replaced nor refused and would reach a configuration as it is."""
    places = list(Files.places(RawDocument.parse_text(text, "file")))
    assert accepted <= set(places)
    for path in places:
        refusal = Files.refusal(text, path, placeholder)
        outcome = None if refusal is None else (refusal.error_id, refusal.location)
        expected = None if path in accepted else (error_id, ".".join(["file", *map(str, path)]))
        assert outcome == expected, path


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("placeholder", "expected"),
    [({"$derived": name.value}, {"instance_index": 2, "instance_key": "AUTO"}[name.value]) for name in DerivedPlaceholder]
    + [({"$param": "power"}, 1), ({"$param": "mode"}, "x")],
    ids=str,
)
def test_an_accepted_placeholder_becomes_its_value_at_every_place(placeholder: Dict[str, str], expected: Any) -> None:
    """Catches a place that is read and not replaced, a derived name without a value, or the key ``AUTO`` taken for "not stated"."""
    document = RawDocument.parse_text(Files.ASSEMBLY, "file")
    for path in sorted(Files.VALUES | ({Files.PRESET} if placeholder == {"$param": "mode"} else set()), key=str):
        model = AssemblyReader.build(Files.with_value(document, path, placeholder), "file")
        assembly = ResolvedAssembly("test/places", Path("file"), "", model, LineIndex.empty("file"))
        step = AddressStep("import_key", "AUTO")
        units, refused = member_units(assembly, select(model, "file", {}, "import"), step, assembly.lines.location(), instance_index=2)
        assert not refused
        block: Any = {unit.entry.name: unit.entry for unit in units}[path[path.index("components") + 1]].model_dump()
        *keys, last = path[path.index("components") + 2:]
        block = block | {"constructor": {"build": (block["constructor"] or {}).get("arguments")}}
        for key in keys:
            block = block[key]
        assert block[last] == expected, path


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "value",
    [{"$derived": "instance_idx"}, {"$derived": 1}, {"$derived": "instance_index", "extra": 1}, {"$param": 1}, {"$param": "power", "extra": 1}],
    ids=["unknown-name", "number", "second-key", "param-number", "param-second-key"],
)
def test_an_unknown_or_malformed_placeholder_is_refused_where_it_stands(value: Dict[str, Any]) -> None:
    """Catches a name outside the list, a name that is no text or a second key being kept as a value."""
    path = ("components", "Boiler", "config", "a")
    refusal = Files.refusal(Files.ASSEMBLY, path, value)
    assert refusal is not None
    assert (refusal.error_id, refusal.location) == (EnergySystemErrorId.ASSEMBLY_SHAPE, ".".join(("file",) + path))


@pytest.mark.assemblies
def test_every_placeholder_of_a_tree_is_found_with_its_path_and_the_tree_is_replaced_in_a_copy() -> None:
    """Catches a placeholder missed in a list, a tuple or beside a malformed one, one kind read as the other, or a changed input."""
    tree = {"a": {"$derived": "index"}, "b": [1, ({"$param": "index"},)], "c": {"d": "index"}}
    assert list(ValuePlaceholder.walk(tree)) == [
        ValuePlaceholder("$derived", "index", ("a",)),
        ValuePlaceholder("$param", "index", ("b", "1", "0")),
    ]
    assert list(ValuePlaceholder.parameters(tree)) == [("index", ("b", "1", "0"))]
    before = copy.deepcopy(tree)
    values: Dict[str, Dict[str, Any]] = {"$derived": {"index": 2}, "$param": {"index": "p"}}
    assert ValuePlaceholder.substitute(tree, values) == {"a": 2, "b": [1, ("p",)], "c": {"d": "index"}}
    assert tree == before
    malformed = {"e": {"$param": "index"}, "$derived": 1, "$param": "index"}
    assert list(ValuePlaceholder.walk(malformed)) == [ValuePlaceholder("$derived", None), ValuePlaceholder("$param", "index", ("e",))]
    for unknown in (malformed, {"$param": "other"}, {"$fact": "index"}):
        with pytest.raises(ValueError, match="No value is known"):
            ValuePlaceholder.substitute(unknown, {"$param": {"index": 1, "None": 1}, "$derived": {"index": 1, "None": 1}})


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("member", "refused_place"),
    [
        (f"{{class: {Mocks.CLASSES}.MockBoiler, config: {{installation_year: {{$derived: instance_index}}}}}}", None),
        (f"{{class: {Mocks.CLASSES}.MockOccupancy, config: {{residents: {{$derived: instance_index}}}}}}", "config.residents"),
        (f"{{class: {Mocks.CLASSES}.MockBoiler, config: {{efficiency: {{$derived: instance_index}}}}}}", "config.efficiency"),
        (f"{{class: {Mocks.CLASSES}.MockBoiler, config: {{power_in_watt: {{$derived: instance_index}}}}}}", "config.power_in_watt"),
        (f"{{class: {Mocks.CLASSES}.MockBoiler, config: {{installation_year: {{a: {{$derived: instance_index}}}}}}}}", "config.installation_year.a"),
        ("{class: hisim.components.csvloader.CSVLoader, constructor: {for_csv_file: {column: {$derived: instance_index}}}}", None),
        ("{class: hisim.components.csvloader.CSVLoader, constructor: {for_csv_file: {multiplier: {$derived: instance_index}}}}", "constructor.multiplier"),
    ],
    ids=["whole-number", "whole-number-with-unit", "share", "power", "inside-a-field", "whole-number-argument", "decimal-argument"],
)
def test_the_library_check_lets_the_instance_index_feed_only_a_whole_number_without_a_unit(
    tmp_path: Path, member: str, refused_place: Optional[str]
) -> None:
    """Catches the position of an instance being taken for a power or a share, or refused where a plain whole number stands."""
    library = Library(tmp_path)
    library.add("test/unit", f"schema_version: 6\nkind: assembly\nname: test/unit\ncomponents:\n  Member: {member}\n{EMPTY_CONTRACT}")
    found = LibraryChecker(library.resolver().resolve("test/unit", "test")).check()
    assert len(found) == (0 if refused_place is None else 1)
    assert all(EnergySystemErrorId.PARAMETER_UNIT_MISMATCH.value in problem and f"'{refused_place}'" in problem for problem in found)


@pytest.mark.assemblies
def test_each_electric_car_of_an_import_carries_its_position_as_the_weight_of_its_components() -> None:
    """Catches two cars of one import sharing a weight, a count from 0 or by name, or a first car whose default is written out."""
    driving = "Driving: {class: hisim.components.car_driving.CarDriving, config: {occupancy_name: Household, household_position: 1, car_name: any}}"
    imports = (
        "car: {assembly: mobility/electric_car, instances: {zeta: {}, alpha: {}}, bind: {driving: Driving}}\n"
        "van: {assembly: mobility/electric_car, bind: {driving: Driving}}\n"
        "grid: {assembly: supply/electricity_grid}"
    )
    flat, _record = expand_text(site(Real.OCCUPANCY, driving, imports=imports))
    written = {
        import_and_instance: [
            flat.components[f"{import_and_instance}-{member}"].config.get("source_weight")
            for member in ("Car", "CarBattery", "L1EVChargeControl")
        ]
        for import_and_instance in ("car-zeta", "car-alpha", "van")
    }
    assert written == {"car-zeta": [None] * 3, "car-alpha": [2] * 3, "van": [None] * 3}


@pytest.mark.assemblies
def test_the_instance_key_reaches_a_nested_config_value_and_a_constructor_argument(tmp_path: Path) -> None:
    """Catches a key not replaced below a field or in an argument, a value written beside it lost, or an import without its own key."""
    library = Library(tmp_path)
    library.add(
        "test/keys",
        f"""\
schema_version: 6
kind: assembly
name: test/keys
components:
  Charger:
    class: hisim.components.controller_l1_generic_ev_charge.L1Controller
    config:
      charging_station_set: {{Name: {{$derived: instance_key}}, Guid: {{StrVal: 78dae308-24c4-45cc-8bdf-b001d61f45c2}}}}
      lower_threshold_charging_power_in_watt: 1100.0
      battery_set_soc: 0.4
  Profile:
    class: hisim.components.csvloader.CSVLoader
    constructor:
      for_csv_file: {{csv_filename: wind.csv, column: {{$derived: instance_index}}, loadtype: ELECTRICITY, unit: WATT, column_name: {{$derived: instance_key}}}}
{EMPTY_CONTRACT}""",
    )
    imports = "many: {assembly: test/keys, instances: {b: {}, a: {}}}\none: {assembly: test/keys}"
    flat, _record = expand_text(site(Mocks.WEATHER, imports=imports), library.resolver())
    validate_classes(flat)
    for name, index, key in (("many-b", 1, "b"), ("many-a", 2, "a"), ("one", 1, "one")):
        constructor = flat.components[f"{name}-Profile"].constructor
        assert constructor is not None
        assert (constructor.arguments["column"], constructor.arguments["column_name"]) == (index, key)
        assert flat.components[f"{name}-Charger"].config == {
            "charging_station_set": {"Name": key, "Guid": {"StrVal": "78dae308-24c4-45cc-8bdf-b001d61f45c2"}},
            "lower_threshold_charging_power_in_watt": 1100.0,
            "battery_set_soc": 0.4,
        }
