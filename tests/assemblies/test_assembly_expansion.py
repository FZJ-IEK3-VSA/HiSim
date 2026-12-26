"""The expansion of imports: byte identity, idempotency, addresses, parameters, variants, the record."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from hisim.components.building import BuildingConfig
from hisim.config import AddressStep, ComponentID, DisplayConfig
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.errors import EnergySystemAssemblyError, EnergySystemFormatError
from hisim.energy_system.loader import dump_energy_system, parse_energy_system
from hisim.energy_system.model import AggregatorFeed, DefaultInputs, ExplicitWire
from hisim.energy_system.source_lines import LineIndex
from hisim.postprocessing.kpi_computation.kpi_structure import KpiAddressStep, KpiSource
from tests.assemblies.helpers import Library, Mocks, Real, both_libraries, build_text, expand_text, imports, site

REPOSITORY = Path(__file__).resolve().parents[2]
HEATER = "heater: {assembly: mock/variant_heater"


def expand_house():
    """The mock house, expanded against the mock library."""
    model = parse_energy_system(Mocks.HOUSE)
    lines = LineIndex.from_text(Mocks.HOUSE.read_text(encoding="utf-8"), Mocks.HOUSE.name)
    return expand_imports(model, both_libraries(), lines=lines)


#: Every committed energy-system file that imports nothing; a composed file is checked by its gate
#: (``tests/assemblies/test_twin_gates.py``).
FLAT_FILES = [
    path
    for path in sorted((REPOSITORY / "energy_systems").rglob("*.energy_system.yaml"))
    if not parse_energy_system(path).imports
]


@pytest.mark.assemblies
@pytest.mark.parametrize("path", FLAT_FILES, ids=lambda path: path.name)
def test_every_committed_file_expands_to_itself(path: Path) -> None:
    """Catches the expansion touching a file that imports nothing: it must be the very same object."""
    model = parse_energy_system(path)
    expanded, record = expand_imports(model, AssemblyResolver(()))
    assert expanded is model and record.is_empty
    assert dump_energy_system(expanded) == dump_energy_system(parse_energy_system(path))


@pytest.mark.assemblies
def test_the_expansion_is_idempotent() -> None:
    """Catches a second expansion changing the flat file the first one produced."""
    flat, _record = expand_house()
    again, record = expand_imports(flat, both_libraries())
    assert again is flat and record.is_empty and flat.schema_version == 6


@pytest.mark.assemblies
def test_site_entries_come_first_then_each_import_in_file_order() -> None:
    """Catches an evaluation order other than file order for a file without ``order:``, or a record not stating it."""
    flat, record = expand_house()
    assert list(flat.components) == [
        "Weather",
        "Occupancy",
        "Ems",
        "Monitor",
        "pv-east-PVSystem",
        "pv-west-PVSystem",
        "tank-Tank",
        "heater-Heater",
        "heater-Controller",
    ]
    assert record.sequence == tuple(flat.components) == tuple(record.to_document()["sequence"])


TANK_AND_HEATER = "tank: {assembly: mock/wired_tank{tank}}\nheater: {assembly: mock/variant_heater{heater}}"


def ordered(weather: str = "", occupancy: str = "", tank: str = "", heater: str = "") -> str:
    """A file of Weather, Occupancy, a tank and a heater, each with the given ``order:`` suffix."""
    return site(
        Mocks.WEATHER.replace("}", weather + "}"),
        Mocks.OCCUPANCY.replace("}", occupancy + "}"),
        imports=TANK_AND_HEATER.replace("{tank}", tank).replace("{heater}", heater),
    )


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            ordered(occupancy=", order: 2", heater=", order: 1"),
            ["heater-Heater", "heater-Controller", "Occupancy", "Weather", "tank-Tank"],
        ),
        (  # the twin's interleaving: an import placed between two site entries
            ordered(weather=", order: 10", occupancy=", order: 30", tank=", order: 20"),
            ["Weather", "tank-Tank", "Occupancy", "heater-Heater", "heater-Controller"],
        ),
        (ordered(), ["Weather", "Occupancy", "tank-Tank", "heater-Heater", "heater-Controller"]),
    ],
    ids=["ordered-first", "interleaved", "file-order"],
)
def test_order_sorts_the_entries_carrying_it_then_the_others_follow_in_file_order(text: str, expected: list) -> None:
    """Catches ``order:`` ignored, splitting an import's block, or reordering the entries without it."""
    flat, record = expand_text(text)
    assert list(flat.components) == expected and list(record.sequence) == expected
    assert all(entry.order is None for entry in flat.components.values())


