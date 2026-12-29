"""RenoVisor houses with a solar collector have the hot-water cylinder in layers, and a planned collector brings it along."""

from __future__ import annotations

import json
from typing import Any, Dict, Tuple

import pytest

from hisim.loadtypes import ComponentType
from hisim.renovisor.economics import EconomicsStageRecords, MainSubjects, RealizedTwin
from hisim.renovisor.economics_assets import TwinEquipment
from tests.renovisor.test_economics_context import _mockup, _registered, _translated

pytestmark = pytest.mark.base


def _dhw_component(translated: Any) -> Tuple[str, str]:
    """Return ``(component_name, class_name)`` of the DHW cylinder realized by *translated*."""
    for name, class_name, _config in RealizedTwin.of(translated.model).components:
        if class_name in ("SimpleDHWStorage", "StratifiedDHWStorage"):
            return name, class_name
    raise AssertionError("Translated twin carries no DHW storage component")


def _solar_house(generator: str = "condensing_gas_heating", *, existing: bool = False, planned: bool = False) -> Dict[str, Any]:
    """Return a RenoVisor request with *generator* and optional existing / planned solar thermal."""
    document = _mockup()
    document["home_inventory"]["already_performed_measures"]["heating_system"] = {
        "type_of_system": generator,
        "installation_year": 2012,
    }
    document["package"]["measures"] = []
    if existing:
        document["home_inventory"]["already_performed_measures"]["solar_thermal_system"] = {
            "supplies": "dhw_only",
            "faces": [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 15}],
        }
    if planned:
        document["package"]["measures"].append(
            {
                "id": "solar_thermal_system",
                "options": {
                    "supplies": "dhw_only",
                    "faces": [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 15}],
                },
            }
        )
    return document


class TestSolarHousesUseStratifiedCylinder:
    """Houses with a collector, existing or planned, have ``StratifiedDHWStorage``; the others keep ``SimpleDHWStorage``."""

    @pytest.mark.parametrize("generator", ["condensing_gas_heating", "air_source_heat_pump", "conventional_oil_heating"])
    def test_solar_house_emits_stratified_dhw_storage_and_nonsolar_keeps_mixed(self, generator: str) -> None:
        """Houses with any generator switch to ``dhw/stratified_cylinder`` only with solar thermal."""
        non_solar = _translated(_solar_house(generator, existing=False, planned=False))
        existing_solar = _translated(_solar_house(generator, existing=True, planned=False))
        planned_solar = _translated(_solar_house(generator, existing=False, planned=True))

        assert non_solar.model.imports["dhw"].assembly == "dhw/indirect_cylinder"
        assert _dhw_component(non_solar) == ("dhw-DHWStorage", "SimpleDHWStorage")

        for solar_run in (existing_solar, planned_solar):
            assert solar_run.model.imports["dhw"].assembly == "dhw/stratified_cylinder"
            assert _dhw_component(solar_run) == ("dhw-DHWStorage", "StratifiedDHWStorage")


