"""Dispatcher for the publication-quality Matplotlib system overview chart pack.

Each registered chart generator is invoked independently against an
:class:`OverviewChartContext`. A chart whose components are absent or whose window is too
short is left out, and the log says why. A chart that fails is logged as an error with its
traceback; it does not take the other charts or the rest of the run with it.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Final, List, Tuple

from hisim import log
from hisim.postprocessing.overview_charts import (
    butterfly_spf,
    calendar_heatmap,
    cycling_hydronics,
    duration_duck,
    hp_operating_map,
    monthly_ridgeline,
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
)


def generate_overview_charts(context: OverviewChartContext) -> OverviewPackResult:
    """Run all registered overview chart generators and return their outcomes."""
    outcomes: List[OverviewChartResult] = []
    for spec in CHART_REGISTRY:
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
        outcomes.append(outcome)
    return OverviewPackResult(output_dir=context.output_dir, results=tuple(outcomes))


def generate_overview_charts_from_ppdt(ppdt: PostProcessingDataTransfer) -> OverviewPackResult:
    """Draw the overview charts of a finished run into its result directory, in the figure format of the run.

    The lifecycle costs are not among the inputs: the cost engine runs after the post-processing.

    Args:
        ppdt: The results, parameters and components of the run.

    Returns:
        What became of each chart.

    Raises:
        ValueError: If the results have no regular times. That is a fault of the run and not of a chart, so it is not
            only logged.
    """
    run_values = {
        "design_supply_temp_in_celsius": design_supply_temp_in_celsius(ppdt.run_record.components),
        "rated_heating_power_in_kw": rated_heat_pump_power_in_kw(ppdt.run_record.components),
    }
    metadata: Dict[str, Any] = {name: value for name, value in run_values.items() if value is not None}
    context = OverviewChartContext(
        results=ppdt.results,
        output_dir=Path(ppdt.simulation_parameters.result_directory) / OVERVIEW_SUBDIR,
        formats=(ppdt.simulation_parameters.figure_format.value.lstrip("."),),
        dpi=DEFAULT_DPI,
        metadata=metadata,
    )
    return generate_overview_charts(context)
