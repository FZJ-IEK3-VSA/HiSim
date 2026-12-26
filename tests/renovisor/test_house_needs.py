"""An insulation measure needs a certain house: a contradicting one is refused, an unstated one is assumed and reported."""

import copy
from typing import Any, Dict, List, Optional

import pytest

from hisim.renovisor.apply import apply
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.house_needs import HouseNeeds
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import CatalogueTable, ProblemCode, Request, RequestError
from hisim.renovisor.translate import Translator
from hisim.renovisor.whitelist import Whitelist


def inventory_with(path: str, value: Any) -> Dict[str, Any]:
    """Return an inventory that states one value, at a path of the request, and nothing else."""
    inventory: Dict[str, Any] = {}
    *parents, last = path.split(".")[1:]
    place = inventory
    for key in parents:
        place = place.setdefault(key, {})
    place[last] = value
    return inventory


def plan(*measure_ids: str) -> List[Dict[str, Any]]:
    """Return a package of measures without options."""
    return [{"id": measure_id, "options": {}} for measure_id in measure_ids]


def whole(inventory: Dict[str, Any], *measure_ids: str) -> Dict[str, Any]:
    """Return the two parts of a request the rule reads: an inventory and a package."""
    return {"home_inventory": inventory, "package": {"measures": plan(*measure_ids)}}


def request_document(facts: Dict[str, Any], *measure_ids: str) -> Dict[str, Any]:
    """Return the probes' request with facts of the building, by request path, and a plan of insulation measures."""
    document = copy.deepcopy(ProbeSet.anchor())
    for path, value in facts.items():
        *parents, last = path.split(".")
        place = document
        for key in parents:
            place = place.setdefault(key, {})
        place[last] = value
    document["package"] = {"measures": [ProbeSet.package(measure_id) for measure_id in measure_ids]}
    return document


@pytest.mark.base
class TestTheHouseAMeasureNeeds:
    """What a plan needs of the house, by itself."""

    @pytest.mark.parametrize("measure_id", HouseNeeds.BY_MEASURE)
    def test_a_stated_house_that_does_not_fit_is_refused(self, measure_id: str) -> None:
        """Every value the contract allows, except null, is refused unless the measure fits it."""
        need = HouseNeeds.BY_MEASURE[measure_id]
        values = {InventoryPaths.ROOF_SHAPE: ("pitched", "flat"), HouseNeeds.SUSPENDED_FLOOR: (True, False)}.get(need.path, ("none", "unconditioned", "conditioned"))
        assert set(need.fitting) < set(values)
        for value in values:
            refused = HouseNeeds.refusals(inventory_with(need.path, value), plan("air_sealing", measure_id))
            assert [path for path, _ in refused] == ([] if value in need.fitting else ["package.measures[1].id"])

    def test_the_reason_names_both_statements(self) -> None:
        """The sentence names the measure's need and the house's value with its path."""
        assert HouseNeeds.contradiction(inventory_with(HouseNeeds.BASEMENT, "none"), "basement_ceiling_insulation") == (
            "basement_ceiling_insulation needs a basement that is unconditioned (beside home_inventory.building_config.general.basement = 'none')"
        )

    def test_two_planned_measures_for_different_houses_are_both_refused(self) -> None:
        """A basement ceiling and a foundation without a basement cannot be meant for one house."""
        refused = HouseNeeds.refusals({}, plan("basement_ceiling_insulation", "external_foundation_insulation"))
        assert [path for path, _ in refused] == ["package.measures[0].id", "package.measures[1].id"]
        assert "external_foundation_insulation needs no basement" in refused[0][1]

    def test_a_planned_measure_is_compared_with_what_the_house_already_has(self) -> None:
        """An insulated basement ceiling shows that the house has a basement; one stated as not performed shows nothing."""
        measures = plan("external_foundation_insulation")
        assert len(HouseNeeds.refusals({"already_performed_measures": {"basement_ceiling_insulation": {"thickness_in_mm": 80}}}, measures)) == 1
        assert not HouseNeeds.refusals({"already_performed_measures": {"basement_ceiling_insulation": "none"}}, measures)

    def test_an_unstated_house_is_assumed_to_fit(self) -> None:
        """The assumption fits every measure of the plan, whichever is named first."""
        assert HouseNeeds.assumptions(whole({}, "top_floor_ceiling_insulation", "rolled_out_attic_insulation")) == [(
            "home_inventory.building_config.general.attic",
            "unconditioned",
            "not stated; assumed because the planned measure 'top_floor_ceiling_insulation' needs an attic that is not conditioned; "
            "HiSim does not change the simulated building for it",
        )]

    def test_a_house_with_a_flat_roof_has_no_attic(self) -> None:
        """Insulation rolled out in an attic is refused beside a flat roof; that of the top ceiling fits and assumes nothing."""
        inventory = inventory_with(InventoryPaths.ROOF_SHAPE, "flat")
        assert HouseNeeds.refusals(inventory, plan("rolled_out_attic_insulation")) == [(
            "package.measures[0].id",
            "rolled_out_attic_insulation needs an attic that is unconditioned (beside home_inventory.building_config.envelope_details.roof.shape = 'flat')",
        )]
        assert not HouseNeeds.refusals(inventory, plan("top_floor_ceiling_insulation"))
        assert not HouseNeeds.assumptions(whole(inventory, "top_floor_ceiling_insulation"))

    def test_a_stated_house_and_a_plan_without_such_a_measure_assume_nothing(self) -> None:
        """What is stated is not assumed, and a heating system needs no basement."""
        assert not HouseNeeds.assumptions(whole(inventory_with(HouseNeeds.BASEMENT, "unconditioned"), "basement_ceiling_insulation"))
        assert not HouseNeeds.assumptions(whole({}, "heating_system"))

    @pytest.mark.parametrize(("facade", "contradicting"), [
        ({"cavity_wall_exists": False}, "cavity_wall_exists = False"),
        ({"wall_type": "timber_frame"}, "wall_type = 'timber_frame'"),
        ({"wall_type": "cavity_wall", "cavity_width_in_mm": 0}, "cavity_width_in_mm = 0"),
        ({"wall_type": "solid_concrete", "cavity_wall_exists": True}, None),
        ({"wall_type": "cavity_wall", "cavity_wall_exists": None}, None),
    ])
    def test_a_cavity_fill_needs_a_cavity_the_house_does_not_deny(self, facade: Dict[str, Any], contradicting: Optional[str]) -> None:
        """A facade without a cavity is refused with the statement that says so; a stated cavity wall is accepted and not assumed again."""
        inventory = {"building_config": {"envelope_details": {"facade": facade}}}
        refused = HouseNeeds.refusals(inventory, plan("cavity_wall_insulation"))
        if contradicting is None:
            assert not refused and not HouseNeeds.assumptions(whole(inventory, "cavity_wall_insulation"))
        else:
            assert [path for path, _ in refused] == ["package.measures[0].id"]
            assert contradicting in refused[0][1]

    def test_the_measures_are_the_catalogues(self) -> None:
        """Every measure of the table exists in the catalogue."""
        assert {*HouseNeeds.BY_MEASURE, HouseNeeds.CAVITY_FILL} <= set(CatalogueTable.ids())


