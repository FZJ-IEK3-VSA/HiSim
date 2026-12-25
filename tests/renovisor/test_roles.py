"""Unit tests for role-based target mapping, system names, and the translator RoleWriter."""

from __future__ import annotations

from typing import List

import pytest

from hisim.renovisor.economics_assets import DeviceAssets
from hisim.renovisor.composer import AssemblyComposer
from hisim.renovisor.roles import (
    ComposedNames,
    ComposedRoleTable,
    FieldTarget,
    ProvenanceSpec,
    RoleWriter,
    SystemNames,
    WriteOrigin,
    WriteRole,
)
from hisim.renovisor.translate_editor import (
    ConstructorSwaps,
    DocumentPaths,
    Edit,
    EditKind,
    SystemEditor,
    TranslateError,
)
from hisim.renovisor.vocabulary import HeatGenerator, ThermalElement

pytestmark = pytest.mark.base


class GasHouse:
    """A gas-heated house, which the writer tests edit."""

    NAMES = SystemNames(generator="heating-Boiler")

    #: Where the values the tests write come from; the writer only passes it on.
    PROVENANCE = ProvenanceSpec(WriteOrigin.TRANSLATOR_CHOICE, {}, "a test writes it")


class TestRoleTablesAndNames:
    """ComposedRoleTable and SystemNames stay complete and consistent with DeviceAssets."""

    def test_the_table_maps_every_write_role_exactly_once(self) -> None:
        """Every WriteRole member has one place in the table."""
        mapped = ComposedRoleTable(ComposedNames.SHARED).all_roles()
        assert len(mapped) == len(set(mapped))
        assert set(mapped) == set(WriteRole)

    def test_every_value_written_can_be_read_in_the_expanded_system(self) -> None:
        """A constructor and the presence of a device are no single field; every other role names one."""
        table = ComposedRoleTable(ComposedNames.SHARED)
        not_fields = set(ComposedRoleTable.CONSTRUCTORS) | {WriteRole.BATTERY_PRESENT, WriteRole.ENERGY_MANAGER_PRESENT}
        for role in set(WriteRole) - not_fields:
            assert table.field_target(role, generator_class="GenericBoiler").field_name
        for role in not_fields:
            with pytest.raises(KeyError):
                table.field_target(role)

    def test_element_role_helpers_cover_every_thermal_element(self) -> None:
        """Building U-value and area helpers resolve every ThermalElement."""
        for element in ThermalElement:
            u_role = WriteRole.element_u_value(element)
            a_role = WriteRole.element_area(element)
            assert ComposedRoleTable.composed_report_target(u_role) == f"Building.config.{element.value}_u_value_in_watt_per_m2_per_kelvin"
            assert ComposedRoleTable.composed_report_target(a_role) == f"Building.config.{element.value}_area_in_m2"

    def test_system_names_device_component_matches_device_assets(self) -> None:
        """Device component lookup agrees with DeviceAssets.ALL and rejects unknown ids."""
        for device in DeviceAssets.ALL:
            assert ComposedNames.SHARED.device_component(device.measure_id) == device.component
        with pytest.raises(KeyError):
            ComposedNames.SHARED.device_component("unknown_device")

    @pytest.mark.parametrize(
        ("generator_class", "expected_field"),
        [
            ("GenericBoiler", "maximal_thermal_power_in_watt"),
            ("DistrictHeating", "connected_load_in_w"),
            ("ElectricHeating", "maximum_electric_power_w"),
            ("MoreAdvancedHeatPumpHPLib", "set_thermal_output_power_in_watt"),
        ],
    )
    def test_rated_power_target_depends_on_generator_class(self, generator_class: str, expected_field: str) -> None:
        """HEATING_RATED_POWER resolves per generator class and fails when class is missing or unknown."""
        table = ComposedRoleTable(SystemNames(generator="TestGenerator"))
        assert table.field_target(WriteRole.HEATING_RATED_POWER, generator_class=generator_class) == FieldTarget(
            "TestGenerator", expected_field
        )
        with pytest.raises(KeyError):
            table.field_target(WriteRole.HEATING_RATED_POWER)
        with pytest.raises(KeyError):
            table.field_target(WriteRole.HEATING_RATED_POWER, generator_class="UnknownGenerator")


