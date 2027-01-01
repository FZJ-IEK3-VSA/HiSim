"""The composed-twin table (``hisim/energy_system/assemblies/twins.py``) and the renaming of a KPI address."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from hisim.energy_system.assemblies.twins import (
    COMPOSED_TWINS,
    METERED_DIRECTLY_DROPPED_ASSEMBLIES,
    METERED_DIRECTLY_DROPPED_IMPORTS,
    UnmappedMemberError,
    metered_directly_shape,
    rename_address,
)
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import Group, Variant, VariantOption
from hisim.postprocessing.kpi_computation.kpi_address import KpiAddress
from hisim.postprocessing.kpi_computation.kpi_structure import KpiAddressStep, KpiSource

ENERGY_SYSTEMS = Path(__file__).resolve().parents[2] / "energy_systems"
HEATPUMP = COMPOSED_TWINS["household_heatpump_building_sizer"]


@pytest.mark.assemblies
def test_the_table_lists_exactly_the_committed_composed_files() -> None:
    """Catches a composed file the golden gate never runs, or an entry whose files are missing.

    ``golden_matrix.py --with-composed`` counts a composed run wherever the file exists, and ``golden_check.py``
    runs one wherever the table has an entry: the two agree only while the table lists exactly the files.
    """
    committed = {path.name for path in ENERGY_SYSTEMS.glob("*.composed.energy_system.yaml")}
    assert {twin.composed for twin in COMPOSED_TWINS.values()} == committed
    for twin in COMPOSED_TWINS.values():
        assert (ENERGY_SYSTEMS / twin.twin).exists(), f"{twin.stem}: no twin {twin.twin}"


@pytest.mark.assemblies
def test_the_rename_map_names_every_import_of_the_composed_file() -> None:
    """Catches an import whose members the map forgets: their KPIs would fail the golden gate by name only."""
    for twin in COMPOSED_TWINS.values():
        imports = set(yaml.safe_load((ENERGY_SYSTEMS / twin.composed).read_text(encoding="utf-8"))["imports"])
        assert {address.split("-")[0] for address in twin.rename} == imports, twin.stem


@pytest.mark.assemblies
def test_the_table_cannot_be_changed_through_an_entry() -> None:
    """Catches a caller editing a rename map in place, which would change every later reader's comparison."""
    with pytest.raises(TypeError):
        HEATPUMP.rename["heating-HeatPump"] = "Other"  # type: ignore[index]


def member_source(name: str, member: str, import_key: str) -> KpiSource:
    """The source of an assembly member, as a composed run reports it."""
    return KpiSource(
        import_key=import_key,
        path=(KpiAddressStep(import_key=import_key, instance=None),),
        member=member,
        assembly="heating/air_source_heat_pump",
        name=name,
    )


@pytest.mark.assemblies
def test_a_member_kpi_is_addressed_as_the_twins_site_component() -> None:
    """Catches a renamed KPI keeping the member's import, path or assembly, which the golden's leaf does not carry."""
    address = KpiAddress("BUI1", "Heat Pump For Space Heating", "Heating hours of SH heat pump",
                         member_source("heating-HeatPump", "HeatPump", "heating"))
    renamed = rename_address(address, HEATPUMP.rename)
    assert renamed == KpiAddress(
        "BUI1",
        "Heat Pump For Space Heating",
        "Heating hours of SH heat pump",
        KpiSource(name="MoreAdvancedHeatPumpHPLib", member="MoreAdvancedHeatPumpHPLib"),
    )
    assert renamed.key == "Heating hours of SH heat pump (MoreAdvancedHeatPumpHPLib)"


@pytest.mark.assemblies
def test_a_port_name_part_in_a_kpi_name_is_renamed_and_a_site_source_kept() -> None:
    """The energy manager's priority quotes the member's port-name part; a site component keeps its source."""
    site = KpiSource(name="UTSPConnector", member="UTSPConnector")
    name = "Priority for ElectricalInputPowerSHFromheating_HeatPump"
    address = KpiAddress("BUI1", "Energy Management System", name, site)
    assert rename_address(address, HEATPUMP.rename) == KpiAddress(
        "BUI1", "Energy Management System", "Priority for ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib", site
    )


@pytest.mark.assemblies
def test_a_member_the_map_does_not_name_is_refused() -> None:
    """Catches an incomplete rename map passing as a KPI that is merely missing and new."""
    address = KpiAddress("BUI1", "General", "x", member_source("heating-Pump", "Pump", "heating"))
    with pytest.raises(UnmappedMemberError, match="heating-Pump"):
        rename_address(address, HEATPUMP.rename)


