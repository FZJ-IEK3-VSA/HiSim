"""The v1 format: round trips, the cut constructs refused by name, part-2 constructs read and refused, the schemas."""

from __future__ import annotations

import textwrap
from pathlib import Path

import jsonschema
import pydantic
import pytest
import yaml

from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.reader import AssemblyReader
from hisim.energy_system.assemblies.schema import AssemblySchemaBuilder, assembly_schema_is_current
from hisim.energy_system.errors import EnergySystemError, EnergySystemFormatError
from hisim.energy_system.imports_model import (
    BindingVerbs,
    ImportEntry,
    InstallationYearBounds,
    InstanceEntry,
    Port,
    PortKind,
)
from hisim.energy_system.loader import dump_energy_system, parse_energy_system
from tests.assemblies.helpers import EMPTY_CONTRACT, Library, Mocks, Real, read_system, site

#: A group's component carrying ``order:``, which only a top-level entry or an import may.
ORDERED_OCCUPANCY = Mocks.OCCUPANCY.replace("}", ", order: 1}")

#: A minimal assembly every refusal test changes in one place.
MINIMAL = f"""\
schema_version: 6
kind: assembly
name: test/minimal
components:
  Device: {{class: {Mocks.CLASSES}.MockWeather, preset: standard}}
{EMPTY_CONTRACT}"""


def read_assembly(text: str) -> None:
    """Reads an assembly text."""
    AssemblyReader.read_text(textwrap.dedent(text), "test/minimal.assembly.yaml")


@pytest.mark.assemblies
def test_a_file_round_trips_with_its_imports_verbs_ports_and_placeholders() -> None:
    """Catches the emitter dropping or moving a block the reader reads (imports, verbs, ports, a placeholder)."""
    model = parse_energy_system(Mocks.HOUSE)
    text = dump_energy_system(model)
    again = parse_energy_system(text)
    assert again == model and dump_energy_system(again) == text
    assert yaml.safe_load(text)["components"]["Monitor"]["inputs"] == [{"$port": "tank"}, "Ems"]
    assert model.components["Monitor"].placeholders[0].position == 0
    assert model.imports["pv"].instances is not None and model.imports["pv"].instances["west"].installation_year == 2026
    assert model.imports["tank"].verbs.bind == {"heat": "heater.heat"}


@pytest.mark.assemblies
@pytest.mark.parametrize("version", [3, 4, 5])
def test_an_assembly_file_of_an_older_version_is_refused_with_the_reason(version: int) -> None:
    """Catches an assembly written before the renames being read, or refused without saying why."""
    with pytest.raises(EnergySystemFormatError, match="EF-01") as refusal:
        read_assembly(MINIMAL.replace("schema_version: 6", f"schema_version: {version}"))
    message = str(refusal.value)
    assert f"declares schema_version {version}" in message and "reads schema_version 6" in message
    assert "renamed" in message and "written anew" in message


@pytest.mark.assemblies
@pytest.mark.parametrize("imports_block", ["", "imports: {}\n"], ids=["no imports", "empty imports"])
def test_a_verb_in_a_file_without_imports_is_judged_and_not_dropped(imports_block: str) -> None:
    """Catches a file without imports skipping the expansion, so that a verb naming no port is dropped without a word."""
    entry = Mocks.WEATHER.replace("}", ", bind: {a: b}}")
    model = read_system(f"schema_version: 6\nname: x\nsetup_kind: demo\ncomponents:\n  {entry}\n{imports_block}")[0]
    assert model.needs_expansion()
    with pytest.raises(EnergySystemError, match="EF-7"):
        expand_imports(model)


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("addition", "expected"),
    [("", False), (", order: 1", True), (", observes: declared", True), (", none: [heat]", True), (", inputs: [{$port: heat}]", True)],
)
def test_a_file_without_imports_needs_the_expansion_for_what_only_the_expansion_reads(addition: str, expected: bool) -> None:
    """Catches one of the keys being read into the entry while the file still counts as having nothing to expand."""
    model = read_system(site(Mocks.WEATHER.replace("}", addition + "}")))[0]
    assert model.needs_expansion() is expected
    if not expected:
        assert expand_imports(model)[0] is model


