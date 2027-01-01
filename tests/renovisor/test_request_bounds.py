"""D35 request bounds, derived PV/collector range checks, and published capability bounds."""

import copy
from typing import Any, Dict, List, Tuple

import pytest

from hisim.renovisor.capabilities import CapabilityDocument
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.request import ProblemCode, Request, RequestError

SOUTH = {"azimuth_in_degree": 180, "tilt_in_degree": 30}


def _mockup() -> Dict[str, Any]:
    """Return a fresh copy of the vendored v2 mockup."""
    return copy.deepcopy(ContractFiles.request_mockup())


def _stage_zero(document: Dict[str, Any]) -> Dict[str, Any]:
    """Return the ``already_performed_measures`` block of a request."""
    block: Dict[str, Any] = document["home_inventory"]["already_performed_measures"]
    return block


def _codes_of(document: Any) -> List[Tuple[str, str]]:
    """Return ``(path, code)`` for every problem of one document, or an empty list when valid."""
    try:
        Request.parse(document)
    except RequestError as error:
        return [(problem.path, problem.code.value) for problem in error.problems]
    return []


def _with_heating(**options: Any) -> Dict[str, Any]:
    """Return the mockup with its building's heating system replaced by ``options``."""
    document = _mockup()
    _stage_zero(document)["heating_system"] = dict(options)
    return document


