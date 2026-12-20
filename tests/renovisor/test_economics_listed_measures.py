"""T-CTX-LISTED: measures listed at measure level are excluded from RenoVisor economics and replacements."""

import pytest

from hisim.loadtypes import ComponentType
from hisim.renovisor.economics import EconomicsStageRecords, RealizedTwin
from tests.renovisor.test_economics_context import _mockup, _oil_house, _registered, _translated

pytestmark = pytest.mark.base


class TestAListedMeasureIsNotActedOn:
    """A measure matched at measure level sits in the request but installs and replaces nothing."""

    def test_a_listed_solar_thermal_system_on_an_oil_house_names_no_subject(self) -> None:
        """The oil twin has no collector wiring: the measure is listed, reports no target and is no subject."""
        document = _oil_house()
        document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
        translated = _translated(document)
        report = translated.report.to_json()

        measure = next(row for row in report["measures"] if row["id"] == "solar_thermal_system")
        assert measure["status"] == "not_implemented_yet"
        assert measure["targets"] == []
        record = EconomicsStageRecords.of_report(report)
        assert not record.measures
        assert "SolarThermalSystem" not in record.subjects
        assert "solar_thermal_system" not in record.subjects.values()

    def test_a_listed_solar_thermal_system_does_not_replace_the_existing_collector(self) -> None:
        """The package switches the gas house to condensing oil, so the listed collector measure acts on nothing."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["solar_thermal_system"] = {"supplies": "dhw_only"}
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "condensing_oil_heating"}},
            {"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}},
        ]
        translated = _translated(document)
        report = translated.report.to_json()

        collector = _registered(translated, ComponentType.SOLAR_THERMAL_SYSTEM)
        assert collector.replaced_by_asset_classes == []
        measure = next(row for row in report["measures"] if row["id"] == "solar_thermal_system")
        assert measure["status"] == "not_implemented_yet"
        assert measure["targets"] == []
        assert "SolarThermalSystem" not in report["subjects"]

    def test_a_listed_solar_thermal_system_leaves_the_buildings_none_used(self) -> None:
        """The building's collector is none; a listed package measure must not replace that line or install one."""
        document = _oil_house()
        document["home_inventory"]["already_performed_measures"]["solar_thermal_system"] = "none"
        document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
        translated = _translated(document)
        report = translated.report.to_json()

        fields = {row["path"]: row for row in report["fields"]}
        line = fields["home_inventory.already_performed_measures.solar_thermal_system"]
        assert line["status"] == "used"
        assert line["value"] == "none"
        assert "the building has none" in line["note"]
        assert not any(
            name == "SolarThermalSystem" for name, _class_name, _config in RealizedTwin.of(translated.model).components
        )

    def test_a_listed_only_package_reads_as_a_house_with_no_measures(self) -> None:
        """The oil house plus a listed collector is its own base case, exactly as an empty package is."""
        listed = _oil_house()
        listed["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
        empty = _oil_house()
        empty["package"]["measures"] = []

        listed_report = _translated(listed).report.to_json()
        empty_report = _translated(empty).report.to_json()
        path = "house.heat_distribution.emitter_design_load_in_watt"
        line = {row["path"]: row for row in listed_report["fields"]}[path]
        empty_line = {row["path"]: row for row in empty_report["fields"]}[path]

        assert line["value"] == empty_line["value"]
        assert line["note"] == empty_line["note"]
        assert "house is its own base case" in line["note"]

    def test_a_listed_temperature_control_system_does_not_claim_the_package_installs_one(self) -> None:
        """The building has no heating control and the listed package measure installs nothing, so its none stands."""
        document = _mockup()
        document["home_inventory"]["already_performed_measures"]["temperature_control_system"] = "none"
        document["package"]["measures"] = [
            {"id": "temperature_control_system", "options": {"type_of_system": "smart_heating_control_system"}}
        ]
        translated = _translated(document)
        report = translated.report.to_json()

        fields = {row["path"]: row for row in report["fields"]}
        line = fields["home_inventory.already_performed_measures.temperature_control_system"]
        assert line["status"] == "approximated"
        assert "installs one" not in line.get("note", "")
        measure = next(row for row in report["measures"] if row["id"] == "temperature_control_system")
        assert measure["status"] == "not_implemented_yet"
        assert measure["targets"] == []
