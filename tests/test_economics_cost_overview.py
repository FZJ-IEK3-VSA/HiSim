"""Tests of the sums the cost engine hands to the overview chart of the costs."""

from __future__ import annotations

from dataclasses import replace
from typing import List

import pytest

from hisim.contracts.cost_overview import CostOverview
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.cost_overview import cost_overview_of
from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.perspectives import headline_perspective_id, load_default_bundle, select_applicable
from hisim.economics.presentation_style import PresentationStyle, group_name
from hisim.economics.result_records import ComponentCostBreakdown
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.subsidies import SubsidyCatalog
from hisim.economics.timeline import CostCategory, SubjectKind
from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES, make_inputs

pytestmark = pytest.mark.base


@pytest.fixture(name="matrix", scope="module")
def fixture_matrix() -> EvaluationMatrix:
    """Return a renovated house in several perspectives, with uncertain prices, a subsidy, replaced devices and feed-in."""
    return EconomicEvaluator(CostDatabase(), PARAMETERS, SubsidyCatalog.load("DE")).evaluate_matrix(make_inputs(), PERSPECTIVES)


def overview_with(matrix: EvaluationMatrix, **changes: object) -> CostOverview:
    """Return the overview of the costs with subsidies, with some fields or some calculated figures of their result changed."""
    figures = {name: value for name, value in changes.items() if name in LifecycleCostResult.DERIVED_AGGREGATE_KEYS}
    result = replace(matrix.results["brownfield_net"], **{name: value for name, value in changes.items() if name not in figures})  # type: ignore[arg-type]
    vars(result).update(figures)  # where a cached property keeps its value
    return cost_overview_of(EvaluationMatrix(results={"brownfield_net": result}))


def names_with(matrix: EvaluationMatrix, *breakdowns: ComponentCostBreakdown) -> List[str]:
    """Return how the devices are called if the house has these."""
    return [device.name for device in overview_with(matrix, component_breakdowns={item.subject: item for item in breakdowns}).devices]


@pytest.mark.parametrize("perspective", ["financed_net", "landlord"])
def test_a_loan_and_a_levy_are_no_devices(matrix: EvaluationMatrix, perspective: str) -> None:
    """Catches a bubble for a loan or a modernization levy, which the engine books like a component."""
    overview = cost_overview_of(EvaluationMatrix(results={perspective: matrix.results[perspective]}))
    assert overview.perspective == perspective and len(matrix.results[perspective].component_breakdowns) > 3
    assert {device.name for device in overview.devices} == {"HeatPump", "Envelope.Windows"}


def test_a_kind_of_cost_is_left_out_only_without_a_range(matrix: EvaluationMatrix) -> None:
    """Catches a missing bar for costs that are 0 at best but not for certain, which the cost reports list too."""
    amounts = {CostCategory.ENERGY_WORKING: UncertainValue(0.0, 0.0, 50.0), CostCategory.INVESTMENT: UncertainValue.exact(0.0)}
    overview = overview_with(matrix, npv_by_category=amounts, total_npv_in_euro=UncertainValue(0.0, 0.0, 50.0))
    assert [(part.name, part.npv_in_euro) for part in overview.parts] == [("Energy", 0.0)]


def test_the_parts_are_the_groups_of_the_reports_and_sum_to_the_total(matrix: EvaluationMatrix) -> None:
    """Catches a category without a bar, another order or colour than in the reports, and a turned sign."""
    overview = cost_overview_of(matrix)
    result = matrix.results["brownfield_net"]
    assert (overview.perspective, overview.price_basis_year, overview.observation_period_in_years) == ("brownfield_net", 2026, 20)
    assert overview.npv_in_euro == result.total_npv_in_euro and not overview.npv_in_euro.is_exact()
    assert sum(part.npv_in_euro for part in overview.parts) == pytest.approx(result.total_npv_in_euro.best_estimate, abs=0.005)
    colors = {group_name(group): color for group, color in enumerate(PresentationStyle.GROUP_COLORS_LIGHT)}
    names = [part.name for part in overview.parts]
    assert names == [name for name in colors if name in names] and {"Subsidies", "Energy", "Feed-in revenue", "Residual value & anyway credit"} <= set(names)
    assert all(part.color == colors[part.name] and part.npv_in_euro != 0.0 for part in overview.parts)
    by_name = {part.name: part.npv_in_euro for part in overview.parts}
    assert by_name["Subsidies"] == result.npv_by_category[CostCategory.SUBSIDY].best_estimate < 0.0
    assert by_name["Feed-in revenue"] < 0.0 < by_name["Energy"]