@pytest.mark.assemblies
def test_an_import_with_instances_is_one_block_in_written_order() -> None:
    """Catches ``order:`` on an import separating its instances or reversing them."""
    text = site(
        Real.WEATHER[:-1] + ", order: 2}",
        imports="pv: {assembly: pv/array, order: 1, instances: {west: {azimuth_in_degree: 270}, east: {}}}",
    )
    assert list(expand_text(text)[0].components) == ["pv-west-PVSystem", "pv-east-PVSystem", "Weather"]


@pytest.mark.assemblies
def test_a_repeated_order_number_is_refused() -> None:
    """Catches two entries claiming one position, which would leave their sequence to chance."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-7P") as refusal:
        expand_text(ordered(occupancy=", order: 1", heater=", order: 1"))
    assert "component 'Occupancy'" in str(refusal.value) and "import 'heater'" in str(refusal.value)


@pytest.mark.assemblies
def test_two_instances_get_one_step_addresses_and_their_kpi_sources_carry_them() -> None:
    """Catches two arrays sharing a name, or a KPI source losing the instance it came from."""
    flat, record = expand_house()
    east, west = record.addresses["pv-east-PVSystem"], record.addresses["pv-west-PVSystem"]
    assert east == ComponentID("PVSystem", path=(AddressStep("pv", "east"),), assembly="mock/labelled_array")
    assert (east.key, west.key) == ("pv-east-PVSystem", "pv-west-PVSystem")
    assert east.display_name == "PV array, east, azimuth 90"
    source = KpiSource.for_component(east, DisplayConfig())
    assert source.path == (KpiAddressStep(import_key="pv", instance="east"),)
    assert (source.import_key, source.instance, source.member, source.assembly) == (
        "pv",
        "east",
        "PVSystem",
        "mock/labelled_array",
    )
    assert source.display_name == "PV array, east, azimuth 90"
    assert flat.addresses == record.addresses


@pytest.mark.assemblies
def test_parameters_are_substituted_and_the_lowered_items_land_at_their_placeholders() -> None:
    """Catches a parameter not reaching its field, or a lowered item landing elsewhere than its placeholder."""
    flat, _record = expand_house()
    assert flat.components["pv-west-PVSystem"].config["azimuth"] == 270
    assert flat.components["pv-west-PVSystem"].config["power_in_watt"] == 3000
    assert flat.components["tank-Tank"].config["volume_in_liter"] == 200
    assert flat.components["Monitor"].inputs == (DefaultInputs(source="tank-Tank"), DefaultInputs(source="Ems"))
    assert flat.components["tank-Tank"].inputs == (
        DefaultInputs(source="Occupancy"),
        ExplicitWire(source="heater-Heater", input="ThermalPower", output="ThermalPower"),
    )
    assert flat.components["heater-Controller"].inputs == (
        DefaultInputs(source="tank-Tank"),
        DefaultInputs(source="Ems"),
    )
    assert flat.components["heater-Controller"].preset == "standard"


@pytest.mark.assemblies
def test_a_parameter_at_its_presets_value_auto_or_none_writes_no_config_line() -> None:
    """Catches the expansion writing a line the twin has not (G9, D28): a value the preset gives, AUTO or none."""
    house = (
        site(Real.WEATHER, Real.OCCUPANCY)
        + imports("pv: {assembly: pv/array}", "battery: {assembly: storage/battery}")
    )
    flat, _record = expand_text(house)
    # azimuth 180 and tilt 30 are the rooftop preset's, the share 1.0 too, and the power resolves to AUTO; the
    # location is a literal of the assembly, not a parameter.
    assert flat.components["pv-PVSystem"].config == {"location": "AACHEN"}
    # The capacity and the inverter power resolve to AUTO, which leaves both fields with their laws.
    assert flat.components["battery-Battery"].config == {}
    flat, _record = expand_text(array("{tilt_in_degree: 40}"))
    assert flat.components["pv-PVSystem"].config == {"location": "AACHEN", "tilt": 40}


@pytest.mark.assemblies
def test_an_override_writes_its_line_and_the_record_keeps_every_parameter() -> None:
    """Catches G9 dropping an override, or the import record losing the values the expansion did not write."""
    flat, record = expand_house()
    assert flat.components["pv-east-PVSystem"].config == {"azimuth": 90, "power_in_watt": 5000}
    assert flat.components["pv-west-PVSystem"].config == {"azimuth": 270, "power_in_watt": 3000}
    assert flat.components["tank-Tank"].config == {"volume_in_liter": 200}
    east = record.instance("pv", "east")
    assert east.parameters_resolved == {
        "azimuth_in_degree": 90,
        "tilt_in_degree": 30,
        "power_in_watt": 5000,
        "facing": "east",
    }


@pytest.mark.assemblies
def test_a_member_without_a_preset_compares_with_the_field_default(tmp_path: Path) -> None:
    """Catches G9 comparing a member configured by its own block with anything but its class's field default."""
    library = Library(tmp_path)
    library.add(
        "test/plain_tank",
        f"""
        schema_version: 6
        kind: assembly
        name: test/plain_tank
        description: A tank configured by its own block.
        parameters:
          volume_in_liter:
            {{type: float, unit: LITER, default: 150, range: {{min: 50, max: 500}}, description: Volume.}}
        components:
          Tank:
            class: {Mocks.CLASSES}.MockTank
            config: {{volume_in_liter: {{$param: volume_in_liter}}}}
        tests:
          bounds: [{{output: Tank.WaterTemperature, unit: CELSIUS, min: 0, max: 100}}]
          monotone: [{{parameter: volume_in_liter, kpi: Standby heat losses, member: Tank, direction: increasing}}]
        """,
    )
    flat, _record = expand_text(site(Mocks.WEATHER, imports="tank: {assembly: test/plain_tank}"), library.resolver())
    assert flat.components["tank-Tank"].config == {}
    flat, _record = expand_text(
        site(Mocks.WEATHER, imports="tank: {assembly: test/plain_tank, parameters: {volume_in_liter: 200}}"),
        library.resolver(),
    )
    assert flat.components["tank-Tank"].config == {"volume_in_liter": 200}