class TestRoleWriter:
    """RoleWriter routes config writes, constructor swaps, import presence, and target strings."""

    def test_write_and_absent_component_handling(self) -> None:
        """Writing a present role updates the config and logs one edit; absent imports return False."""
        editor = SystemEditor(AssemblyComposer.compose(HeatGenerator.CONDENSING_GAS_HEATING, with_solar_thermal=False))
        edits: List[Edit] = []
        writer = RoleWriter(editor, GasHouse.NAMES, edits)

        assert writer.write(WriteRole.SITE_BUILDING_ROOF_AREA, 142.5, source="building.roof_area", note="measured", provenance=GasHouse.PROVENANCE) is True
        assert editor.entry("Building").config["roof_area_in_m2"] == 142.5
        assert len(edits) == 1
        assert edits[0].kind is EditKind.CONFIG_VALUE
        assert edits[0].location == DocumentPaths.config_field("Building", "roof_area_in_m2")

        # The gas file without solar thermal has no solar import.
        assert writer.write(WriteRole.SOLAR_AREA, 6.0, source="solar.area", note="no solar collector in the base file", provenance=GasHouse.PROVENANCE) is False
        assert len(edits) == 1

    def test_write_or_fail_resolves_rated_power_and_raises_when_missing(self) -> None:
        """write_or_fail writes HEATING_RATED_POWER onto the heating import and raises on missing imports."""
        editor = SystemEditor(AssemblyComposer.compose(HeatGenerator.CONDENSING_GAS_HEATING, with_solar_thermal=False))
        edits: List[Edit] = []
        writer = RoleWriter(editor, GasHouse.NAMES, edits)

        target = writer.write_or_fail(WriteRole.HEATING_RATED_POWER, 15000.0, option="rated_power", note="rated", provenance=GasHouse.PROVENANCE)
        assert target == "imports.heating.parameters.power_in_watt"
        assert editor.import_entry("heating").parameters["power_in_watt"] == 15000.0
        assert writer.rating_written_by(WriteRole.HEATING_RATED_POWER) == "rated_power"

        with pytest.raises(TranslateError):
            writer.write_or_fail(WriteRole.SOLAR_AREA, 5.0, option="area", note="missing solar collector", provenance=GasHouse.PROVENANCE)

    def test_swap_set_present_and_target_of(self) -> None:
        """Constructor swaps, import presence drops, and report targets route through the role table."""
        editor = SystemEditor(AssemblyComposer.compose(HeatGenerator.CONDENSING_GAS_HEATING, with_solar_thermal=False))
        edits: List[Edit] = []
        writer = RoleWriter(editor, GasHouse.NAMES, edits)

        assert writer.swap(
            WriteRole.SITE_WEATHER_CONSTRUCTOR,
            {"location": "DE_Aachen"},
            source="address.country",
            note="weather swap",
            provenance={"location": GasHouse.PROVENANCE},
        ) is True
        assert edits[-1].kind is EditKind.CONSTRUCTOR_SWAP
        assert edits[-1].location == DocumentPaths.constructor_of(ConstructorSwaps.WEATHER.component_key)
        assert writer.target_of(WriteRole.SITE_WEATHER_CONSTRUCTOR, argument="location") == "Weather.constructor.for_location.location"
        with pytest.raises(ValueError):
            writer.target_of(WriteRole.SITE_WEATHER_CONSTRUCTOR)
        with pytest.raises(KeyError):
            writer.swap(WriteRole.SITE_WEATHER_CONSTRUCTOR, {"location": "DE_Aachen"}, source="address.country", note="says nothing", provenance={})

        assert writer.set_present(WriteRole.BATTERY_PRESENT, True, source="battery", note="keep", provenance=GasHouse.PROVENANCE) == "present"
        assert editor.has_import("battery") and editor.has_import("control")
        assert writer.set_present(WriteRole.BATTERY_PRESENT, False, source="battery", note="drop", provenance=GasHouse.PROVENANCE) == "absent"
        assert not editor.has_import("battery") and editor.has_import("control")
        assert writer.set_present(WriteRole.ENERGY_MANAGER_PRESENT, False, source="battery", note="drop", provenance=GasHouse.PROVENANCE) == "absent"
        assert not editor.has_import("control")
        assert writer.target_of(WriteRole.BATTERY_PRESENT) == "imports.battery"
        assert writer.target_of(WriteRole.PV_POWER) == "imports.pv.instances.pv_system.power_in_watt"
