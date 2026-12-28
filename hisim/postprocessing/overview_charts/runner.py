"""Dispatcher for the publication-quality Matplotlib system overview chart pack.

Each registered chart generator is invoked independently against an
:class:`OverviewChartContext`. A chart whose components are absent or whose window is too
short is left out, and the log says why. A chart that fails is logged as an error with its
traceback; it does not take the other charts or the rest of the run with it.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, Final, Optional, Sequence, Tuple

from hisim import log
from hisim.contracts.cost_overview import CostOverview
from hisim.postprocessing.energy_balance.check import ComponentBalance
from hisim.postprocessing.overview_charts import (
    butterfly_spf,
    calendar_heatmap,
    cycling_hydronics,
    duration_duck,
    ecdf_heat_balance,
    econ_waterfall,
    en16798_comfort,
    hp_operating_map,
    monthly_ridgeline,
    state_timeline,
    sync_carpets,
    worst_case_zooms,
)
from hisim.postprocessing.overview_charts.common import (
    DEFAULT_DPI,
    OVERVIEW_SUBDIR,
    OverviewChartContext,
    OverviewChartResult,
    OverviewPackResult,
    design_supply_temp_in_celsius,
    rated_heat_pump_power_in_kw,
)
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.postprocessingoptions import PostProcessingOptions

ChartGenerator = Callable[[OverviewChartContext], OverviewChartResult]


@dataclass(frozen=True)
class ChartSpec:
    """Registration entry for one overview chart module."""

    chart_id: str
    stem: str
    generator: ChartGenerator


CHART_REGISTRY: Final[Tuple[ChartSpec, ...]] = (
    ChartSpec(sync_carpets.CHART_ID, sync_carpets.CHART_STEM, sync_carpets.render_sync_carpets),
    ChartSpec(hp_operating_map.CHART_ID, hp_operating_map.CHART_STEM, hp_operating_map.render_hp_operating_map),
    ChartSpec(duration_duck.CHART_ID, duration_duck.CHART_STEM, duration_duck.render_duration_duck),
    ChartSpec(monthly_ridgeline.CHART_ID, monthly_ridgeline.CHART_STEM, monthly_ridgeline.render_monthly_ridgeline),
    ChartSpec(calendar_heatmap.CHART_ID, calendar_heatmap.CHART_STEM, calendar_heatmap.render_calendar_heatmap),
    ChartSpec(butterfly_spf.CHART_ID, butterfly_spf.CHART_STEM, butterfly_spf.render_butterfly_spf),
    ChartSpec(worst_case_zooms.CHART_ID, worst_case_zooms.CHART_STEM, worst_case_zooms.render_worst_case_zooms),
    ChartSpec(cycling_hydronics.CHART_ID, cycling_hydronics.CHART_STEM, cycling_hydronics.render_cycling_hydronics),
    ChartSpec(en16798_comfort.CHART_ID, en16798_comfort.CHART_STEM, en16798_comfort.render_en16798_comfort),
    ChartSpec(state_timeline.CHART_ID, state_timeline.CHART_STEM, state_timeline.render_state_timeline),
    ChartSpec(ecdf_heat_balance.CHART_ID, ecdf_heat_balance.CHART_STEM, ecdf_heat_balance.render_ecdf_heat_balance),
)


#: The chart of the lifecycle costs. It is not in the registry, because the costs are calculated after the post-processing.
COST_CHART: Final[ChartSpec] = ChartSpec(econ_waterfall.CHART_ID, econ_waterfall.CHART_STEM, econ_waterfall.render_econ_waterfall)


def draw_chart(spec: ChartSpec, context: OverviewChartContext) -> OverviewChartResult:
    """Draw one chart and log what became of it; a chart that fails is an error in the log and does not stop the run."""
    try:
        outcome = spec.generator(context)
    except Exception as err:  # pylint: disable=broad-except
        reason = f"it failed with {type(err).__name__}: {err}"
        log.error(f"The overview chart '{spec.chart_id}' failed.\n{traceback.format_exc()}")
        outcome = OverviewChartResult(chart_id=spec.chart_id, stem=spec.stem, skipped_reason=reason)
    if outcome.rendered:
        log.information(f"Generated overview chart '{spec.chart_id}' ({len(outcome.paths)} file(s)).")
    else:
        log.information(f"Left out overview chart '{spec.chart_id}': {outcome.skipped_reason}")
    return outcome


def generate_overview_charts(context: OverviewChartContext) -> OverviewPackResult:
    """Run all registered overview chart generators and return their outcomes."""
    return OverviewPackResult(output_dir=context.output_dir, results=tuple(draw_chart(spec, context) for spec in CHART_REGISTRY))


def generate_overview_charts_from_ppdt(ppdt: PostProcessingDataTransfer, balances: Sequence[ComponentBalance]) -> OverviewPackResult:
    """Draw the overview charts of a finished run into its result directory, in the figure format of the run.

    The chart of the costs is not among them: the cost engine runs after the post-processing, and
    :func:`generate_cost_chart_from_ppdt` draws it then.

    Args:
        ppdt: The results, parameters and components of the run.
        balances: The energy balances of its components.

    Returns:
        What became of each chart.

    Raises:
        ValueError: If the results have no regular times. That is a fault of the run and not of a chart, so it is not
            only logged.
    """
    return generate_overview_charts(context_of(ppdt, balances=balances))


def generate_cost_chart_from_ppdt(ppdt: PostProcessingDataTransfer, costs: Optional[Callable[[], CostOverview]]) -> OverviewChartResult:
    """Draw the chart of the lifecycle costs beside the other overview charts of a run.

    Args:
        ppdt: The results, parameters and components of the run.
        costs: Sums the lifecycle costs, or None if the run has none. It is called here, so that costs which cannot be summed
            are an error in the log like any other fault of a chart and do not end the run.

    Returns:
        The chart with its files, or with the reason why it was left out, which is also in the log.

    Raises:
        ValueError: If the results have no regular times, as for the other charts.
    """

    def render(context: OverviewChartContext) -> OverviewChartResult:
        if costs is None and PostProcessingOptions.requests_lifecycle_costs(ppdt.post_processing_options):
            return OverviewChartResult(chart_id=COST_CHART.chart_id, stem=COST_CHART.stem, skipped_reason="The calculation of the lifecycle costs failed.")
        return COST_CHART.generator(replace(context, costs=None if costs is None else costs()))

    return draw_chart(replace(COST_CHART, generator=render), context_of(ppdt))


def context_of(ppdt: PostProcessingDataTransfer, balances: Sequence[ComponentBalance] = ()) -> OverviewChartContext:
    """Return what the charts of a run are drawn from.

    Args:
        ppdt: The results, parameters and components of the run.
        balances: The energy balances of the components, for the charts that show them.

    Returns:
        The context, with the result directory and the figure format of the run.

    Raises:
        ValueError: If the results have no regular times.
    """
    run_values = {
        "design_supply_temp_in_celsius": design_supply_temp_in_celsius(ppdt.run_record.components),
        "rated_heating_power_in_kw": rated_heat_pump_power_in_kw(ppdt.run_record.components),
    }
    metadata: Dict[str, Any] = {name: value for name, value in run_values.items() if value is not None}
    return OverviewChartContext(
        results=ppdt.results,
        output_dir=Path(ppdt.simulation_parameters.result_directory) / OVERVIEW_SUBDIR,
        formats=(ppdt.simulation_parameters.figure_format.value.lstrip("."),),
        dpi=DEFAULT_DPI,
        metadata=metadata,
        balances=tuple(balances),
    )