@pytest.mark.assemblies
def test_a_member_configured_by_a_named_constructor_always_writes_its_fed_fields(tmp_path: Path) -> None:
    """Pins G9's one exception: a constructor member's ``$param`` field is written even at the field's default.

    A named constructor computes its configuration from its arguments, so the expansion has no origin to
    compare with before the build; it writes every fed field that carries a value. Here the constructor
    builds a ``heavy`` house and the parameter asks for ``medium``, which is the field's default. Fails when
    the expansion compares with the field default instead: the line is dropped and the house stays heavy.
    """
    library = Library(tmp_path)
    library.add(
        "test/built_house",
        """
        schema_version: 6
        kind: assembly
        name: test/built_house
        description: A building configured by its named constructor.
        parameters:
          capacity_class:
            {type: string, default: medium, description: Heat capacity class of the building.}
        components:
          Building:
            class: hisim.components.building.Building
            constructor:
              for_tabula_code: {building_code: DE.N.SFH.05.Gen.ReEx.001.002, building_heat_capacity_class: heavy}
            config: {building_heat_capacity_class: {$param: capacity_class}}
        tests: {bounds: [], monotone: []}
        """,
    )
    assert {field.name: field.default for field in dataclasses.fields(BuildingConfig)}["building_heat_capacity_class"] == "medium"
    flat, _record = expand_text(site(imports="house: {assembly: test/built_house}"), library.resolver())
    assert flat.components["house-Building"].config == {"building_heat_capacity_class": "medium"}


@pytest.mark.assemblies
def test_the_import_record_states_what_each_instance_was_given_and_how_each_port_was_decided() -> None:
    """Catches an import record that cannot say which assembly ran, with what, bound to what."""
    _flat, record = expand_house()
    west = record.instance("pv", "west")
    assert west.assembly == "mock/labelled_array" and len(west.sha256) == 64
    assert west.parameters_given == {"azimuth_in_degree": 270, "facing": "west", "power_in_watt": 3000}
    assert west.parameters_resolved["tilt_in_degree"] == 30 and west.parameters_resolved["facing"] == "west"
    assert west.reserved == {"installation_year": 2026}
    heater = record.instance("heater")
    assert heater.variants == {"thermostat": "fitted"}
    assert heater.reserved["installation_year"] == 2025 and heater.reserved["quote"]["per"] == "unit"
    ports = {port.port: port for port in heater.ports}
    assert (ports["ems_modifier"].decision, ports["ems_modifier"].verb, ports["ems_modifier"].partner) == (
        "bound",
        "optional-bind",
        "Ems",
    )
    assert (ports["tank_temperature"].verb, ports["tank_temperature"].partner) == ("default", "tank-Tank")
    tank = {port.port: port for port in record.instance("tank").ports}
    assert tank["heat"].lowered_to == ("tank-Tank.inputs: {input: ThermalPower, from: heater-Heater.ThermalPower}",)
    assert record.site_ports["Monitor"][0].partner == "tank-Tank"
    document = record.to_document()
    assert document["addresses"]["pv-east-PVSystem"] == {
        "path": [{"import": "pv", "instance": "east"}],
        "member": "PVSystem",
        "assembly": "mock/labelled_array",
        "display_name": "PV array, east, azimuth 90",
    }