class TestSolarThermalMeasureBuysBivalentCylinder:
    """A planned collector replaces the hot-water cylinder: the register, the cost subjects, the quote and the report's note."""

    @pytest.mark.parametrize("generator", ["condensing_gas_heating", "air_source_heat_pump"])
    def test_solar_measure_replaces_existing_mixed_cylinder_and_stamps_bivalent_cylinder(self, generator: str) -> None:
        """Installing solar thermal replaces the old mixed cylinder and files the new one under ``solar_thermal_system``."""
        translated = _translated(_solar_house(generator, existing=False, planned=True))
        report = translated.report.to_json()

        cylinder = _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE)
        assert cylinder.replaced_by_asset_classes == [ComponentType.DOMESTIC_HOT_WATER_STORAGE]
        assert report["subjects"]["solar-Collector"] == "solar_thermal_system"
        assert report["subjects"]["dhw-DHWStorage"] == "solar_thermal_system"
        assert report["replaces_subjects"]["dhw-DHWStorage"] == ["dhw-DHWStorage"]

    def test_existing_solar_house_registers_stratified_cylinder_as_kept_in_reference(self) -> None:
        """A house that already carries a solar collector registers its ``StratifiedDHWStorage`` as kept."""
        translated = _translated(_solar_house("condensing_gas_heating", existing=True, planned=False))
        report = translated.report.to_json()

        cylinder = _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE)
        assert cylinder.replaced_by_asset_classes == []
        assert report["subjects"].get("dhw-DHWStorage") is None

    def test_hot_water_measure_on_existing_solar_house_replaces_stratified_cylinder(self) -> None:
        """Replacing hot water without solar measure replaces the existing stratified cylinder under ``hot_water_system``."""
        document = _solar_house("condensing_gas_heating", existing=True, planned=False)
        document["package"]["measures"] = [
            {"id": "hot_water_system", "options": {"type_of_system": "from_space_heating_cylinder"}}
        ]
        translated = _translated(document)
        report = translated.report.to_json()

        assert _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE).replaced_by_asset_classes == [
            ComponentType.DOMESTIC_HOT_WATER_STORAGE
        ]
        assert report["subjects"]["dhw-DHWStorage"] == "hot_water_system"

    def test_package_with_hot_water_and_solar_thermal_buys_one_bivalent_cylinder_under_solar(self) -> None:
        """A package with both measures buys one cylinder, under ``solar_thermal_system``, wherever the measures stand in it."""
        document = _solar_house("condensing_gas_heating", existing=False, planned=True)
        document["package"]["measures"].insert(
            0, {"id": "hot_water_system", "options": {"type_of_system": "from_space_heating_cylinder"}}
        )
        translated = _translated(document)
        report = translated.report.to_json()

        assert _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE).replaced_by_asset_classes == [
            ComponentType.DOMESTIC_HOT_WATER_STORAGE
        ]
        assert report["subjects"]["solar-Collector"] == "solar_thermal_system"
        assert report["subjects"]["dhw-DHWStorage"] == "solar_thermal_system"
        assert report["subjects"]["hot_water_system"] == "hot_water_system"
        assert "hot_water_system" in report["costless_subjects"]
        note = report["subject_notes"]["hot_water_system"]
        assert "solar_thermal_system, which installs the bivalent" in note and "hot_water_system buys no second cylinder" in note
        # Stage record round-trips cleanly with both measures accounted for.
        record = EconomicsStageRecords.of_report(report)
        assert set(record.measures) == {"hot_water_system", "solar_thermal_system"}
        assert "hot_water_system" in record.costless_subjects

    def test_solar_thermal_quote_keeps_collector_as_main_subject(self) -> None:
        """A quote for ``solar_thermal_system`` is filed on the collector; the cylinder is one of the measure's other subjects."""
        rule = MainSubjects.rule_of("solar_thermal_system")
        assert rule is not None
        assert MainSubjects.BY_ASSET_CLASS["solar_thermal_system"] == frozenset({ComponentType.SOLAR_THERMAL_SYSTEM})

        main, others = rule.resolve(
            "solar_thermal_system",
            1,
            {
                "solar-Collector": ComponentType.SOLAR_THERMAL_SYSTEM,
                "dhw-DHWStorage": ComponentType.DOMESTIC_HOT_WATER_STORAGE,
            },
        )
        assert main == "solar-Collector"
        assert others == ("dhw-DHWStorage",)

    def test_every_pair_of_measures_that_buy_the_same_equipment_has_a_note(self) -> None:
        """A measure that buys nothing because another one of the package buys the same equipment has its reason in the table."""
        pairs = {
            (superseded, buyer)
            for equipment in TwinEquipment.ALL
            for place, buyer in enumerate(equipment.all_measure_ids())
            for superseded in equipment.all_measure_ids()[place + 1 :]
        }
        assert set(TwinEquipment.SUPERSEDED_MEASURE_NOTES) == pairs

    def test_mapping_report_solar_measure_states_bivalent_cylinder_included(self) -> None:
        """The report's line of a planned ``solar_thermal_system`` says that it brings the cylinder."""
        translated = _translated(_solar_house("condensing_gas_heating", existing=False, planned=True))
        report = translated.report.to_json()

        measure = next(row for row in report["measures"] if row["id"] == "solar_thermal_system")
        assert measure["status"] == "used"
        assert measure["note"].startswith("includes the bivalent stratified hot-water cylinder")
        assert measure["note"].endswith("replacing the existing cylinder")

    def test_the_existing_collector_carries_no_note_about_a_new_cylinder(self) -> None:
        """The line of a collector the building already has says nothing about a cylinder that is bought."""
        report = _translated(_solar_house("condensing_gas_heating", existing=True, planned=False)).report.to_json()
        assert "bivalent" not in json.dumps(report)