@pytest.mark.assemblies
def test_a_verb_on_a_component_of_a_group_is_refused() -> None:
    """Catches the keys of a top-level entry being read on a group's entry, which the expansion never looks at."""
    entry = Mocks.WEATHER.replace("}", ", bind: {a: b}}")
    with pytest.raises(EnergySystemFormatError, match="EF-18"):
        read_system(f"schema_version: 6\nname: x\nsetup_kind: demo\ngroups:\n  g:\n    enabled: true\n    components:\n      {entry}\n")


@pytest.mark.assemblies
def test_an_authored_hyphenated_name_is_refused() -> None:
    """Catches the address separator being admitted in a name nobody's expansion produced."""
    with pytest.raises(EnergySystemFormatError, match="EF-08"):
        read_system(site(Mocks.WEATHER.replace("Weather:", "pv-east-PVSystem:", 1)))


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("construct", "text"),
    [
        ("imports", MINIMAL + "imports: {inner: {assembly: pv/array}}\n"),
        ("presets", MINIMAL + "presets: {standard: {}}\n"),
        ("from", MINIMAL + "interface: {needs: {demand: {from: tank.hot_water_demand}}}\n"),
        ("internal", MINIMAL + "interface: {internal: {link: {bind: [a, b]}}}\n"),
        ("actuates", MINIMAL + "interface: {actuates: {priorities: []}}\n"),
        ("export", MINIMAL + "interface: {provides: {peak: {fact: pv_peak_power_in_watt, export: true}}}\n"),
        ("order", MINIMAL.replace("preset: standard}", "preset: standard, order: 1}")),
        ("$switch", MINIMAL.replace("preset: standard}", "preset: standard, config: {a: {$switch: x, y: 1}}}")),
        ("$fact", MINIMAL.replace("preset: standard}", "preset: standard, config: {a: {$fact: area}}}")),
        ("$derived", MINIMAL.replace("preset: standard}", "preset: standard, config: {a: {$derived: x}}}")),
        ("at_most_one_of", MINIMAL + "constraints: [{at_most_one_of: [a, b]}]\n"),
        ("requires", MINIMAL + "constraints: [{requires: {a: [b]}}]\n"),
        ("priorities", MINIMAL + "parameters: {priorities: {type: string, default: x, description: d}}\n"),
        ("preset", MINIMAL.replace("monotone: []}", "monotone: [], expect: [{preset: x, kpi: k, min: 0}]}")),
    ],
)
def test_every_cut_construct_of_an_assembly_is_refused_by_name(construct: str, text: str) -> None:
    """Catches a construct D26 cut being read as an unknown key, or worse, accepted and ignored."""
    with pytest.raises(EnergySystemFormatError, match="EF-73") as refusal:
        read_assembly(text)
    assert f"'{construct}'" in str(refusal.value) and "D26" in str(refusal.value)


@pytest.mark.assemblies
def test_a_monotone_condition_is_read_and_a_malformed_one_is_refused() -> None:
    """Catches ``applies_when`` of a monotone entry being dropped, or a value that is no list being accepted.

    The condition is read like a port's ``required_when``: a parameter to a non-empty list of values, kept as
    written; the schema an editor validates against admits the same shape.
    """
    entry = "{parameter: a, kpi: k, direction: decreasing, applies_when: {b: [none]}}"
    text = MINIMAL.replace("monotone: []}", f"monotone: [{entry}]}}")
    model, _lines = AssemblyReader.read_text(text, "test/minimal.assembly.yaml")
    jsonschema.validate(yaml.safe_load(text), AssemblySchemaBuilder().build())
    assert model.tests is not None and dict(model.tests.monotone[0].applies_when) == {"b": ("none",)}
    with pytest.raises(EnergySystemFormatError, match="a non-empty list of values"):
        read_assembly(text.replace("applies_when: {b: [none]}", "applies_when: {b: none}"))