@pytest.mark.assemblies
def test_the_source_map_names_the_import_the_instance_and_both_files_lines() -> None:
    """Catches a produced item without a source-map entry, or an entry pointing at the wrong line."""
    _flat, record = expand_house()
    entries = record.source_map.entries
    component = entries[("pv-west-PVSystem", "component")]
    assert (component.import_key, component.instance, component.member) == ("pv", "west", "PVSystem")
    assert [location.text for location in component.chain] == [
        "house.energy_system.yaml:35",
        "mock/labelled_array.assembly.yaml:22",
    ]
    lowered = entries[("pv-west-PVSystem", "inputs[0]")]
    assert lowered.note == "port weather bound to Weather (default)"
    assert lowered.chain[-1].text == "mock/labelled_array.assembly.yaml:31"
    assert entries[("Monitor", "inputs[0]")].chain[-1].text == "house.energy_system.yaml:25"
    assert ("pv-west-PVSystem", "config.azimuth") in entries


@pytest.mark.assemblies
def test_a_variant_without_the_member_drops_it_its_inputs_and_its_ports() -> None:
    """Catches a member of an unselected option surviving, or its ports demanding a partner."""
    flat, record = expand_text(
        site(
            Mocks.WEATHER,
            Mocks.OCCUPANCY,
            imports="heater: {assembly: mock/variant_heater, parameters: {with_thermostat: false}}",
        )
    )
    assert list(flat.components) == ["Weather", "Occupancy", "heater-Heater"]
    assert flat.components["heater-Heater"].inputs == ()
    states = {port.port: port.decision for port in record.instance("heater").ports}
    assert states["tank_temperature"] == "inactive" and states["ems_modifier"] == "inactive"
    assert record.instance("heater").variants == {"thermostat": "none"}


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("parameters", "code", "names"),
    [
        ("{volume: 3}", "EF-76", ("volume", "volume_in_liter")),
        ("{volume_in_liter: big}", "EF-76", ("volume_in_liter", "'big' is not a number")),
        ("{volume_in_liter: 2000}", "EF-76", ("volume_in_liter", "outside the range")),
    ],
)
def test_a_parameter_that_does_not_fit_is_refused(parameters: str, code: str, names: tuple) -> None:
    """Catches an unknown parameter, a wrong type or a value outside the range passing into a member."""
    with pytest.raises(EnergySystemAssemblyError, match=code) as refusal:
        expand_text(
            site(Real.WEATHER, Real.OCCUPANCY)
            + imports(f"tank: {{assembly: dhw/indirect_cylinder, parameters: {parameters}}}")
        )
    for name in names + ("import 'tank'",):
        assert name in str(refusal.value)


@pytest.mark.assemblies
def test_an_enum_value_outside_its_values_is_refused() -> None:
    """Catches an enum parameter taking a value its declaration does not allow."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-76") as refusal:
        expand_text(site(Mocks.WEATHER, imports="pv: {assembly: mock/labelled_array, parameters: {facing: north}}"))
    assert "facing" in str(refusal.value) and "'north'" in str(refusal.value)


def array(parameters: str, *site_entries: str) -> str:
    """A house of a weather station, the given site entries and one real PV array with the given parameters."""
    return site(Real.WEATHER, *site_entries) + imports(f"pv: {{assembly: pv/array, parameters: {parameters}}}")


@pytest.mark.assemblies
def test_an_exactly_one_of_constraint_left_with_no_member_stated_is_refused() -> None:
    """Catches the one written member set to none leaving the component with neither alternative."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-77") as refusal:
        expand_text(array("{power_in_watt: none}"))
    message = str(refusal.value)
    for name in ("power_in_watt, share_of_maximum_pv_potential", "0 are (none)", "import 'pv'"):
        assert name in message, f"{name!r} is not in: {message}"