def test_the_devices_and_the_energy_make_up_the_total(matrix: EvaluationMatrix) -> None:
    """Catches a cost that is in neither part of a device, and energy among the devices."""
    overview = cost_overview_of(matrix)
    result = matrix.results["brownfield_net"]
    assert overview.investment_name == "Investment & financing"
    assert {device.name for device in overview.devices} == {"HeatPump", "Envelope.Windows"}
    energy = sum(cost.total_npv_in_euro.best_estimate for cost in result.component_breakdowns.values() if cost.subject_kind is SubjectKind.CARRIER)
    assert sum(device.npv_in_euro for device in overview.devices) + energy == pytest.approx(result.total_npv_in_euro.best_estimate, abs=0.005)
    heat_pump = next(device for device in overview.devices if device.name == "HeatPump")
    assert heat_pump.investment_npv_in_euro == pytest.approx(16000.0)


def test_a_device_is_called_by_its_tag_if_no_other_has_it(matrix: EvaluationMatrix) -> None:
    """Catches two devices under one name, a device without costs, and one without costs that takes another's name."""
    breakdowns = matrix.results["brownfield_net"].component_breakdowns
    heat_pump = replace(breakdowns["HeatPump"], kpi_tag=KpiTagEnumClass.ROOFTOP_PV)
    windows = breakdowns["Envelope.Windows"]
    free = replace(windows, subject="Free", npv_by_category={})
    assert names_with(matrix, heat_pump, windows, free) == [KpiTagEnumClass.ROOFTOP_PV.value, "Envelope.Windows"]
    assert names_with(matrix, heat_pump, replace(heat_pump, subject="Second")) == ["HeatPump", "Second"]
    assert names_with(matrix, heat_pump, replace(free, kpi_tag=heat_pump.kpi_tag)) == [KpiTagEnumClass.ROOFTOP_PV.value]
    assert names_with(matrix, windows) == ["Envelope.Windows"], "a lone device without a tag"


def test_costs_that_cannot_be_shown_are_refused(matrix: EvaluationMatrix) -> None:
    """Catches bars that end beside the total, prices of an unknown year, and a matrix without a perspective."""
    with pytest.raises(CostDataError, match="year of their prices"):
        overview_with(matrix, parameters=replace(PARAMETERS, price_basis_year=None))
    with pytest.raises(CostDataError, match="brownfield_net"):
        overview_with(matrix, total_npv_in_euro=UncertainValue.exact(matrix.results["brownfield_net"].total_npv_in_euro.best_estimate + 0.01))
    with pytest.raises(ValueError):
        cost_overview_of(EvaluationMatrix())


def test_the_headline_is_the_perspective_with_subsidies() -> None:
    """Every house of the shipped bundle has exactly one of the two; a bundle of its own falls back to its first."""
    bundle = load_default_bundle()
    evaluated = {has_register: [item.id for item in select_applicable(bundle, has_register)] for has_register in (True, False)}
    assert {has_register: headline_perspective_id(ids) for has_register, ids in evaluated.items()} == {True: "brownfield_net", False: "greenfield_net"}
    assert headline_perspective_id(["mine", "yours"]) == "mine"
    assert headline_perspective_id(["greenfield_net", "brownfield_net"]) == "brownfield_net", "the order of the bundle does not matter"
