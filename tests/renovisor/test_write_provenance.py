"""Unit tests for per-field write provenance and sent-vs-written mapping-report values."""

from __future__ import annotations

from typing import Any, ClassVar, Dict, List, Optional

import pytest

from hisim.renovisor import write_provenance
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
            assert set(row) == {"field", "value", "origin", "sources", "rule"}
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
        assert facade_write.sources["package.measures[id=external_insulation].options"] == {"material": "wood_fiber_rigid_board", "thickness_in_mm": 120}
        assert "external_insulation: 120 mm at" in facade_write.rule

        roof_shape_line = system.report.line(InventoryPaths.ROOF_SHAPE)
        assert roof_shape_line is not None and roof_shape_line.value == "pitched"

    def test_competing_pv_tilt_sources_name_winner_in_rule(self) -> None:
        """The tilt comes from the record's face where it names one, and from roof.shape where it does not; the sources name the one read."""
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
        tilt_from_face = with_face_tilt.report.write_entry("imports.pv.instances.azimuth_180_tilt_45.tilt_in_degree")
        assert tilt_from_face is not None
        assert tilt_from_face.origin is WriteOrigin.REQUEST_DIRECT
        assert tilt_from_face.value == 45
        assert tilt_from_face.sources == {"home_inventory.already_performed_measures.photovoltaic_system.faces[0].tilt_in_degree": 45}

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

        planned = {"package.measures[id=heating_system].options.type_of_system": "air_source_heat_pump"} if new_emitters else {}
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


class TestTheBatteryInForce:
    """A planned battery takes the place of the building's, so only the one the simulation runs decides what the report says."""

    CAPACITY: ClassVar[str] = "imports.battery.instances.battery.capacity_in_kwh"
    POWER: ClassVar[str] = "imports.battery.instances.battery.power_in_watt"
    PLANNED: ClassVar[str] = "package.measures[id=battery_system].options"
    INSTALLED: ClassVar[str] = "home_inventory.already_performed_measures.battery_system"

    @classmethod
    def report(cls, installed: Any, planned: Optional[Dict[str, Any]] = None) -> MappingReport:
        """Return the report of a house with one battery installed and another planned."""
        document = _baseline({"already_performed_measures.battery_system": installed})
        if planned is not None:
            document["package"]["measures"] = [{"id": "battery_system", "options": planned}]
        report: MappingReport = _translate(document).report
        return report

    def test_a_planned_battery_stating_only_its_power_is_no_copy_of_the_installed_capacity(self) -> None:
        """2,500 W at 500 W per kWh are 5 kWh; the 8 kWh of the battery it replaces decide nothing."""
        written = self.report({"capacity_in_kwh": 8, "state_of_health_in_percent": 70}, {"power_in_watt": 2500}).write_entry(self.CAPACITY)

        assert written is not None and (written.value, written.origin) == (5.0, WriteOrigin.REQUEST_CONVERTED)
        assert written.sources == {
            f"{self.PLANNED}.capacity_in_kwh": None, f"{self.PLANNED}.state_of_health_in_percent": None, f"{self.PLANNED}.power_in_watt": 2500,
        }
        assert "read back from the stated power" in written.rule

    def test_a_planned_capacity_names_nothing_of_the_battery_it_replaces(self) -> None:
        """The planned 10 kWh are new: neither the installed capacity nor its state of health stands beside them."""
        report = self.report({"capacity_in_kwh": 8, "state_of_health_in_percent": 70, "power_in_watt": 3000}, {"capacity_in_kwh": 10})
        capacity, power = report.write_entry(self.CAPACITY), report.write_entry(self.POWER)

        assert capacity is not None and (capacity.value, capacity.origin) == (10.0, WriteOrigin.REQUEST_DIRECT)
        assert capacity.rule.startswith("Copied directly from planned battery_system")
        assert capacity.sources == {f"{self.PLANNED}.capacity_in_kwh": 10, f"{self.PLANNED}.state_of_health_in_percent": None}
        assert power is not None and power.sources == {f"{self.PLANNED}.power_in_watt": None, f"{self.PLANNED}.capacity_in_kwh": 10}

    def test_a_capacity_sent_as_null_is_a_default(self) -> None:
        """The building states 2,500 W and null for the capacity, so its line names the 5 kWh simulated."""
        line = self.report({"capacity_in_kwh": None, "power_in_watt": 2500}).line(f"{self.INSTALLED}.capacity_in_kwh")

        assert line is not None and (line.status, line.value) == (ReportStatus.DEFAULTED, 5.0)

    @pytest.mark.parametrize("installed, says_how_it_is_sized", [({"capacity_in_kwh": 10}, False), ({}, True)])
    def test_a_scaled_capacity_says_when_the_rated_one_is_not_stated(self, installed: Dict[str, Any], says_how_it_is_sized: bool) -> None:
        """At 80 % of its health a battery of unstated size is a share of a capacity the translator chose."""
        written = self.report({**installed, "state_of_health_in_percent": 80}).write_entry(self.CAPACITY)

        assert written is not None and written.origin is WriteOrigin.REQUEST_CONVERTED
        assert written.sources == {
            f"{self.INSTALLED}.capacity_in_kwh": installed.get("capacity_in_kwh"), f"{self.INSTALLED}.state_of_health_in_percent": 80,
        }
        assert ("; the rated capacity is 1 day(s)" in written.rule) == says_how_it_is_sized