@pytest.mark.assemblies
def test_a_constraint_is_read_with_its_kind() -> None:
    """Catches the constraint list losing its kinds: both are read, in written order, each with its parameters."""
    text = MINIMAL + "constraints: [{all_or_none_of: [a, b]}, {exactly_one_of: [c, d]}]\n"
    model, _lines = AssemblyReader.read_text(text, "test/minimal.assembly.yaml")
    jsonschema.validate(yaml.safe_load(text), AssemblySchemaBuilder().build())
    assert [constraint.text for constraint in model.constraints] == ["all_or_none_of [a, b]", "exactly_one_of [c, d]"]
    assert model.all_or_none_of == (("a", "b"),) and model.exactly_one_of == (("c", "d"),)


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ("{all_or_none_of: [a, b], exactly_one_of: [c, d]}", "exactly one of the keys"),
        ("{all_or_none_of: [a]}", "two or more parameters"),
        ("{all_or_none_of: a}", "two or more parameters"),
        ("{all_or_none_of: [a, a]}", "each named once"),
        ("{exactly_one_of: [a, b, a]}", "each named once"),
    ],
)
def test_a_malformed_all_or_none_of_is_refused(block: str, expected: str) -> None:
    """Catches one item carrying two constraints, or a constraint naming fewer than two parameters or one twice.

    ``[a, a]`` would be an all_or_none_of that never fires: its one member is always all stated or none.

    The reader refuses each, and the schema an editor validates against does too.
    """
    text = MINIMAL + f"constraints: [{block}]\n"
    with pytest.raises(EnergySystemFormatError) as refusal:
        read_assembly(text)
    assert expected in str(refusal.value)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(yaml.safe_load(text), AssemblySchemaBuilder().build())


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("construct", "text"),
    [
        ("preset", site(Mocks.WEATHER, imports="pv: {assembly: pv/array, preset: south}")),
        ("order", site(Mocks.WEATHER, imports="pv: {assembly: pv/array, instances: {east: {order: 1}}}")),
        (
            "order",
            site(Mocks.WEATHER) + f"groups:\n  extra:\n    enabled: true\n    components: {{{ORDERED_OCCUPANCY}}}\n",
        ),
        ("actuates", site(Mocks.WEATHER, imports="pv: {assembly: pv/array, actuates: {}}")),
        (
            "$switch",
            site(Mocks.WEATHER, imports="pv: {assembly: pv/array, parameters: {tilt_in_degree: {$switch: a}}}"),
        ),
        ("preset", site(Mocks.WEATHER, imports="pv: {assembly: pv/array, instances: {east: {preset: south}}}")),
    ],
)
def test_every_cut_construct_of_an_energy_system_file_is_refused_by_name(construct: str, text: str) -> None:
    """Catches ``order:`` off a top-level entry or import, an import preset or ``$switch`` slipping through."""
    with pytest.raises(EnergySystemFormatError, match="EF-73") as refusal:
        read_system(text)
    assert f"'{construct}'" in str(refusal.value)


@pytest.mark.assemblies
@pytest.mark.parametrize("value", ["first", "true", "1.5", "[1]"])
def test_an_order_that_is_no_integer_is_refused(value: str) -> None:
    """Catches ``order: true`` or ``order: 1.5`` being read as a position."""
    with pytest.raises(EnergySystemFormatError, match="EF-07") as refusal:
        read_system(site(Mocks.WEATHER, imports=f"pv: {{assembly: pv/array, order: {value}}}"))
    assert "imports.pv.order" in str(refusal.value)


@pytest.mark.assemblies
def test_a_port_both_optional_and_required_when_is_refused() -> None:
    """Catches ``optional: true`` being silently ignored on a port that also states ``required_when``."""
    port = "    weather: {into: [Device], partner: MockWeather, optional: true, required_when: {fitted: [true]}}\n"
    with pytest.raises(EnergySystemFormatError, match="EF-70") as refusal:
        read_assembly(MINIMAL + "interface:\n  needs:\n" + port)
    for name in ("weather", "optional: true", "required_when", "active_when"):
        assert name in str(refusal.value)


