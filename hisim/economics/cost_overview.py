"""Sums the results of the cost engine for the overview chart of the costs.

The chart belongs to the post-processing, which does not import this package. It gets a
:class:`hisim.contracts.cost_overview.CostOverview` with the groups, names, colours, order and signs of the cost reports.
"""

from __future__ import annotations

from collections import Counter
from typing import Tuple

from hisim.contracts.cost_overview import CostOverview, CostPart, DeviceCosts
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.database import CostDataError
from hisim.economics.perspectives import headline_perspective_id
from hisim.economics.presentation_style import PresentationStyle, group_name, group_of
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.timeline import CostCategory
from hisim.economics.views import ViewTolerances, fold_categories


def cost_overview_of(matrix: EvaluationMatrix) -> CostOverview:
    """Return the costs of the house in the headline perspective.

    Args:
        matrix: The evaluated perspectives.

    Returns:
        The costs by kind and by device.

    Raises:
        CostDataError: If the result does not name the year of its prices, or if its kinds of costs do not sum to its total.
        ValueError: If no perspective was evaluated.
    """
    result = matrix.results[headline_perspective_id(matrix.results)]
    if result.parameters.price_basis_year is None:
        raise CostDataError(f"The costs of the perspective {result.perspective_id!r} do not name the year of their prices.")
    by_group = fold_categories(result.npv_by_category, PresentationStyle.CATEGORY_TO_GROUP)
    sum_in_euro, total_in_euro = sum(amount.best_estimate for amount in by_group.values()), result.total_npv_in_euro.best_estimate
    if abs(sum_in_euro - total_in_euro) > ViewTolerances.RECONCILIATION_EPSILON:
        raise CostDataError(f"The kinds of costs of {result.perspective_id!r} sum to {sum_in_euro:.2f} €, but its total is {total_in_euro:.2f} €.")
    return CostOverview(
        perspective=result.perspective_id,
        price_basis_year=result.parameters.price_basis_year,
        observation_period_in_years=result.parameters.observation_period_in_years,
        parts=tuple(
            CostPart(name=group_name(group), color=PresentationStyle.GROUP_COLORS_LIGHT[group], npv_in_euro=by_group[group].best_estimate)
            for group in sorted(by_group)
            if by_group[group] != UncertainValue.exact(0.0)
        ),
        npv_in_euro=result.total_npv_in_euro,
        investment_name=group_name(group_of(CostCategory.INVESTMENT)),
        devices=_device_costs(result),
    )


def _device_costs(result: LifecycleCostResult) -> Tuple[DeviceCosts, ...]:
    """Return the costs of every device and building part that costs or brings in something.

    A device or building part is a subject with an asset class. Energy, a loan or a reserve has none: nobody buys it. It is
    called by its KPI tag, for example "Rooftop PV", as in the KPIs. Without a tag, or if two of those that are returned
    share one, it is called by its name in the cost files.

    Args:
        result: The costs of one perspective.

    Returns:
        The costs, in the order of the result.
    """
    investment_group = group_of(CostCategory.INVESTMENT)
    priced = []
    for breakdown in result.component_breakdowns.values():
        by_group = {group: amount.best_estimate for group, amount in fold_categories(breakdown.npv_by_category, PresentationStyle.CATEGORY_TO_GROUP).items()}
        if breakdown.asset_class is not None and any(by_group.values()):
            priced.append((breakdown, by_group.pop(investment_group, 0.0), sum(by_group.values())))
    uses_of_tag = Counter(device.kpi_tag for device, _, _ in priced)
    return tuple(
        DeviceCosts(
            name=device.kpi_tag.value if device.kpi_tag is not None and uses_of_tag[device.kpi_tag] == 1 else device.subject,
            investment_npv_in_euro=investment,
            further_npv_in_euro=further,
        )
        for device, investment, further in priced
    )