class TestValuesThatDecideNothing:
    """What the request states and the translator does not use is no source of a written value, or is named as overridden."""

    HEAT_PUMP: ClassVar[Dict[str, Any]] = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}
    MEASURES: ClassVar[str] = "already_performed_measures"

    @pytest.mark.parametrize("stated_in_celsius", [None, 45])
    def test_the_heat_pumps_flow_temperature_overrides_a_stated_one(self, stated_in_celsius: Optional[int]) -> None:
        """The stated 45 degrees are listed as overridden, and nothing is listed where nothing is stated."""
        emitters: Dict[str, Any] = {"type_of_system": "conventional_radiator"}
        if stated_in_celsius is not None:
            emitters["design_flow_temperature_in_celsius"] = stated_in_celsius
        report = _translate(
            _baseline({f"{self.MEASURES}.heating_system": {"type_of_system": "air_source_heat_pump"}, f"{self.MEASURES}.heat_distribution_system": emitters})
        ).report
        flow = report.write_entry("imports.heating.parameters.flow_temperature_in_celsius")

        path = InventoryPaths.occurrence_option("heat_distribution_system", "design_flow_temperature_in_celsius")
        assert flow is not None and flow.sources == ({} if stated_in_celsius is None else {path: stated_in_celsius})
        assert ("overriding the stated design flow temperature" in flow.rule) == (stated_in_celsius is not None)

    def test_a_flow_temperature_the_plan_makes_obsolete_keeps_the_value_sent(self) -> None:
        """The line of the house's 55 degrees says what was sent, although the new heat pump does not use it."""
        document = _baseline(
            {f"{self.MEASURES}.heat_distribution_system": {"type_of_system": "conventional_radiator", "design_flow_temperature_in_celsius": 55}}
        )
        document["package"]["measures"] = [self.HEAT_PUMP]
        line = _translate(document).report.line(InventoryPaths.occurrence_option("heat_distribution_system", "design_flow_temperature_in_celsius"))

        assert line is not None and (line.status, line.value) == (ReportStatus.APPROXIMATED, 55)

    @pytest.mark.parametrize("planned", ["outdoor_air_heat_pump_water_heater", "from_space_heating_combi"])
    def test_the_houses_hot_water_line_keeps_the_houses_type_and_volume(self, planned: str) -> None:
        """A planned type and its 300 l stand in the package; the house's own lines and the written 200 l are the house's."""
        path = InventoryPaths.occurrence("hot_water_system")
        document = _baseline({f"{self.MEASURES}.hot_water_system": {"type_of_system": "from_space_heating_cylinder", "storage_volume_in_liter": 200}})
        document["package"]["measures"] = [{"id": "hot_water_system", "options": {"type_of_system": planned, "storage_volume_in_liter": 300}}]
        report = _translate(document).report
        line, volume = report.line(f"{path}.type_of_system"), report.write_entry("imports.dhw.parameters.volume_in_liter")

        assert line is not None and line.value == "from_space_heating_cylinder"
        assert volume is not None and (volume.value, volume.sources) == (200.0, {f"{path}.storage_volume_in_liter": 200})

    @pytest.mark.parametrize("stated, reason", [("none", "the house states none and the planned heat generator needs them"), (None, "the request states none")])
    def test_defaulted_emitters_say_whether_the_house_states_none(self, stated: Optional[str], reason: str) -> None:
        """An electrically heated house without a water circuit has said so; a house that says nothing has not."""
        document = _baseline(
            {
                f"{self.MEASURES}.heating_system": {"type_of_system": "electric_heating"},
                f"{self.MEASURES}.hot_water_system": {"type_of_system": "electric_storage_water_heater"},
                f"{self.MEASURES}.heat_distribution_system": stated,
            }
        )
        document["package"]["measures"] = [self.HEAT_PUMP]
        written = _translate(document).report.write_entry("HeatDistributionController.config.heating_system")

        assert written is not None and written.origin is WriteOrigin.REQUEST_DEFAULT
        assert reason in written.rule

    @pytest.mark.parametrize("house", ["surface_heating", None])
    def test_a_planned_warm_air_heating_does_not_decide_the_emitters(self, house: Optional[str]) -> None:
        """Warm-air heating has no model, so the house's floor heating stays, or the default where the house states nothing.

        Catches a rule that calls the floor heating written into the file a translation of the planned warm air.
        """
        document = _baseline({f"{self.MEASURES}.heat_distribution_system": None if house is None else {"type_of_system": house}})
        document["package"]["measures"] = [{"id": "heat_distribution_system", "options": {"type_of_system": "warm_air_heating"}}]
        written = _translate(document).report.write_entry("HeatDistributionController.config.heating_system")

        assert written is not None and written.value == ("RADIATOR" if house is None else "FLOORHEATING")
        assert written.origin is (WriteOrigin.REQUEST_DEFAULT if house is None else WriteOrigin.REQUEST_CONVERTED)
        assert written.sources["package.measures[id=heat_distribution_system].options.type_of_system"] == "warm_air_heating"
        assert "HiSim has no model of the planned 'warm_air_heating'" in written.rule and "Mapped" not in written.rule