@pytest.mark.assemblies
def test_stating_one_member_of_an_exactly_one_of_unstates_the_others_defaults(tmp_path: Path) -> None:
    """Catches the sibling's default (the share 1.0) still counting when the import writes only the power (D27).

    The other way round, a stated share leaves the power with its law: AUTO counts as unstated, writes no
    line, and the built array's power is half of what the whole roof gives.
    """
    flat, record = expand_text(array("{power_in_watt: 5000}"))
    assert record.instance("pv").parameters_resolved["share_of_maximum_pv_potential"] is None
    assert flat.components["pv-PVSystem"].config == {"location": "AACHEN", "power_in_watt": 5000}
    text = array("{share_of_maximum_pv_potential: 0.5}")
    flat, record = expand_text(text)
    assert record.instance("pv").parameters_resolved["power_in_watt"] is None
    assert record.instance("pv").parameters_resolved["share_of_maximum_pv_potential"] == 0.5
    config = flat.components["pv-PVSystem"].config
    # G9: the unstated power writes no line, so the preset's open power stays and its law reads the share.
    assert "power_in_watt" not in config and config["share_of_maximum_pv_potential"] == 0.5
    half, whole = (
        dict(
            build_text(
                array(parameters, Real.OCCUPANCY, Real.ROOM_THERMOSTAT, Real.HEATING_CURVE_BESIDE_BUILDING, Real.BUILDING),
                tmp_path / name,
            ).wired.components
        )[
            "pv-PVSystem"
        ].config
        for name, parameters in (("half", "{share_of_maximum_pv_potential: 0.5}"), ("whole", "{}"))
    )
    assert half.share_of_maximum_pv_potential == 0.5 and whole.share_of_maximum_pv_potential == 1.0
    assert half.power_in_watt == pytest.approx(0.5 * whole.power_in_watt) and half.power_in_watt > 0


@pytest.mark.assemblies
def test_zero_is_a_stated_value_for_an_exactly_one_of_constraint() -> None:
    """Catches ``0 == False`` making a share of 0 count as unstated: alone it is the one stated value."""
    flat, record = expand_text(array("{share_of_maximum_pv_potential: 0}"))
    assert record.instance("pv").parameters_resolved["share_of_maximum_pv_potential"] == 0
    assert flat.components["pv-PVSystem"].config["share_of_maximum_pv_potential"] == 0


@pytest.mark.assemblies
@pytest.mark.parametrize(
    "parameters",
    [
        "{power_in_watt: 5000, share_of_maximum_pv_potential: 0}",
        "{power_in_watt: 5000, share_of_maximum_pv_potential: 0.5}",
    ],
)
def test_an_import_writing_two_members_of_an_exactly_one_of_is_refused(parameters: str) -> None:
    """Catches two stated alternatives passing, where stating one unstates the other (0 is stated)."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-77") as refusal:
        expand_text(array(parameters))
    message = str(refusal.value)
    for name in ("states 2 of them (power_in_watt, share_of_maximum_pv_potential)", "state one", "import 'pv'"):
        assert name in message, f"{name!r} is not in: {message}"


def battery(parameters: str) -> str:
    """A house of a weather station, residents, a real PV array and a real battery with the given parameters."""
    return site(Real.WEATHER, Real.OCCUPANCY) + imports(
        Real.PV, f"battery: {{assembly: storage/battery, parameters: {parameters}}}"
    )


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("parameters", "stated", "unstated"),
    [
        ("{capacity_in_kwh: 10}", "capacity_in_kwh = 10 is stated", "power_in_watt is not"),
        ("{power_in_watt: 5000}", "power_in_watt = 5000 is stated", "capacity_in_kwh is not"),
        ("{capacity_in_kwh: 10, power_in_watt: AUTO}", "capacity_in_kwh = 10 is stated", "power_in_watt is not"),
    ],
)
def test_a_battery_import_stating_one_size_is_refused(parameters: str, stated: str, unstated: str) -> None:
    """Catches an all_or_none_of stated in part reaching the battery, whose sizing would refuse it later (D31)."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-77") as refusal:
        expand_text(battery(parameters))
    message = str(refusal.value)
    for name in ("all_or_none_of [capacity_in_kwh, power_in_watt]", stated, unstated, "state both or neither"):
        assert name in message, f"{name!r} is not in: {message}"


