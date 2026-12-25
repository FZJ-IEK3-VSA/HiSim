"""Unit tests for per-field write provenance and sent-vs-written mapping-report values."""

from __future__ import annotations

from typing import Any, Dict, Optional

import pytest

from hisim.renovisor.emitters import DesignDay
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.report import MappingReport
from hisim.renovisor.roles import WriteOrigin
from hisim.renovisor.translate_editor import EditKind
from hisim.renovisor.vocabulary import ReportStatus
from tests.renovisor.test_translate import baseline as _baseline, translate as _translate

pytestmark = pytest.mark.base


class TestWriteProvenance:
    """Every written field carries origin, sources, rule, and written value; fields[] carries sent values."""

    #: The kinds of edit the report explains at the very place they are written to, e.g. ``imports.heating.installation_year``.
    REPORTED_WHERE_WRITTEN = (
        EditKind.IMPORT_PARAMETER, EditKind.IMPORT_ASSEMBLY, EditKind.IMPORT_INSTALLATION_YEAR, EditKind.IMPORT_PRESENCE, EditKind.VARIANT_SELECTION, EditKind.GROUP_FLAG,
    )

    def test_every_edit_has_a_matching_provenance_entry_in_mapping_report(self) -> None:
        """Every config value, constructor argument and value written into an import appears in mapping_report.writes.

        Catches a write the report does not explain, and a new kind of edit nobody decided about here.
        """
        document = _baseline(
            {
                "already_performed_measures.heating_system": {
                    "type_of_system": "conventional_gas_heating", "installation_year": 2008, "power_in_watt": 12000, "storage_volume_in_liter": 300,
                },
                "already_performed_measures.hot_water_system": {"storage_volume_in_liter": 200},
                "already_performed_measures.photovoltaic_system": {"faces": [{"power_in_watt": 4000}]},
            }
        )
        document["package"]["measures"] = [
            {
                "id": "external_insulation",
                "options": {"material": "wood_fiber_rigid_board", "thickness_in_mm": 120},
            }
        ]
        system = _translate(document)
        payload = system.report.to_json()
        assert MappingReport.WRITES_FIELD in payload
        writes_by_field = {row["field"]: row for row in payload[MappingReport.WRITES_FIELD]}

        expected_fields = set()
        for edit in system.edits:
            if edit.kind is EditKind.CONFIG_VALUE:
                # components.<Comp>.config.<field> -> <Comp>.config.<field>
                expected_fields.add(edit.location.removeprefix("components."))
            elif edit.kind is EditKind.CONSTRUCTOR_SWAP:
                component = edit.location.split(".")[1]
                constructor = next(
                    field.split(".")[2] for field in writes_by_field if field.startswith(f"{component}.constructor.")
                )
                for arg in edit.value:
                    expected_fields.add(f"{component}.constructor.{constructor}.{arg}")
            elif edit.kind in self.REPORTED_WHERE_WRITTEN:
                expected_fields.add(edit.location)
            else:
                assert edit.kind is EditKind.DOCUMENT, f"{edit.kind} needs a place in the report"

        assert {edit.kind for edit in system.edits} >= {kind for kind in EditKind if kind.name.startswith("IMPORT_")}
        assert {"imports.heating.parameters.buffer_volume_in_liter", "imports.dhw.parameters.volume_in_liter", "imports.heating.installation_year"} <= expected_fields
        assert expected_fields <= set(writes_by_field)
        valid_origins = {member.value for member in WriteOrigin}
        for row in payload[MappingReport.WRITES_FIELD]:
            assert row["origin"] in valid_origins
            assert isinstance(row["sources"], dict)
            assert isinstance(row["rule"], str) and row["rule"].strip()

    def test_direct_converted_default_and_choice_origins_are_distinguished(self) -> None:
        """Direct copies, conversions, defaults, and translator choices each report their own origin."""
        system = _translate(_baseline())

        # Direct copy: conditioned floor area
        area = system.report.write_entry("Building.constructor.for_tabula_code.absolute_conditioned_floor_area_in_m2")
        assert area is not None
        assert area.origin is WriteOrigin.REQUEST_DIRECT
        assert area.sources == {InventoryPaths.CONDITIONED_FLOOR_AREA: area.value}

        # Converted: TABULA building code from country + building type + construction year + retrofit status
        code = system.report.write_entry("Building.constructor.for_tabula_code.building_code")
        assert code is not None
        assert code.origin is WriteOrigin.REQUEST_CONVERTED
        assert InventoryPaths.CONSTRUCTION_YEAR in code.sources
        assert code.sources[InventoryPaths.CONSTRUCTION_YEAR] == 1975
        assert code.sources[InventoryPaths.RETROFIT_STATUS] is None

        # Default: PV azimuth defaulted to 180 when a PV installation omits azimuth
        with_pv = _translate(_baseline({"already_performed_measures.photovoltaic_system": {"faces": [{"power_in_watt": 4000}]}}))
        azimuth = with_pv.report.write_entry("imports.pv.instances.pv_system.azimuth_in_degree")
        assert azimuth is not None
        assert azimuth.origin is WriteOrigin.REQUEST_DEFAULT
        assert azimuth.value == 180.0

        # Translator choice: number_of_apartments fixed to 1, and pv import dropped when absent
        apartments = system.report.write_entry("Building.constructor.for_tabula_code.number_of_apartments")
        assert apartments is not None
        assert apartments.origin is WriteOrigin.TRANSLATOR_CHOICE
        assert apartments.value == 1

        pv_present = system.report.write_entry("imports.pv")
        assert pv_present is not None
        assert pv_present.origin is WriteOrigin.TRANSLATOR_CHOICE
        assert pv_present.value == "absent"
        assert pv_present.sources == {InventoryPaths.occurrence("photovoltaic_system"): "none"}

    def test_fields_carry_sent_values_while_writes_carry_written_values(self) -> None:
        """construction_year shows the year and facade U-value shows the sent value while writes show TABULA & insulated."""
        document = _baseline()
        sent_facade_u = document["home_inventory"]["building_config"]["envelope_details"]["facade"][
            "u_value_in_watt_per_m2_per_kelvin"
        ]
        document["package"]["measures"] = [
            {"id": "external_insulation", "options": {"material": "wood_fiber_rigid_board", "thickness_in_mm": 120}}
        ]
        system = _translate(document)

        year_line = system.report.line(InventoryPaths.CONSTRUCTION_YEAR)
        assert year_line is not None and year_line.value == 1975
        code_write = system.report.write_entry("Building.constructor.for_tabula_code.building_code")
        assert code_write is not None and str(code_write.value).startswith("IE.")

        facade_path = "home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin"
        facade_line = system.report.line(facade_path)
        assert facade_line is not None and facade_line.status is ReportStatus.USED
        assert facade_line.value == sent_facade_u

        facade_write = system.report.write_entry("Building.config.facade_u_value_in_watt_per_m2_per_kelvin")
        assert facade_write is not None
        assert facade_write.origin is WriteOrigin.REQUEST_CONVERTED
        assert facade_write.value < sent_facade_u
        assert facade_write.sources[facade_path] == sent_facade_u
        assert "package.measures[external_insulation]" in facade_write.sources
        assert "external_insulation" in facade_write.rule

        roof_shape_line = system.report.line(InventoryPaths.ROOF_SHAPE)
        assert roof_shape_line is not None and roof_shape_line.value == "pitched"

    def test_competing_pv_tilt_sources_name_winner_in_rule(self) -> None:
        """PV tilt names both roof.shape and photovoltaic_system.faces and states which one won."""
        # Case 1: roof.shape wins when PV faces omit tilt
        no_face_tilt = _translate(
            _baseline(
                {
                    "building_config.envelope_details.roof.shape": "flat",
                    "already_performed_measures.photovoltaic_system": {"faces": [{"power_in_watt": 4000}]},
                }
            )
        )
        tilt_from_roof = no_face_tilt.report.write_entry("imports.pv.instances.pv_system.tilt_in_degree")
        assert tilt_from_roof is not None
        assert tilt_from_roof.origin is WriteOrigin.REQUEST_CONVERTED
        assert tilt_from_roof.sources[InventoryPaths.ROOF_SHAPE] == "flat"
        assert "roof.shape" in tilt_from_roof.rule

        # Case 2: PV face tilt wins over roof.shape (roof.shape is pitched=30°, face tilt is 45°)
        with_face_tilt = _translate(
            _baseline(
                {
                    "building_config.envelope_details.roof.shape": "pitched",
                    "building_config.envelope_details.roof.faces": [
                        {"azimuth_in_degree": 180, "tilt_in_degree": 45, "area_in_m2": 40}
                    ],
                    "already_performed_measures.photovoltaic_system": {
                        "faces": [{"power_in_watt": 4000, "tilt_in_degree": 45, "azimuth_in_degree": 180}]
                    },
                }
            )
        )
        tilt_from_face = with_face_tilt.report.write_entry("imports.pv.instances.pv_system.tilt_in_degree")
        assert tilt_from_face is not None
        assert tilt_from_face.origin is WriteOrigin.REQUEST_DIRECT
        assert tilt_from_face.value == 45
        assert tilt_from_face.sources[InventoryPaths.ROOF_SHAPE] == "pitched"
        assert "overriding roof.shape" in tilt_from_face.rule

    def test_competing_heat_pump_outputs_record_both_sources_and_winner(self) -> None:
        """When both power_w35_in_watt and power_w55_in_watt are stated, sources lists both and rule names the winner."""
        system = _translate(
            _baseline(
                {
                    "already_performed_measures.heating_system": {
                        "type_of_system": "air_source_heat_pump",
                        "power_w35_in_watt": 9000,
                        "power_w55_in_watt": 8000,
                    }
                }
            )
        )
        power = system.report.write_entry("imports.heating.parameters.thermal_power_in_watt")
        assert power is not None
        assert power.origin is WriteOrigin.REQUEST_CONVERTED
        assert power.value == 8000.0
        assert power.sources[InventoryPaths.occurrence_option("heating_system", "power_w35_in_watt")] == 9000
        assert power.sources[InventoryPaths.occurrence_option("heating_system", "power_w55_in_watt")] == 8000
        assert "power_w55_in_watt" in power.rule

    def test_a_tank_of_lpg_records_the_country_that_prices_it(self) -> None:
        """The gas meter's supply follows from the generator and the country, and its write names both.

        Catches a supply written without a trace, which would leave the reader of the report guessing why the bill is LPG's.
        """
        system = _translate(_baseline({"already_performed_measures.heating_system.type_of_system": "conventional_lpg_heating"}))
        supply = system.report.write_entry("imports.gas.parameters.gas_supply")
        assert supply is not None and (supply.value, supply.origin) == ("LPG_TANK", WriteOrigin.REQUEST_CONVERTED)
        assert supply.sources == {
            InventoryPaths.occurrence_option("heating_system", "type_of_system"): "conventional_lpg_heating",
            InventoryPaths.COUNTRY: "IE",
        }

    @pytest.mark.parametrize("battery, value, verb", [({"capacity_in_kwh": 8}, "present", "Kept"), ("none", "absent", "Dropped")])
    def test_the_battery_import_says_whether_it_is_there(self, battery: Any, value: str, verb: str) -> None:
        """Whether a file has the battery reads present or absent, as for the solar panels, and the import agrees."""
        system = _translate(_baseline({"already_performed_measures.battery_system": battery}))
        written = system.report.write_entry("imports.battery")

        assert written is not None and written.value == value and ("battery" in system.model.imports) == (value == "present")
        assert written.rule.startswith(f"{verb} the battery and control imports because the house has")

    def test_the_rules_state_what_the_translator_does_with_a_heat_pump_and_its_emitters(self) -> None:
        """A heat pump is rated at its emitters' supply without a floor, and low-temperature radiators are written as themselves.

        Catches a rule sentence that still tells of a lowest rating temperature or of another emitter written instead.
        """
        measures = "already_performed_measures"
        system = _translate(
            _baseline(
                {
                    f"{measures}.heating_system": {"type_of_system": "air_source_heat_pump"},
                    f"{measures}.heat_distribution_system": {"type_of_system": "low_temperature_radiator"},
                }
            )
        )
        flow = system.report.write_entry("imports.heating.parameters.flow_temperature_in_celsius")
        line = system.report.line(DesignDay.REPORT_PATH)
        assert flow is not None and line is not None and flow.value == line.value
        assert flow.rule == "Rated the heat pump at the supply temperature its emitters need on the design day."
        emitter = system.report.write_entry("HeatDistributionController.config.heating_system")
        assert emitter is not None and (emitter.value, emitter.origin) == ("LOW_TEMPERATURE_RADIATOR", WriteOrigin.REQUEST_CONVERTED)

    def test_a_planned_door_without_a_u_value_names_the_country(self) -> None:
        """The U-value of a door the plan describes by its panes also depends on the country, whose grant caps it."""
        document = _baseline()
        document["package"]["measures"] = [{"id": "external_doors", "options": {"glazing_panes": 2, "frame_material": "wood"}}]
        door = _translate(document).report.write_entry("Building.config.door_u_value_in_watt_per_m2_per_kelvin")
        assert door is not None and door.origin is WriteOrigin.REQUEST_CONVERTED
        assert door.sources[InventoryPaths.COUNTRY] == "IE"

    @pytest.mark.parametrize("new_emitters", [True, False])
    def test_the_emitters_supply_class_names_the_planned_generator_only_for_new_emitters(self, new_emitters: bool) -> None:
        """New radiators are designed for the planned heat pump, kept ones for the gas boiler the house has."""
        document = _baseline({"already_performed_measures.heating_system.type_of_system": "conventional_gas_heating"})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]
        if new_emitters:
            document["package"]["measures"].append(
                {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator"}}
            )
        supply_class = _translate(document).report.write_entry("HeatDistributionController.config.emitter_design_supply_class")

        planned = {"package.measures[heating_system].options.type_of_system": "air_source_heat_pump"} if new_emitters else {}
        assert supply_class is not None and supply_class.value == ("LOW_TEMPERATURE" if new_emitters else "CONVENTIONAL")
        assert supply_class.sources == {
            InventoryPaths.occurrence_option("heating_system", "type_of_system"): "conventional_gas_heating", **planned,
        }

    @pytest.mark.parametrize("inventory_power_in_watt", [None, 9000])
    def test_a_rule_says_overriding_only_where_the_house_states_a_value(self, inventory_power_in_watt: Optional[int]) -> None:
        """A planned boiler of 15 kW overrides the 9 kW the inventory states, and overrides nothing where it states none."""
        heating: Dict[str, Any] = {"type_of_system": "conventional_gas_heating"}
        if inventory_power_in_watt is not None:
            heating["power_in_watt"] = inventory_power_in_watt
        document = _baseline({"already_performed_measures.heating_system": heating})
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "conventional_gas_heating", "power_in_watt": 15000}}
        ]

        power = _translate(document).report.write_entry("imports.heating.parameters.power_in_watt")

        assert power is not None and power.value == 15000
        assert ("overriding the building inventory" in power.rule) == (inventory_power_in_watt is not None)

    def test_the_design_temperature_is_converted_from_the_country(self) -> None:
        """The country is stated and picks the temperature, so it is no default."""
        written = _translate(_baseline()).report.write_entry("Weather.constructor.for_location.heating_reference_temperature_in_celsius")

        assert written is not None and written.origin is WriteOrigin.REQUEST_CONVERTED
        assert written.sources == {InventoryPaths.COUNTRY: "IE"}