@pytest.mark.assemblies
def test_an_electricity_need_may_name_no_consuming_outputs_a_fuel_need_must() -> None:
    """Electricity has no link, so its need may name no outputs (D32); a fuel's need still names the feeds it lands.

    Catches the relaxation reaching the fuels, whose consumers' feeds land in the meter, and the reader and the
    schema an editor validates against disagreeing on either case.
    """
    electricity = MINIMAL + "interface:\n  needs:\n    grid: {carrier: electricity, optional: true}\n"
    read_assembly(electricity)
    jsonschema.validate(yaml.safe_load(electricity), AssemblySchemaBuilder().build())
    model, _ = AssemblyReader.read_text(electricity, "test/minimal.assembly.yaml")
    assert model.ports["grid"].kind == PortKind.CARRIER and model.ports["grid"].outputs == ()

    gas = MINIMAL + "interface:\n  needs:\n    fuel: {carrier: natural_gas}\n"
    with pytest.raises(EnergySystemFormatError, match="EF-07") as refusal:
        read_assembly(gas)
    assert "interface.needs.fuel.outputs" in str(refusal.value)
    assert "a non-empty list of consuming outputs" in str(refusal.value)
    with pytest.raises(jsonschema.ValidationError, match="'outputs' is a required property"):
        jsonschema.validate(yaml.safe_load(gas), AssemblySchemaBuilder().build())


@pytest.mark.assemblies
def test_the_verbs_model_refuses_a_port_under_two_verbs() -> None:
    """Catches a verbs model built in code holding a port the reader would refuse, which then dumps a bad file."""
    with pytest.raises(pydantic.ValidationError, match="the ports p carry two verbs"):
        BindingVerbs(bind={"p": "Heater"}, none=("p",))


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("beside", "field"),
    [
        ({"parameters": {"azimuth_in_degree": 90}}, "parameters"),
        ({"installation_year": 2025}, "installation_year"),
        ({"quote": {"source": "mock"}}, "quote"),
    ],
    ids=lambda value: value if isinstance(value, str) else "case",
)
def test_the_import_model_refuses_instances_beside_import_level_fields(beside: dict, field: str) -> None:
    """Catches a programmatic ImportEntry that the reader refuses and that would silently lose its import-level field."""
    instances = {"east": InstanceEntry(name="east")}
    valid = ImportEntry(name="pv", assembly="mock/labelled_array", instances=instances)
    assert valid.to_document() == {"assembly": "mock/labelled_array", "instances": {"east": {}}}
    with pytest.raises(pydantic.ValidationError, match=f"instances.*{field}.*each instance states its own"):
        ImportEntry(name="pv", assembly="mock/labelled_array", instances=instances, **beside)


@pytest.mark.assemblies
@pytest.mark.parametrize("reserved", ImportEntry.RESERVED_KEYS)
@pytest.mark.parametrize("factory", ["instance", "import"])
def test_the_model_refuses_reserved_keys_as_ordinary_parameters(factory: str, reserved: str) -> None:
    """Catches two contradictory years in one entry, which to_document would silently collapse into one."""
    with pytest.raises(pydantic.ValidationError, match=f"reserved.*{reserved}.*cannot also be a parameter"):
        if factory == "instance":
            InstanceEntry(name="east", parameters={reserved: 2025})
        else:
            ImportEntry(name="pv", assembly="mock/labelled_array", parameters={reserved: 2025})


@pytest.mark.assemblies
@pytest.mark.parametrize("reserved", ImportEntry.RESERVED_KEYS)
def test_the_reader_refuses_reserved_keys_inside_import_parameters(reserved: str) -> None:
    """Catches a reserved field written inside parameters, bypassing the import or instance reserved field."""
    with pytest.raises(EnergySystemFormatError, match=f"reserved.*{reserved}.*cannot also be a parameter"):
        read_system(site(imports=f"pv: {{assembly: pv/array, parameters: {{{reserved}: 2025}}}}"))