@pytest.mark.assemblies
def test_a_battery_import_stating_both_sizes_or_neither_expands() -> None:
    """Regression: both sizes stated write both lines; neither stated leaves both fields to their laws."""
    stated, record = expand_text(battery("{capacity_in_kwh: 10, power_in_watt: 5000}"))
    assert stated.components["battery-Battery"].config == {
        "custom_battery_capacity_generic_in_kilowatt_hour": 10,
        "custom_pv_inverter_power_generic_in_watt": 5000,
    }
    assert "pv_peak_power_in_watt" not in stated.components["battery-Battery"].sizing_sources
    assert record.instance("battery").parameters_resolved["power_in_watt"] == 5000
    auto, _record = expand_text(battery("{}"))
    assert auto.components["battery-Battery"].config == {}
    assert "pv_peak_power_in_watt" in auto.components["battery-Battery"].sizing_sources


@pytest.mark.assemblies
def test_a_variant_selector_left_at_no_value_is_refused_by_name() -> None:
    """Catches an import writing ``none`` for a variant's selector crashing on an assertion."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-76") as refusal:
        expand_text(site(Mocks.WEATHER, Mocks.OCCUPANCY, imports=f"{HEATER}, parameters: {{with_thermostat: none}}}}"))
    message = str(refusal.value)
    for name in ("with_thermostat", "thermostat", "None", "import 'heater'"):
        assert name in message, f"{name!r} is not in: {message}"


@pytest.mark.assemblies
def test_an_import_named_like_a_component_is_refused() -> None:
    """Catches a verb's partner reference that could mean a component or an import."""
    with pytest.raises(EnergySystemAssemblyError, match="EF-52"):
        expand_text(site(Mocks.WEATHER, Mocks.EMS, imports="Ems: {assembly: pv/array}"))


@pytest.mark.assemblies
def test_a_written_dispatch_target_component_is_renamed_to_the_expanded_member(tmp_path: Path) -> None:
    """Catches a feed's ``dispatch.target_component`` keeping its local member name after the expansion.

    A member's references to other members are rewritten to their expanded names; a dispatch target left local would
    name no component of the flat file, so the wiring would refuse a correct assembly, or wire a site entry that
    happens to carry the local name.
    """
    library = Library(tmp_path)
    library.add(
        "test/steered_battery",
        f"""
        schema_version: 6
        kind: assembly
        name: test/steered_battery
        description: A battery, its controller and a manager whose feed offers to the controller.
        components:
          Battery:
            class: {Mocks.CLASSES}.MockBattery
            preset: sized_to_pv
            inputs: [Controller]
          Controller:
            class: {Mocks.CLASSES}.MockController
            preset: standard
          Ems:
            class: {Mocks.CLASSES}.MockEms
            preset: standard
            inputs:
              - from: Battery.AcBatteryPowerUsed
                component_type: BATTERY
                tags: [ELECTRICITY_CONSUMPTION_EMS_CONTROLLED]
                weight: 6
                dispatch: {{target_input: ElectricityOfferFromEMSInWatt, target_component: Controller}}
        tests: {{bounds: [], monotone: []}}
        """,
    )
    flat, _record = expand_text(site(Mocks.WEATHER, imports="storage: {assembly: test/steered_battery}"), library.resolver())

    (feed,) = flat.components["storage-Ems"].inputs
    assert isinstance(feed, AggregatorFeed) and feed.dispatch is not None
    assert feed.source == "storage-Battery"
    assert feed.dispatch.target_component == "storage-Controller"


def boiler_assembly_library(tmp_path: Path) -> Library:
    """A temporary library with the real GenericBoiler and a controller that declares no installation_year field."""
    library = Library(tmp_path)
    library.add(
        "test/boiler_and_controller",
        """
        schema_version: 6
        kind: assembly
        name: test/boiler_and_controller
        description: A boiler declaring installation_year and a controller that does not.
        components:
          Boiler:
            class: hisim.components.generic_boiler.GenericBoiler
            preset: condensing_gas
          Controller:
            class: hisim.components.generic_boiler.GenericBoilerController
            preset: modulating
        tests: {bounds: [], monotone: []}
        """,
    )
    return library


@pytest.mark.assemblies
def test_an_imports_installation_year_reaches_only_the_member_declaring_the_field(tmp_path: Path) -> None:
    """Catches the reserved year dropped before the boiler or written to a member without the field (D18)."""
    library = boiler_assembly_library(tmp_path)
    flat, record = expand_text(
        site(imports="boiler: {assembly: test/boiler_and_controller, installation_year: 1985}"),
        library.resolver(),
    )
    assert flat.components["boiler-Boiler"].config == {"installation_year": 1985}
    assert flat.components["boiler-Controller"].config == {}
    assert record.instance("boiler").reserved == {"installation_year": 1985}