@pytest.mark.base
class TestD35RequestBounds:
    """Published generator, buffer, battery, PV-sum, and derived collector-area bounds (D35)."""

    @pytest.mark.parametrize("option, low, high", [("scop_en14825_w35", 2.5, 10.0), ("scop_en14825_w55", 2.0, 10.0)])
    def test_a_scop_outside_its_range_is_refused(self, option: str, low: float, high: float) -> None:
        """Each SCOP is bounded by its measured assembly box: [2.5, 10] for W35 and [2, 10] for W55."""
        path = f"home_inventory.already_performed_measures.heating_system.{option}"
        for value in (low, high):
            assert _codes_of(_with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [], (option, value)
        for value in (low - 0.01, high + 0.01):
            assert _codes_of(_with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [
                (path, ProblemCode.RANGE_EXCEEDED.value)
            ], (option, value)

    @pytest.mark.parametrize(
        "option, low, high",
        [
            ("power_in_watt", 2000, 40000),
            ("power_w35_in_watt", 1000, 40000),
            ("power_w55_in_watt", 1000, 40000),
            ("storage_volume_in_liter", 50, 1000),
        ],
    )
    def test_the_rated_output_and_buffer_bounds_accept_their_ends_and_refuse_outside(
        self, option: str, low: float, high: float
    ) -> None:
        """The published generator-power and buffer boxes admit both ends and refuse one step beyond each."""
        path = f"home_inventory.already_performed_measures.heating_system.{option}"
        for value in (low, high):
            assert _codes_of(_with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [], (option, value)
        for value in (low - 1, high + 1):
            assert _codes_of(_with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [
                (path, ProblemCode.RANGE_EXCEEDED.value)
            ], (option, value)

    @pytest.mark.parametrize(
        "option, low, high",
        [("capacity_in_kwh", 0.2, 200), ("power_in_watt", 100, 100000), ("state_of_health_in_percent", 4, 100)],
    )
    def test_the_battery_bounds_accept_their_ends_and_refuse_outside(
        self, option: str, low: float, high: float
    ) -> None:
        """The battery capacity, power and state-of-health boxes admit both ends and refuse one step beyond each."""
        path = f"home_inventory.already_performed_measures.battery_system.{option}"
        for value in (low, high):
            document = _mockup()
            _stage_zero(document)["battery_system"] = {option: value}
            assert _codes_of(document) == [], (option, value)
        for value in (low - (0.01 if low < 1 else 1), high + 1):
            document = _mockup()
            _stage_zero(document)["battery_system"] = {option: value}
            assert _codes_of(document) == [(path, ProblemCode.RANGE_EXCEEDED.value)], (option, value)

    @pytest.mark.parametrize("where", ["building", "plan"])
    def test_a_photovoltaic_installation_whose_records_sum_past_the_array_range_is_refused(self, where: str) -> None:
        """Each record's bound is legal, but the translator sums them into one PV array: 60 + 60 kW exceeds 100 kW."""
        faces = [{**SOUTH, "power_in_watt": 60000}, {**SOUTH, "power_in_watt": 60000}]
        document = _mockup()
        if where == "building":
            _stage_zero(document)["photovoltaic_system"] = {"faces": faces}
            path = "home_inventory.already_performed_measures.photovoltaic_system.faces"
        else:
            document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {"faces": faces}}
            path = "package.measures[3].options.faces"

        assert _codes_of(document) == [(path, ProblemCode.RANGE_EXCEEDED.value)]

    @pytest.mark.parametrize("where", ["building", "plan"])
    def test_a_photovoltaic_installation_whose_records_sum_to_the_array_maximum_is_accepted(self, where: str) -> None:
        """Two legal records whose powers sum to the array's 100 kW top are one valid PV system."""
        faces = [{**SOUTH, "power_in_watt": 50000}, {**SOUTH, "power_in_watt": 50000}]
        document = _mockup()
        if where == "building":
            _stage_zero(document)["photovoltaic_system"] = {"faces": faces}
        else:
            document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {"faces": faces}}

        assert _codes_of(document) == []

    @pytest.mark.parametrize("where", ["building", "plan"])
    def test_a_collectors_derived_area_outside_its_assembly_range_is_refused(self, where: str) -> None:
        """A face of 400 m2 at 100 % would write a 400 m2 collector, past the assembly's 100 m2 maximum."""
        document = _mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"][0]["area_in_m2"] = 400.0
        faces = [{**SOUTH, "used_area_in_percent": 100}]
        if where == "building":
            _stage_zero(document)["solar_thermal_system"] = {"supplies": "dhw_only", "faces": faces}
            path = "home_inventory.already_performed_measures.solar_thermal_system.faces"
        else:
            document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only", "faces": faces}}]
            path = "package.measures[0].options.faces"

        assert _codes_of(document) == [(path, ProblemCode.RANGE_EXCEEDED.value)]

    def test_a_collectors_derived_area_below_the_assembly_floor_is_refused(self) -> None:
        """A 1 m2 face at 0.5 % derives 0.005 m2, below the 0.01 m2 collector assembly floor."""
        document = _mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"][0]["area_in_m2"] = 1.0
        document["package"]["measures"] = [
            {"id": "solar_thermal_system", "options": {"supplies": "dhw_only", "faces": [{**SOUTH, "used_area_in_percent": 0.5}]}},
        ]

        assert _codes_of(document) == [("package.measures[0].options.faces", ProblemCode.RANGE_EXCEEDED.value)]

    def test_a_collectors_derived_area_inside_its_assembly_range_is_accepted(self) -> None:
        """The contract's smallest share on the mockup's 76 m2 face derives 0.076 m2, inside the assembly's floor."""
        document = _mockup()
        document["package"]["measures"] = [
            {"id": "solar_thermal_system", "options": {"supplies": "dhw_only", "faces": [{**SOUTH, "used_area_in_percent": 0.1}]}},
        ]

        assert _codes_of(document) == []


@pytest.mark.renovisor_probes
def test_d35_bounds_are_published_in_the_capability_document(capability_document: CapabilityDocument) -> None:
    """Every D35 narrowed/closed bound is published with exact minimum and maximum in the capability document."""
    fields = {entry["path"]: entry for entry in capability_document.body["fields"]}
    stage_zero = "home_inventory.already_performed_measures"
    expected_bounds = {
        "heating_system.scop_en14825_w35": (2.5, 10),
        "heating_system.scop_en14825_w55": (2.0, 10),
        "heating_system.power_in_watt": (2000, 40000),
        "heating_system.power_w35_in_watt": (1000, 40000),
        "heating_system.power_w55_in_watt": (1000, 40000),
        "heating_system.storage_volume_in_liter": (50, 1000),
        "battery_system.power_in_watt": (100, 100000),
        "battery_system.capacity_in_kwh": (0.2, 200),
        "battery_system.state_of_health_in_percent": (4, 100),
    }
    for name, expected in expected_bounds.items():
        entry = fields[f"{stage_zero}.{name}"]
        assert (entry["minimum"], entry["maximum"]) == expected, name