class TestThePlanOverTheHouse:
    """Where the plan and the house both state something, the rule names the one that decided."""

    MEASURES: ClassVar[str] = "already_performed_measures"

    def test_a_planned_set_point_overrides_the_houses(self) -> None:
        """The house's 21 degrees stay in its line; 18 are written, from the plan."""
        path = InventoryPaths.occurrence_option("temperature_setpoints", "heating_setpoint_in_celsius")
        document = _baseline({f"{self.MEASURES}.temperature_setpoints": {"heating_setpoint_in_celsius": 21}})
        document["package"]["measures"] = [{"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": 18}}]
        report = _translate(document).report
        line, written = report.line(path), report.write_entry("RoomThermostat.config.set_heating_temperature_in_celsius")

        assert line is not None and line.value == 21
        assert written is not None and (written.value, written.origin) == (18, WriteOrigin.REQUEST_DIRECT)
        assert written.sources == {path: 21, "package.measures[id=temperature_setpoints].options.heating_setpoint_in_celsius": 18}
        assert "planned temperature_setpoints measure, overriding the building inventory" in written.rule

    @pytest.mark.parametrize("house_output", [{}, {"power_w35_in_watt": 9000}, {"power_w55_in_watt": 8000}])
    def test_a_planned_heat_pump_output_overrides_what_the_house_states(self, house_output: Dict[str, int]) -> None:
        """The planned 11 kW are copied; the old heat pump's output, at whichever temperature, is named as overridden."""
        stated = {InventoryPaths.occurrence_option("heating_system", option): power for option, power in house_output.items()}
        power = write_provenance.heat_pump_output(
            stated.get, "power_w55_in_watt", ("power_w35_in_watt", "power_w55_in_watt"), {"power_w55_in_watt": 11000},
            rating_flow_in_celsius=55.0, competing_count=1,
        )

        assert power.origin is WriteOrigin.REQUEST_DIRECT
        assert ("overriding the building inventory" in power.rule) == bool(house_output)

    @pytest.mark.parametrize("house, planned, whose", [
        ("conventional_gas_heating", {"type_of_system": "conventional_lpg_heating"}, "planned"),
        ("conventional_lpg_heating", None, "building inventory"),
    ])
    def test_the_lpg_tank_names_whose_generator_burns_the_gas(self, house: str, planned: Optional[Dict[str, str]], whose: str) -> None:
        """A gas boiler replaced by one for LPG and a house that burns LPG already get the same tank for different reasons."""
        path = InventoryPaths.occurrence_option("heating_system", "type_of_system")
        supply = write_provenance.lpg_supply({path: house, InventoryPaths.COUNTRY: "IE"}.get, path, planned)

        assert supply.origin is WriteOrigin.REQUEST_CONVERTED
        assert f"the generator of the {whose} heating_system" in supply.rule

    @pytest.mark.parametrize("house, planned, reason", [
        ({}, False, "the building inventory states an insulated tank."),
        ("none", True, "the planned hot_water_tank_and_pipe_insulation insulates the tank, overriding the building inventory."),
        (None, True, "the planned hot_water_tank_and_pipe_insulation insulates the tank."),
    ])
    def test_the_tanks_insulation_names_who_states_it(self, house: Any, planned: bool, reason: str) -> None:
        """An insulated tank is the house's own or the plan's, which wins over a house that states none."""
        name = "hot_water_tank_and_pipe_insulation"
        key = InventoryPaths.occurrence(name)
        stated = {key: house, f"{InventoryPaths.PACKAGE}.measures": [{"id": name}] if planned else []}
        written = write_provenance.tank_insulation(stated.get, key, planned)

        assert written.rule.endswith(f"because {reason}")
        assert written.sources == {key: house, **({f"package.measures[id={name}].options": {}} if planned else {})}