@pytest.mark.assemblies
def test_each_instance_passes_its_own_installation_year_and_leaves_an_unstated_one_out(tmp_path: Path) -> None:
    """Catches an instance sharing another's year, or an unstated year writing a line to the boiler."""
    library = boiler_assembly_library(tmp_path)
    flat, record = expand_text(
        site(
            imports=(
                "boiler:\n"
                "  assembly: test/boiler_and_controller\n"
                "  instances:\n"
                "    old: {installation_year: 1985}\n"
                "    current: {}\n"
            )
        ),
        library.resolver(),
    )
    assert flat.components["boiler-old-Boiler"].config == {"installation_year": 1985}
    assert flat.components["boiler-current-Boiler"].config == {}
    assert flat.components["boiler-old-Controller"].config == {}
    assert record.instance("boiler", "old").reserved == {"installation_year": 1985}
    assert record.instance("boiler", "current").reserved == {}


@pytest.mark.assemblies
@pytest.mark.parametrize("reserved", ["installation_year: 1985", "quote: {source: mock}"], ids=lambda value: value.split(":")[0])
def test_an_import_with_instances_refuses_import_level_reserved_fields(tmp_path: Path, reserved: str) -> None:
    """Catches an import-level year or quote silently discarded beside instances (D18)."""
    library = boiler_assembly_library(tmp_path)
    imports_text = (
        "boiler:\n"
        "  assembly: test/boiler_and_controller\n"
        "  instances:\n"
        "    old: {}\n"
        f"  {reserved}\n"
    )
    with pytest.raises(EnergySystemFormatError, match="EF-70") as refusal:
        expand_text(site(imports=imports_text), library.resolver())
    key = reserved.split(":")[0]
    assert key in str(refusal.value) and "each instance states its own" in str(refusal.value)


@pytest.mark.assemblies
def test_an_installation_year_equal_to_the_members_preset_writes_no_override_but_a_different_one_does(tmp_path: Path) -> None:
    """Catches G9's override suppression dropped or inverted for the reserved year (D18, D28)."""
    library = Library(tmp_path)
    library.add(
        "test/aged_boiler",
        f"""
        schema_version: 6
        kind: assembly
        name: test/aged_boiler
        description: A boiler whose preset already carries an installation year.
        components:
          Boiler:
            class: {Mocks.CLASSES}.MockBoiler
            preset: aged
        tests: {{bounds: [], monotone: []}}
        """,
    )
    equal_flight, equal_record = expand_text(
        site(imports="boiler: {assembly: test/aged_boiler, installation_year: 1985}"), library.resolver()
    )
    assert equal_flight.components["boiler-Boiler"].config == {}
    assert equal_record.instance("boiler").reserved == {"installation_year": 1985}

    different_flight, different_record = expand_text(
        site(imports="boiler: {assembly: test/aged_boiler, installation_year: 1990}"), library.resolver()
    )
    assert different_flight.components["boiler-Boiler"].config == {"installation_year": 1990}
    assert different_record.instance("boiler").reserved == {"installation_year": 1990}

    unstated_flight, unstated_record = expand_text(
        site(imports="boiler: {assembly: test/aged_boiler}"), library.resolver()
    )
    assert unstated_flight.components["boiler-Boiler"].config == {}
    assert unstated_record.instance("boiler").reserved == {}


@pytest.mark.assemblies
def test_the_reserved_installation_year_is_authoritative_over_a_member_config_literal(tmp_path: Path) -> None:
    """Catches G9 suppression leaving a member literal year or the record and member carrying different years (D18)."""
    library = Library(tmp_path)
    library.add(
        "test/aged_boiler_literal",
        f"""
        schema_version: 6
        kind: assembly
        name: test/aged_boiler_literal
        description: A boiler whose preset and literal config both carry an installation year.
        components:
          Boiler:
            class: {Mocks.CLASSES}.MockBoiler
            preset: aged
            config:
              installation_year: 1990
        tests: {{bounds: [], monotone: []}}
        """,
    )
    flat, record = expand_text(
        site(imports="boiler: {assembly: test/aged_boiler_literal, installation_year: 1985}"), library.resolver()
    )
    assert flat.components["boiler-Boiler"].config == {}
    assert record.instance("boiler").reserved == {"installation_year": 1985}

    overridden, overridden_record = expand_text(
        site(imports="boiler: {assembly: test/aged_boiler_literal, installation_year: 1988}"), library.resolver()
    )
    assert overridden.components["boiler-Boiler"].config == {"installation_year": 1988}
    assert overridden_record.instance("boiler").reserved == {"installation_year": 1988}


