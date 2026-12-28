"""Tests for the site Building's tag selector of the heat devices give to its heated zone or take from it (D39)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping

import pytest
import yaml

from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.errors import EnergySystemError
from hisim.energy_system.model import AggregatorFeed
from tests.assemblies.helpers import Real, build_text, expand_text, site
from tests.assemblies.isolation import isolation_document
from tests.assemblies.partners import TestPartnerRegistry
from tests.assemblies.samples import ParameterSpace


def selected_heat_sources(
    document: Dict[str, Any], directory: Path, resolver: AssemblyResolver
) -> List[str]:
    """The sources the Building selects through its heat tag in an isolation document, as built."""
    built = build_text(str(yaml.safe_dump(document, sort_keys=False)), directory, resolver=resolver)
    return [
        feed.source
        for feed in built.model.components["Building"].inputs
        if isinstance(feed, AggregatorFeed) and feed.tags == ("HEAT_TO_BUILDING",)
    ]


@pytest.mark.assemblies
def test_the_test_building_reads_the_heat_every_located_device_beside_it_releases_into_the_heated_zone(
    tmp_path: Path,
) -> None:
    """The test building selects the heated-zone heat of every tank and battery beside it.

    Catches a tank or a battery whose ``HeatToHeatedZoneInWatt`` the test building does not read, which the run
    refuses (D-h).

    Beside a boiler the building selects the subject's buffer and the partner cylinder; beside the cylinder under
    test the subject's cylinder and the heat pump's partner buffer; beside the battery under test it selects the
    subject; beside a PV array it selects the array's inverter instead.
    """
    resolver = AssemblyResolver([Real.LIBRARY])
    registry = TestPartnerRegistry.from_directories(resolver.directories)
    for path, expected in (
        ("heating/gas_condensing_boiler", {"subject-Buffer", "DHWStorage"}),
        ("dhw/indirect_cylinder", {"Buffer", "subject-DHWStorage"}),
        ("dhw/stratified_cylinder", {"Buffer", "subject-DHWStorage"}),
        ("heating/district_heating", {"DHWStorage"}),
        ("storage/battery", {"PVArray", "subject-Battery"}),
        ("pv/array", {"subject-PVSystem"}),
    ):
        assembly = resolver.resolve(path, "test")
        document = isolation_document(assembly, ParameterSpace(assembly.model).defaults(), registry)
        assert document["components"]["Building"]["observes"] == [{"flow": ["HEAT_TO_BUILDING", "HEATING_OF_ROOM_AIR", "COOLING_OF_ROOM_AIR"]}], path
        assert not {
            port
            for port in (document["components"]["Building"].get("optional-bind") or {})
            if port.endswith("_heat")
        }, path
        assert set(selected_heat_sources(document, tmp_path / path.replace("/", "_"), resolver)) == expected, path


@pytest.mark.assemblies
def test_the_test_building_reads_the_heat_of_the_pv_inverter_beside_it(tmp_path: Path) -> None:
    """Catches a PV array whose ``HeatToHeatedZoneInWatt`` the test building does not select, which the run refuses (D-h).

    Beside the PV array under test the building selects the subject inverter; beside a battery it selects the
    partner ``PVArray`` it is sized from; beside a boiler it selects the buffer and cylinder, no array.
    """
    resolver = AssemblyResolver([Real.LIBRARY])
    registry = TestPartnerRegistry.from_directories(resolver.directories)
    for path, expected in (
        ("pv/array", {"subject-PVSystem"}),
        ("storage/battery", {"PVArray"}),
        ("heating/gas_condensing_boiler", set()),
    ):
        assembly = resolver.resolve(path, "test")
        document = isolation_document(assembly, ParameterSpace(assembly.model).defaults(), registry)
        selected = set(selected_heat_sources(document, tmp_path / path.replace("/", "_"), resolver))
        assert {source for source in selected if "PV" in source} == expected, path


@pytest.mark.assemblies
def test_the_test_building_observes_as_every_composed_building_does() -> None:
    """Catches the test partner Building keeping an obsolete heat port or diverging from the composed files (D39)."""
    registry = TestPartnerRegistry.from_directories([Real.LIBRARY])
    partner = dict(registry.partners["Building"].component)
    obsolete = {"pv_heat", "battery_heat", "cylinder_heat", "buffer_heat"}
    assert partner["observes"] == [{"flow": ["HEAT_TO_BUILDING", "HEATING_OF_ROOM_AIR", "COOLING_OF_ROOM_AIR"]}]
    assert not obsolete & set(partner.get("ports") or {})
    assert not any(isinstance(item, Mapping) and item.get("$port") in obsolete for item in partner.get("inputs") or [])
    composed = sorted(Real.ENERGY_SYSTEMS.glob("*.composed.energy_system.yaml"))
    assert composed
    for path in composed:
        building = yaml.safe_load(path.read_text(encoding="utf-8"))["components"]["Building"]
        assert building["observes"] == partner["observes"], path
        assert not obsolete & set(building.get("ports") or {}), path
        assert not any(
            isinstance(item, Mapping) and item.get("$port") in obsolete for item in building.get("inputs") or []
        ), path


@pytest.mark.assemblies
def test_building_heat_selector_allows_zero_heat_releasing_devices(tmp_path: Path) -> None:
    """Catches Building failing with EF-7S when zero heat-releasing devices exist (D39: 0..N sources)."""
    text = site(
        Real.WEATHER,
        Real.OCCUPANCY,
        Real.ROOM_THERMOSTAT,
        Real.HEATING_CURVE_BESIDE_BUILDING,
        Real.BUILDING,
    )
    built = build_text(text, tmp_path)
    heat = [item for item in built.model.components["Building"].inputs if isinstance(item, AggregatorFeed)]
    assert heat == []


@pytest.mark.assemblies
def test_building_heat_selector_still_refuses_unmatched_non_empty_selector(tmp_path: Path) -> None:
    """Catches allow_empty masking a typo or wrong flow selector on Building instead of raising EF-7S."""
    bad_building = Real.BUILDING.replace(
        "observes: [{flow: [HEAT_TO_BUILDING, HEATING_OF_ROOM_AIR, COOLING_OF_ROOM_AIR]}]",
        "observes: [{flow: ELECTRICITY_CONSUMPTION_UNCONTROLLED}]",
    )
    text = site(
        Real.WEATHER,
        Real.OCCUPANCY,
        Real.ROOM_THERMOSTAT,
        Real.HEATING_CURVE_BESIDE_BUILDING,
        bad_building,
    )
    with pytest.raises(EnergySystemError, match="EF-7S"):
        build_text(text, tmp_path)


@pytest.mark.assemblies
@pytest.mark.parametrize(
    ("parameters", "expected"),
    [({}, {}), ({"location": "HEATED_ZONE"}, {"installation_location": "HEATED_ZONE"})],
)
def test_a_composed_house_states_where_its_car_battery_stands(
    parameters: Dict[str, str], expected: Dict[str, str]
) -> None:
    """Catches a car assembly that drops the location an import states, or whose default is not the class's own.

    The expansion writes no value that equals the class's default, so the car battery's entry stays empty without one.
    """
    path = Real.ENERGY_SYSTEMS / "household_heatpump_car_building_sizer.composed.energy_system.yaml"
    document: Dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["imports"]["car"]["parameters"] = parameters
    flat, _ = expand_text(str(yaml.safe_dump(document, sort_keys=False)))
    assert flat.components["car-CarBattery"].config == expected