class TestTheInsulatedFacade:
    """The U-value of an insulated facade names what fills the gaps of the request."""

    FACADE: ClassVar[str] = "building_config.envelope_details.facade"
    FIELD: ClassVar[str] = "Building.config.facade_u_value_in_watt_per_m2_per_kelvin"

    def test_an_unstated_u_value_and_thickness_name_the_archetype_and_the_country(self) -> None:
        """The archetype gives the U-value before the measure, and the country's grant can ask for a thicker layer."""
        document = _baseline({f"{self.FACADE}.u_value_in_watt_per_m2_per_kelvin": None})
        document["package"]["measures"] = [{"id": "external_insulation", "options": {"material": "wood_fiber_rigid_board"}}]
        written = _translate(document).report.write_entry(self.FIELD)

        assert written is not None and " mm by default at " in written.rule
        assert (written.sources[InventoryPaths.COUNTRY], written.sources[InventoryPaths.CONSTRUCTION_YEAR]) == ("IE", 1975)
        assert {InventoryPaths.TABULA_BUILDING_TYPE, InventoryPaths.RETROFIT_STATUS} <= set(written.sources)

    def test_a_cavity_fill_names_the_width_of_the_cavity(self) -> None:
        """Half of a 60 mm cavity is a layer of 30 mm, so the width is a source of the U-value; the archetype and the country are none."""
        document = _baseline({f"{self.FACADE}.cavity_width_in_mm": 60})
        document["package"]["measures"] = [{"id": "cavity_wall_insulation", "options": {"material": "glass_wool", "fill_extent_in_percent": 50}}]
        written = _translate(document).report.write_entry(self.FIELD)

        assert written is not None and "cavity_wall_insulation: 30 mm at " in written.rule
        assert written.sources == {
            f"home_inventory.{self.FACADE}.u_value_in_watt_per_m2_per_kelvin": 1.78,
            f"home_inventory.{self.FACADE}.cavity_width_in_mm": 60,
            "package.measures[id=cavity_wall_insulation].options": {"material": "glass_wool", "fill_extent_in_percent": 50},
        }


class TestTheCollector:
    """The collector's area and orientation name the face records they come from, the plan's or the building's."""

    INSTALLED: ClassVar[str] = "home_inventory.already_performed_measures.solar_thermal_system.faces"
    PLANNED: ClassVar[str] = "package.measures[id=solar_thermal_system].options.faces"
    ROOF: ClassVar[List[Dict[str, Any]]] = [
        {"azimuth_in_degree": 180, "tilt_in_degree": 30, "area_in_m2": 30}, {"azimuth_in_degree": 90, "tilt_in_degree": 30, "area_in_m2": 20},
    ]
    SOUTH: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 20}
    EAST: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 90, "tilt_in_degree": 30, "used_area_in_percent": 20}
    UNKNOWN: ClassVar[Dict[str, Any]] = {"power_in_watt": 9000}

    @pytest.mark.parametrize("planned", [None, [EAST]])
    def test_only_the_records_in_force_are_sources(self, planned: Optional[List[Dict[str, Any]]]) -> None:
        """6 m2 on the south face are the house's; a plan's 4 m2 on the east face replace them."""
        document = _baseline(
            {"building_config.envelope_details.roof.faces": self.ROOF, "already_performed_measures.solar_thermal_system": {"faces": [self.SOUTH]}}
        )
        if planned is not None:
            document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"faces": planned}}]
        report = _translate(document).report
        area = report.write_entry("imports.solar.parameters.area_in_m2")
        azimuth = report.write_entry("imports.solar.parameters.azimuth_in_degree")

        records = {self.INSTALLED: [self.SOUTH]} if planned is None else {self.PLANNED: planned}
        whose = "building inventory" if planned is None else "planned"
        assert area is not None and (area.value, area.origin) == (6.0 if planned is None else 4.0, WriteOrigin.REQUEST_CONVERTED)
        assert area.sources == {**records, InventoryPaths.ROOF_FACES: self.ROOF} and whose in area.rule
        assert azimuth is not None and (azimuth.sources, azimuth.origin) == (records, WriteOrigin.REQUEST_DIRECT) and whose in azimuth.rule

    def test_a_record_without_a_face_does_not_orient_the_collector(self) -> None:
        """The orientation is the largest record's of those naming a face, and the rule says so."""
        tilt = _translate(
            _baseline(
                {
                    "building_config.envelope_details.roof.faces": self.ROOF,
                    "already_performed_measures.solar_thermal_system": {"faces": [self.UNKNOWN, self.EAST]},
                }
            )
        ).report.write_entry("imports.solar.parameters.tilt_in_degree")

        assert tilt is not None and tilt.origin is WriteOrigin.REQUEST_CONVERTED
        assert "of the largest building inventory solar_thermal_system.faces record that names a roof face" in tilt.rule