@pytest.mark.assemblies
def test_installation_year_handles_constructor_and_no_preset_members(tmp_path: Path) -> None:
    """Catches constructor members dropping installation_year or no-preset members ignoring field defaults."""
    library = Library(tmp_path)
    library.add(
        "test/ctor_and_default_boiler",
        f"""
        schema_version: 6
        kind: assembly
        name: test/ctor_and_default_boiler
        description: One boiler built by constructor and one without a preset.
        components:
          CtorBoiler:
            class: {Mocks.CLASSES}.MockBoiler
            constructor:
              preset_aged: {{name: CtorBoiler}}
          PlainBoiler:
            class: {Mocks.CLASSES}.MockBoiler
        tests: {{bounds: [], monotone: []}}
        """,
    )
    flat, _record = expand_text(
        site(imports="boiler: {assembly: test/ctor_and_default_boiler, installation_year: 1985}"),
        library.resolver(),
    )
    assert flat.components["boiler-CtorBoiler"].config == {"installation_year": 1985}
    assert flat.components["boiler-PlainBoiler"].config == {"installation_year": 1985}


def gas_house_document() -> Dict[str, Any]:
    """The gas composed file as an editable document."""
    document: Dict[str, Any] = yaml.safe_load(Real.GAS_HOUSE.read_text(encoding="utf-8"))
    return document


def without_imports(document: Dict[str, Any], *keys: str) -> str:
    """The document without the named imports, and without binding verbs that name them."""
    for key in keys:
        del document["imports"][key]
    for entry in list(document["components"].values()) + list(document["imports"].values()):
        bindings = entry.get("optional-bind")
        if not bindings:
            continue
        kept = {port: partner for port, partner in bindings.items() if partner not in keys}
        if kept:
            entry["optional-bind"] = kept
        else:
            del entry["optional-bind"]
    return str(yaml.safe_dump(document, sort_keys=False))


@pytest.mark.assemblies
def test_a_composed_house_with_two_pv_instances_builds_and_reads_both_inverters_heat(tmp_path: Path) -> None:
    """The Building's selector reads every array's heat: two instances need no port each, and both wire."""
    document = gas_house_document()
    document["imports"]["pv"]["instances"] = {
        "east": {"power_in_watt": 5000},
        "west": {"power_in_watt": 3000},
    }
    built = build_text(str(yaml.safe_dump(document, sort_keys=False)), tmp_path)
    heat = [item for item in built.model.components["Building"].inputs if isinstance(item, AggregatorFeed)]
    assert [(item.source, item.output, item.tags, item.weight) for item in heat] == [
        ("pv-east-PVSystem", "HeatToHeatedZoneInWatt", ("HEAT_TO_BUILDING",), 999),
        ("pv-west-PVSystem", "HeatToHeatedZoneInWatt", ("HEAT_TO_BUILDING",), 999),
        ("heating-Buffer", "HeatToHeatedZoneInWatt", ("HEAT_TO_BUILDING",), 999),
        ("dhw-DHWStorage", "HeatToHeatedZoneInWatt", ("HEAT_TO_BUILDING",), 999),
        ("battery-battery-Battery", "HeatToHeatedZoneInWatt", ("HEAT_TO_BUILDING",), 999),
    ]
    wired = {(wire.source_name, wire.target_name, wire.source_output) for wire in built.wired.wires}
    assert ("pv-east-PVSystem", "Building", "HeatToHeatedZoneInWatt") in wired
    assert ("pv-west-PVSystem", "Building", "HeatToHeatedZoneInWatt") in wired


@pytest.mark.assemblies
def test_a_composed_house_without_a_pv_import_builds_and_wires_its_other_heat_devices(tmp_path: Path) -> None:
    """No array import leaves the Building's selector reading the heat devices that are present, without a pv port."""
    document = gas_house_document()
    built = build_text(without_imports(document, "pv", "battery"), tmp_path)
    heat = [item for item in built.model.components["Building"].inputs if isinstance(item, AggregatorFeed)]
    assert [(item.source, item.output) for item in heat] == [
        ("heating-Buffer", "HeatToHeatedZoneInWatt"),
        ("dhw-DHWStorage", "HeatToHeatedZoneInWatt"),
    ]
    wired = {(wire.source_name, wire.target_name, wire.source_output) for wire in built.wired.wires}
    assert ("heating-Buffer", "Building", "HeatToHeatedZoneInWatt") in wired
    assert ("dhw-DHWStorage", "Building", "HeatToHeatedZoneInWatt") in wired
