"""Tests of the sums the cost engine hands to the overview chart of the costs."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.economics.cost_overview import cost_overview_of, device_costs
from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.perspectives import headline_perspective_id, load_default_bundle, select_applicable
from hisim.economics.presentation_style import PresentationStyle, group_name
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.subsidies import SubsidyCatalog
from hisim.economics.timeline import CostCategory, SubjectKind
from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES, make_inputs

pytestmark = pytest.mark.base


@pytest.fixture(name="matrix", scope="module")
def fixture_matrix() -> EvaluationMatrix:
    """Return a renovated house in several perspectives, with uncertain prices, a subsidy, replaced devices and feed-in."""
    return EconomicEvaluator(CostDatabase(), PARAMETERS, SubsidyCatalog.load("DE")).evaluate_matrix(make_inputs(), PERSPECTIVES)


def result_with(matrix: EvaluationMatrix, **changes: object) -> LifecycleCostResult:
    """Return the costs with subsidies, with some fields changed."""
    return replace(matrix.results["brownfield_net"], **changes)  # type: ignore[arg-type]


def test_the_parts_are_the_groups_of_the_reports_and_sum_to_the_total(matrix: EvaluationMatrix) -> None:
    """Catches a category without a bar, another order or colour than in the reports, and a turned sign."""
    overview = cost_overview_of(matrix)
    assert overview is not None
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
    assert overview is not None
    result = matrix.results["brownfield_net"]
    assert overview.investment_name == "Investment & financing"
    assert {device.name for device in overview.devices} == {"HeatPump", "Envelope.Windows"}
    energy = sum(cost.total_npv_in_euro.best_estimate for cost in result.component_breakdowns.values() if cost.subject_kind is SubjectKind.CARRIER)
    assert sum(device.npv_in_euro for device in overview.devices) + energy == pytest.approx(result.total_npv_in_euro.best_estimate, abs=0.005)
    heat_pump = next(device for device in overview.devices if device.name == "HeatPump")
    assert heat_pump.investment_npv_in_euro == pytest.approx(16000.0)


def test_a_device_is_called_by_its_tag_if_no_other_has_it(matrix: EvaluationMatrix) -> None:
    """Catches two devices under one name, and a device without costs."""
    breakdowns = matrix.results["brownfield_net"].component_breakdowns
    heat_pump = replace(breakdowns["HeatPump"], kpi_tag=KpiTagEnumClass.ROOFTOP_PV)
    windows = breakdowns["Envelope.Windows"]
    free = replace(windows, subject="Free", npv_by_category={})
    assert [device.name for device in device_costs(result_with(matrix, component_breakdowns={"a": heat_pump, "b": windows, "c": free}))] == [
        KpiTagEnumClass.ROOFTOP_PV.value, "Envelope.Windows",
    ]
    second = replace(heat_pump, subject="Second")
    assert [device.name for device in device_costs(result_with(matrix, component_breakdowns={"a": heat_pump, "b": second}))] == ["HeatPump", "Second"]


def test_without_costs_there_is_no_overview(matrix: EvaluationMatrix) -> None:
    """No calculation and no evaluated perspective give None; costs whose price year is unknown are refused."""
    assert cost_overview_of(None) is None
    assert cost_overview_of(EvaluationMatrix()) is None
    undated = result_with(matrix, parameters=replace(PARAMETERS, price_basis_year=None))
    with pytest.raises(CostDataError, match="year of their prices"):
        cost_overview_of(EvaluationMatrix(results={"brownfield_net": undated}))


def test_the_headline_is_the_perspective_with_subsidies() -> None:
    """Every house of the shipped bundle has exactly one of the two; a bundle of its own falls back to its first."""
    bundle = load_default_bundle()
    evaluated = {has_register: [item.id for item in select_applicable(bundle, has_register)] for has_register in (True, False)}
    assert {has_register: headline_perspective_id(ids) for has_register, ids in evaluated.items()} == {True: "brownfield_net", False: "greenfield_net"}
    assert headline_perspective_id(["mine", "yours"]) == "mine"