@pytest.mark.assemblies
def test_the_metered_directly_shape_drops_only_the_battery_and_control_imports_and_their_optional_bindings() -> None:
    """Catches a retained import or binding to it, a dropped sibling verb, or a mutated input document."""
    model = load_energy_system(ENERGY_SYSTEMS / HEATPUMP.composed)
    heating = model.imports["heating"]
    verbs = heating.verbs.model_copy(
        update={
            "bind": {**heating.verbs.bind, "bound": "grid"},
            "optional_bind": {
                **heating.verbs.optional_bind,
                "keep": "grid",
                "dotted": "control.EMS",
            },
            "none": (*heating.verbs.none, "declined"),
        }
    )
    edited = model.model_copy(
        update={"imports": {**model.imports, "heating": heating.model_copy(update={"verbs": verbs})}}
    )
    before_imports = set(edited.imports)
    before_heating_bind = dict(edited.imports["heating"].verbs.bind)
    before_heating_optional = dict(edited.imports["heating"].verbs.optional_bind)
    before_heating_none = tuple(edited.imports["heating"].verbs.none)
    before_model_heating_optional = dict(model.imports["heating"].verbs.optional_bind)
    before_model_room_optional = dict(model.components["RoomThermostat"].verbs.optional_bind)
    derived = metered_directly_shape(edited)
    assert METERED_DIRECTLY_DROPPED_IMPORTS == frozenset({"battery", "control"})
    assert set(derived.imports) == before_imports - METERED_DIRECTLY_DROPPED_IMPORTS
    assert edited.imports["heating"].verbs.bind == before_heating_bind
    assert edited.imports["heating"].verbs.optional_bind == before_heating_optional
    assert edited.imports["heating"].verbs.none == before_heating_none
    assert model.imports["heating"].verbs.optional_bind == before_model_heating_optional
    assert model.components["RoomThermostat"].verbs.optional_bind == before_model_room_optional
    assert before_model_room_optional == {"temperature_modifier": "control"}
    assert derived.imports["heating"].verbs.optional_bind == {"keep": "grid"}
    assert derived.imports["heating"].verbs.bind == before_heating_bind
    assert derived.imports["heating"].verbs.none == before_heating_none
    assert derived.components["RoomThermostat"].verbs.optional_bind == {}
    assert derived.imports["dhw"].verbs.bind == edited.imports["dhw"].verbs.bind
    optional_bindings = {
        **{name: entry.verbs.optional_bind for name, entry in derived.components.items() if entry.verbs.optional_bind},
        **{name: entry.verbs.optional_bind for name, entry in derived.imports.items() if entry.verbs.optional_bind},
    }
    assert optional_bindings == {"heating": {"keep": "grid"}}


@pytest.mark.assemblies
def test_the_metered_directly_shape_filters_group_and_variant_option_optional_bindings() -> None:
    """Catches a dangling optional binding to a dropped import inside a group or an unselected variant option."""
    model = load_energy_system(ENERGY_SYSTEMS / HEATPUMP.composed)
    base = model.components["RoomThermostat"]
    verbs = base.verbs.model_copy(
        update={
            "optional_bind": {
                "temperature_modifier": "control",
                "battery_hint": "battery.battery",
                "keep": "grid",
            }
        }
    )
    group_entry = base.model_copy(update={"name": "GroupThermostat", "verbs": verbs})
    selected_entry = base.model_copy(update={"name": "SelectedThermostat", "verbs": verbs})
    unselected_entry = base.model_copy(update={"name": "UnselectedThermostat", "verbs": verbs})
    variant = Variant(
        name="variant",
        selected="selected",
        options={
            "selected": VariantOption(name="selected", components={"SelectedThermostat": selected_entry}),
            "unselected": VariantOption(name="unselected", components={"UnselectedThermostat": unselected_entry}),
        },
    )
    group = Group(name="group", enabled=True, components={"GroupThermostat": group_entry})
    grouped = model.model_copy(
        update={"groups": {**model.groups, "group": group}, "variants": {**model.variants, "variant": variant}}
    )
    derived = metered_directly_shape(grouped)
    assert derived.groups["group"].components["GroupThermostat"].verbs.optional_bind == {"keep": "grid"}
    for option in derived.variants["variant"].options.values():
        entries = list(option.components.values())
        assert len(entries) == 1
        assert entries[0].verbs.optional_bind == {"keep": "grid"}
    assert grouped.groups["group"].components["GroupThermostat"].verbs.optional_bind == {
        "temperature_modifier": "control",
        "battery_hint": "battery.battery",
        "keep": "grid",
    }


@pytest.mark.assemblies
@pytest.mark.parametrize(("key", "expected_assembly"), sorted(METERED_DIRECTLY_DROPPED_ASSEMBLIES.items()))
def test_the_metered_directly_shape_refuses_a_dropped_import_key_naming_another_assembly(
    key: str, expected_assembly: str
) -> None:
    """Catches a schema-4 file using the battery or control key for an unrelated assembly passing as the shape."""
    model = load_energy_system(ENERGY_SYSTEMS / HEATPUMP.composed)
    wrong = model.model_copy(
        update={
            "imports": {
                **model.imports,
                key: model.imports[key].model_copy(update={"assembly": "pv/array"}),
            }
        }
    )
    with pytest.raises(ValueError, match=expected_assembly):
        metered_directly_shape(wrong)


@pytest.mark.assemblies
@pytest.mark.parametrize(("source", "duplicate"), [("battery", "battery_extra"), ("control", "control_extra")])
def test_the_metered_directly_shape_refuses_an_extra_battery_or_ems_import(source: str, duplicate: str) -> None:
    """Catches a battery or EMS import under a second key surviving the derivation."""
    model = load_energy_system(ENERGY_SYSTEMS / HEATPUMP.composed)
    extra = model.model_copy(
        update={
            "imports": {
                **model.imports,
                duplicate: model.imports[source].model_copy(update={"name": duplicate}),
            }
        }
    )
    with pytest.raises(ValueError, match=duplicate):
        metered_directly_shape(extra)


@pytest.mark.assemblies
@pytest.mark.parametrize("missing", sorted(METERED_DIRECTLY_DROPPED_IMPORTS))
def test_the_metered_directly_shape_refuses_a_composed_file_missing_either_import(missing: str) -> None:
    """Catches deriving from a file that is not a composed file with both imports."""
    model = load_energy_system(ENERGY_SYSTEMS / HEATPUMP.composed)
    incomplete = model.model_copy(
        update={"imports": {name: entry for name, entry in model.imports.items() if name != missing}}
    )
    with pytest.raises(ValueError, match=missing):
        metered_directly_shape(incomplete)
