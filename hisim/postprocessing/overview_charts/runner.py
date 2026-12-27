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
from typing import Any, Callable, Dict, Final, Sequence, Tuple

import pandas as pd

from hisim import log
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
    load_lifecycle_jsons,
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
    ChartSpec(en16798_comfort.CHART_ID, en16798_comfort.CHART_STEM, en16798_comfort.render_en16798_comfort),
    ChartSpec(state_timeline.CHART_ID, state_timeline.CHART_STEM, state_timeline.render_state_timeline),
    ChartSpec(ecdf_heat_balance.CHART_ID, ecdf_heat_balance.CHART_STEM, ecdf_heat_balance.render_ecdf_heat_balance),
)


#: The chart of the lifecycle costs. It is drawn on its own, because its data exist only after the post-processing.
ECONOMICS_CHART: Final[ChartSpec] = ChartSpec(econ_waterfall.CHART_ID, econ_waterfall.CHART_STEM, econ_waterfall.render_econ_waterfall)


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


def generate_overview_charts_from_ppdt(ppdt: PostProcessingDataTransfer) -> OverviewPackResult:
    """Draw the overview charts of a finished run into its result directory, in the figure format of the run.

    The chart of the costs is not among them: the cost engine runs after the post-processing, and
    :func:`generate_economics_overview_from_directory` draws it then.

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


def generate_economics_overview_from_directory(results_dir: Path, *, formats: Sequence[str]) -> OverviewChartResult:
    """Draw the chart of the lifecycle costs once the cost engine has written its files into a result directory.

    Args:
        results_dir: The run's result directory, with ``lifecycle_costs.json`` and ``component_costs.json``.
        formats: The file formats without a dot, for example ``("png",)``.

    Returns:
        The written files, or the reason why there are none.
    """
    lifecycle_costs, component_costs = load_lifecycle_jsons(results_dir)
    context = OverviewChartContext(
        results=pd.DataFrame(),
        output_dir=results_dir / OVERVIEW_SUBDIR,
        formats=tuple(formats),
        dpi=DEFAULT_DPI,
        lifecycle_costs=lifecycle_costs,
        component_costs=component_costs,
    )
    return draw_chart(ECONOMICS_CHART, context)
