"""RenoVisor tests for D12: solar houses use ``StratifiedDHWStorage`` and the solar measure buys it."""

from __future__ import annotations

from typing import Any, Dict, Tuple

import pytest

from hisim.loadtypes import ComponentType
from hisim.renovisor.apply_types import SelectsNothing
from hisim.renovisor.economics import EconomicsStageRecords, MainSubjects, RealizedTwin
from hisim.renovisor.economics_assets import TwinEquipment
from tests.renovisor.test_economics_context import _mockup, _oil_house, _registered, _translated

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
    """D12: houses with solar thermal get ``StratifiedDHWStorage``; non-solar houses keep ``SimpleDHWStorage``."""

    @pytest.mark.parametrize("generator", ["condensing_gas_heating", "air_source_heat_pump"])
    def test_solar_house_emits_stratified_dhw_storage_and_nonsolar_keeps_mixed(self, generator: str) -> None:
        """Both gas and heat-pump houses switch to ``dhw/stratified_cylinder`` only with solar thermal."""
        non_solar = _translated(_solar_house(generator, existing=False, planned=False))
        existing_solar = _translated(_solar_house(generator, existing=True, planned=False))
        planned_solar = _translated(_solar_house(generator, existing=False, planned=True))

        assert non_solar.model.imports["dhw"].assembly == "dhw/indirect_cylinder"
        assert _dhw_component(non_solar) == ("dhw-DHWStorage", "SimpleDHWStorage")

        for solar_run in (existing_solar, planned_solar):
            assert solar_run.model.imports["dhw"].assembly == "dhw/stratified_cylinder"
            assert _dhw_component(solar_run) == ("dhw-DHWStorage", "StratifiedDHWStorage")

    def test_oil_house_with_listed_solar_measure_stays_on_mixed_cylinder(self) -> None:
        """An oil twin has no solar wiring: the measure is listed and leaves ``SimpleDHWStorage`` untouched."""
        document = _oil_house()
        document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
        translated = _translated(document)
        report = translated.report.to_json()

        assert translated.model.imports["dhw"].assembly == "dhw/indirect_cylinder"
        assert _dhw_component(translated) == ("dhw-DHWStorage", "SimpleDHWStorage")
        assert _registered(translated, ComponentType.DOMESTIC_HOT_WATER_STORAGE).replaced_by_asset_classes == []
        assert report["subjects"].get("dhw-DHWStorage") is None
        measure = next(row for row in report["measures"] if row["id"] == "solar_thermal_system")
        assert measure["status"] == "not_implemented_yet"
        assert "bivalent stratified" not in (measure.get("note") or "")


class TestSolarThermalMeasureBuysBivalentCylinder:
    """D12 / §4.8: equipment register replacement, subject stamping, quotes, and mapping report note."""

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
        """§4.8: when both measures appear in one package, one bivalent cylinder is bought under ``solar_thermal_system``."""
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
        assert (
            report["subject_notes"]["hot_water_system"]
            == TwinEquipment.SUPERSEDED_MEASURE_NOTES[("hot_water_system", "solar_thermal_system")]
        )
        # Stage record round-trips cleanly with both measures accounted for.
        record = EconomicsStageRecords.of_report(report)
        assert set(record.measures) == {"hot_water_system", "solar_thermal_system"}
        assert "hot_water_system" in record.costless_subjects

    def test_solar_thermal_quote_keeps_collector_as_main_subject(self) -> None:
        """§4.8: a quote for ``solar_thermal_system`` prices the collector as main subject; the cylinder is an other subject."""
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

    def test_mapping_report_solar_measure_states_bivalent_cylinder_included(self) -> None:
        """D12: the mapping report's ``measures`` entry for ``solar_thermal_system`` says it includes the bivalent cylinder."""
        translated = _translated(_solar_house("condensing_gas_heating", existing=False, planned=True))
        report = translated.report.to_json()

        measure = next(row for row in report["measures"] if row["id"] == "solar_thermal_system")
        assert measure["status"] == "used"
        assert measure["note"] == SelectsNothing.SOLAR_THERMAL_BIVALENT_CYLINDER_NOTE
        assert "bivalent stratified" in measure["note"]