@pytest.mark.base
class TestARequest:
    """The same rule in a whole request."""

    def test_a_plan_the_stated_house_contradicts_is_refused(self) -> None:
        """The house is stated to have no basement, and its ceiling is to be insulated: a contradiction at the measure."""
        with pytest.raises(RequestError) as error:
            Request.parse(request_document({HouseNeeds.BASEMENT: "none"}, "basement_ceiling_insulation"))
        assert [(problem.path, problem.code) for problem in error.value.problems] == [("package.measures[0].id", ProblemCode.INVENTORY_CONTRADICTION)]

    def test_a_plan_for_two_different_houses_is_refused_at_both_measures(self) -> None:
        """The request does not mention a basement; one measure needs one and the other a house without."""
        with pytest.raises(RequestError) as error:
            Request.parse(request_document({}, "basement_ceiling_insulation", "external_foundation_insulation"))
        assert [problem.path for problem in error.value.problems] == ["package.measures[0].id", "package.measures[1].id"]

    def test_measures_on_different_parts_of_the_house_are_accepted(self) -> None:
        """What one measure needs of the attic says nothing about the basement another one needs to be missing."""
        document = request_document({}, "rolled_out_attic_insulation", "external_foundation_insulation")
        assert len(Request.parse(document).measures) == 2
        assert [value for _, value, _ in HouseNeeds.assumptions(document)] == ["unconditioned", "none"]

    @pytest.mark.parametrize(("facts", "measure_id", "path", "assumed"), [
        ({}, "basement_ceiling_insulation", HouseNeeds.BASEMENT, "unconditioned"),
        ({HouseNeeds.BASEMENT: None}, "basement_ceiling_insulation", HouseNeeds.BASEMENT, "unconditioned"),
        ({HouseNeeds.ATTIC: None}, "rolled_out_attic_insulation", HouseNeeds.ATTIC, "unconditioned"),
        ({InventoryPaths.ROOF_SHAPE: None}, "rafter_insulation", InventoryPaths.ROOF_SHAPE, "pitched"),
        ({HouseNeeds.SUSPENDED_FLOOR: None}, "solid_ground_floor_insulation", HouseNeeds.SUSPENDED_FLOOR, False),
        ({HouseNeeds.CAVITY_WALL.path: None}, "cavity_wall_insulation", HouseNeeds.CAVITY_WALL.path, True),
    ])
    def test_what_nobody_stated_is_in_the_mapping_report(self, facts: Dict[str, Any], measure_id: str, path: str, assumed: Any) -> None:
        """Absent or null, the request is calculated, and the report names the assumed value and the measure instead of an unread leaf."""
        request = Request.parse(request_document(facts, measure_id))
        report = Translator().translate(request, apply(request, request.measures, Whitelist.load())).report.to_json()
        [line] = [line for line in report["fields"] if line["path"] == path]
        assert (line["status"], line["value"]) == ("defaulted", assumed)
        assert f"'{measure_id}'" in line["note"]

    def test_the_report_names_every_assumption_of_a_plan(self) -> None:
        """A plan for the attic and the basement assumes two values, and each has its line."""
        request = Request.parse(request_document({}, "rolled_out_attic_insulation", "basement_ceiling_insulation"))
        report = Translator().translate(request, apply(request, request.measures, Whitelist.load())).report.to_json()
        lines = {line["path"]: (line["status"], line["value"]) for line in report["fields"]}
        assert lines[HouseNeeds.ATTIC] == lines[HouseNeeds.BASEMENT] == ("defaulted", "unconditioned")