@pytest.mark.assemblies
def test_the_import_model_refuses_an_explicitly_empty_instances_mapping() -> None:
    """Catches an import that serializes to a document the reader refuses and expands to no members."""
    with pytest.raises(pydantic.ValidationError, match="empty instances mapping.*at least one instance"):
        ImportEntry(name="pv", assembly="mock/labelled_array", instances={})


@pytest.mark.assemblies
@pytest.mark.parametrize("year", [0, -1, 199, InstallationYearBounds.MINIMUM - 1, InstallationYearBounds.MAXIMUM + 1])
@pytest.mark.parametrize("form", ["import", "instance"])
def test_an_implausible_installation_year_is_refused_in_the_file_and_the_model(form: str, year: int) -> None:
    """Catches a typo year silently selecting the 1970s boiler row instead of failing loudly."""
    if form == "import":
        text = site(imports=f"boiler: {{assembly: test/boiler_and_controller, installation_year: {year}}}")
        with pytest.raises(pydantic.ValidationError, match="installation_year.*outside"):
            ImportEntry(name="boiler", assembly="test/boiler_and_controller", installation_year=year)
    else:
        text = site(
            imports=(
                "boiler:\n"
                "  assembly: test/boiler_and_controller\n"
                f"  instances:\n    old: {{installation_year: {year}}}\n"
            )
        )
        with pytest.raises(pydantic.ValidationError, match="installation_year.*outside"):
            InstanceEntry(name="old", installation_year=year)
    with pytest.raises(EnergySystemFormatError, match=f"installation year {year} lies outside"):
        read_system(text)


@pytest.mark.assemblies
@pytest.mark.parametrize("year", [InstallationYearBounds.MINIMUM, 1950, 2026, InstallationYearBounds.MAXIMUM])
def test_a_plausible_installation_year_is_read_at_every_boundary(year: int) -> None:
    """Catches a range check that refuses the endpoints or a plausible old or planned year."""
    model = read_system(site(imports=f"boiler: {{assembly: test/boiler_and_controller, installation_year: {year}}}"))[0]
    assert model.imports["boiler"].installation_year == year


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("fields", "names"),
    [
        ({"kind": PortKind.PROVIDED}, ("provided port 'x'", "None", "Member.Output")),
        ({"kind": PortKind.PROVIDED, "output": "Heater"}, ("provided port 'x'", "'Heater'")),
        ({"kind": PortKind.NEED, "partner": ("MockTank",)}, ("need 'x'", "no member")),
        ({"kind": PortKind.NEED, "into": ("Tank",)}, ("need 'x'", "no partner class")),
    ],
)
def test_the_port_model_refuses_a_shape_its_kind_does_not_have(fields: dict, names: tuple) -> None:
    """Catches a provided port without ``Member.Output`` or a need without members or partner, built in code."""
    with pytest.raises(pydantic.ValidationError) as refusal:
        Port(name="x", section="needs", **fields)
    for name in names:
        assert name in str(refusal.value)


