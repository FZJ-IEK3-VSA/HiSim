"""Sums the results of the cost engine for the overview chart of the costs.

The chart belongs to the post-processing, which does not import this package. It gets a
:class:`hisim.contracts.cost_overview.CostOverview` with the groups, names, colours, order and signs of the cost reports.
"""

from __future__ import annotations

from collections import Counter
from typing import Optional, Tuple

from hisim.contracts.cost_overview import CostOverview, CostPart, DeviceCosts
from hisim.economics.database import CostDataError
from hisim.economics.perspectives import headline_perspective_id
from hisim.economics.presentation_style import PresentationStyle, group_name, group_of
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.timeline import CostCategory, SubjectKind
from hisim.economics.views import fold_categories


def cost_overview_of(matrix: Optional[EvaluationMatrix]) -> Optional[CostOverview]:
    """Return the costs of the house in the headline perspective.

    Args:
        matrix: The evaluated perspectives, or None if the run calculated no costs.

    Returns:
        The costs, or None if there are none.

    Raises:
        CostDataError: If the result does not name the year of its prices.
    """
    if matrix is None or not matrix.results:
        return None
    result = matrix.results[headline_perspective_id(matrix.results)]
    if result.parameters.price_basis_year is None:
        raise CostDataError(f"The costs of the perspective {result.perspective_id!r} do not name the year of their prices.")
    by_group = fold_categories(result.npv_by_category, PresentationStyle.CATEGORY_TO_GROUP)
    return CostOverview(
        perspective=result.perspective_id,
        price_basis_year=result.parameters.price_basis_year,
        observation_period_in_years=result.parameters.observation_period_in_years,
        parts=tuple(
            CostPart(name=group_name(group), color=PresentationStyle.GROUP_COLORS_LIGHT[group], npv_in_euro=by_group[group].best_estimate)
            for group in sorted(by_group)
            if by_group[group].best_estimate != 0.0
        ),
        npv_in_euro=result.total_npv_in_euro,
        investment_name=group_name(group_of(CostCategory.INVESTMENT)),
        devices=device_costs(result),
    )


def device_costs(result: LifecycleCostResult) -> Tuple[DeviceCosts, ...]:
    """Return the costs of every device and building part that costs or brings in something.

    A device is called by its KPI tag, for example "Rooftop PV". Without a tag, or if two devices share one, it is called
    by its name in the cost files.

    Args:
        result: The costs of one perspective.

    Returns:
        The costs, in the order of the result.
    """
    devices = [breakdown for breakdown in result.component_breakdowns.values() if breakdown.subject_kind is SubjectKind.COMPONENT]
    uses_of_tag = Counter(device.kpi_tag for device in devices)
    costs = []
    for device in devices:
        by_group = fold_categories(device.npv_by_category, PresentationStyle.CATEGORY_TO_GROUP)
        investment = by_group.pop(group_of(CostCategory.INVESTMENT), None)
        costs.append(
            DeviceCosts(
                name=device.kpi_tag.value if device.kpi_tag is not None and uses_of_tag[device.kpi_tag] == 1 else device.subject,
                investment_npv_in_euro=0.0 if investment is None else investment.best_estimate,
                further_npv_in_euro=sum(amount.best_estimate for amount in by_group.values()),
            )
        )
    return tuple(cost for cost in costs if cost.investment_npv_in_euro != 0.0 or cost.further_npv_in_euro != 0.0)