@pytest.mark.assemblies
def test_every_port_kind_is_read_with_the_fields_it_lowers_by(tmp_path: Path) -> None:
    """Catches a circuit, carrier, fact or observer port, ``controllable`` or ``observes:`` read without its fields."""
    library = Library(tmp_path)
    library.add(
        "test/kinds",
        f"""\
        schema_version: 6
        kind: assembly
        name: test/kinds
        components:
          Device:
            class: {Mocks.CLASSES}.MockBoiler
            preset: condensing
            inputs: [{{$port: space_heating}}]
          Meter:
            class: {Mocks.CLASSES}.MockGasMeter
            preset: standard
            inputs: [{{$port: connection}}]
        interface:
          needs:
            fuel: {{carrier: natural_gas, outputs: [Device.FuelUse]}}
            area: {{fact: pv_peak_power_in_watt, many: true, into: [Device]}}
          provides:
            power: {{output: Device.ThermalPowerDhw, controllable: {{target_input: Setpoint, optional: true}}}}
            space_heating: {{circuit: space_heating, member: [Device]}}
            connection: {{carrier: natural_gas, meter: Meter}}
          observes:
            flows: {{into: [Meter], default: [{{component_type: [PV, BATTERY]}}, {{output: FuelUse}}]}}
        tests:
          bounds: []
          monotone: []
        """,
    )
    model = library.resolver().resolve("test/kinds", "test").model
    ports = model.ports
    assert (ports["fuel"].carrier, ports["fuel"].outputs, ports["fuel"].members) == (
        "natural_gas",
        ("Device.FuelUse",),
        ("Device",),
    )
    assert (ports["area"].fact, ports["area"].many, ports["area"].into) == ("pv_peak_power_in_watt", True, ("Device",))
    assert ports["power"].controllable == {"target_input": "Setpoint", "optional": True}
    assert (ports["space_heating"].circuit, ports["space_heating"].members) == ("space_heating", ("Device",))
    assert (ports["connection"].meter, ports["connection"].is_fuel_provision) == ("Meter", True)
    assert ports["flows"].selection is not None
    assert ports["flows"].selection.text() == "[{component_type: PV, BATTERY}, {output: FuelUse}]"
    text = site(Mocks.WEATHER, imports="later: {assembly: pv/array, observes: [{component_type: PV}]}")
    observes = read_system(text)[0].imports["later"].observes
    assert observes is not None and observes.to_document() == [{"component_type": ["PV"]}]
    entry_text = site(Mocks.WEATHER.replace("}", ", observes: [{flow: HEAT_TO_BUILDING}]}"))
    entry_model = read_system(entry_text)[0]
    entry_observes = entry_model.components["Weather"].observes
    assert entry_observes is not None and entry_observes.to_document() == [{"flow": ["HEAT_TO_BUILDING"]}]
    assert parse_energy_system(dump_energy_system(entry_model)) == entry_model


@pytest.mark.assemblies
def test_an_observes_placeholder_is_refused_since_selected_feeds_follow_the_observers_inputs() -> None:
    """Catches ``{$observes: …}`` read as an input item: a selection lands after the observer's own items."""
    text = site(Mocks.WEATHER.replace("}", ", inputs: [{$observes: flows}]}"))
    with pytest.raises(EnergySystemFormatError, match="EF-70") as refusal:
        read_system(text)
    assert "an observer's selected feeds follow its own inputs" in str(refusal.value)


@pytest.mark.assemblies
def test_both_committed_schemas_are_current() -> None:
    """Catches a reader change that the committed assembly schema does not follow (``hisim energy-system schema``)."""
    assert assembly_schema_is_current(), "run `hisim energy-system schema` and commit both schema files"


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "path",
    sorted(Real.LIBRARY.rglob("*.assembly.yaml")) + sorted(Mocks.ROOT.rglob("*.assembly.yaml")),
    ids=lambda path: f"{path.parent.name}/{path.stem.removesuffix('.assembly')}",
)
def test_every_assembly_of_both_libraries_validates_against_the_assembly_schema(path: Path) -> None:
    """Catches the assembly schema refusing a file the reader accepts, in the real library or among the mocks."""
    jsonschema.validate(yaml.safe_load(path.read_text(encoding="utf-8")), AssemblySchemaBuilder().build())


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "extra",
    [
        "presets: {standard: {}}\n",
        "imports: {inner: {assembly: pv/array}}\n",
        "constraints: [{requires: {a: [b]}}]\n",
    ],
)
def test_the_assembly_schema_admits_no_cut_construct(extra: str) -> None:
    """Catches the assembly schema admitting what the v1 reader refuses."""
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(yaml.safe_load(MINIMAL + extra), AssemblySchemaBuilder().build())


@pytest.mark.assemblies
@pytest.mark.parametrize("reserved", ImportEntry.RESERVED_KEYS)
def test_the_assembly_schema_refuses_reserved_parameter_names(reserved: str) -> None:
    """Catches the published assembly schema accepting parameters the runtime library check refuses."""
    text = MINIMAL + f"parameters: {{{reserved}: {{type: string, default: x, description: d}}}}\n"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(yaml.safe_load(text), AssemblySchemaBuilder().build())
