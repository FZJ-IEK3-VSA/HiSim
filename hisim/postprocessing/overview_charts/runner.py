"""Dispatcher for the publication-quality Matplotlib system overview chart pack.

Each registered chart generator is invoked independently against an
:class:`OverviewChartContext`. Missing sensors or components cause a chart to skip
gracefully with an explanatory reason rather than raising, so partial systems and
short simulation windows never fail post-processing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Final, List, Mapping, Optional, Sequence, Tuple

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
    DEFAULT_FORMATS,
    OVERVIEW_SUBDIR,
    OverviewChartContext,
    OverviewChartResult,
    OverviewPackResult,
    ensure_datetime_index,
    load_lifecycle_jsons,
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
    ChartSpec(econ_waterfall.CHART_ID, econ_waterfall.CHART_STEM, econ_waterfall.render_econ_waterfall),
    ChartSpec(en16798_comfort.CHART_ID, en16798_comfort.CHART_STEM, en16798_comfort.render_en16798_comfort),
    ChartSpec(state_timeline.CHART_ID, state_timeline.CHART_STEM, state_timeline.render_state_timeline),
    ChartSpec(ecdf_heat_balance.CHART_ID, ecdf_heat_balance.CHART_STEM, ecdf_heat_balance.render_ecdf_heat_balance),
)


def generate_overview_charts(context: OverviewChartContext) -> OverviewPackResult:
    """Run all registered overview chart generators and return their outcomes."""
    normalized_context = OverviewChartContext(
        results=ensure_datetime_index(context.results),
        output_dir=context.output_dir,
        formats=context.formats,
        dpi=context.dpi,
        lifecycle_costs=context.lifecycle_costs,
        component_costs=context.component_costs,
        metadata=context.metadata,
    )
    outcomes: List[OverviewChartResult] = []
    for spec in CHART_REGISTRY:
        try:
            outcome = spec.generator(normalized_context)
        except Exception as err:  # pylint: disable=broad-except
            log.warning(f"Overview chart '{spec.chart_id}' failed and was skipped: {err}")
            outcome = OverviewChartResult(chart_id=spec.chart_id, stem=spec.stem, skipped_reason=str(err))
        if outcome.rendered:
            log.information(f"Generated overview chart '{spec.chart_id}' ({len(outcome.paths)} file(s)).")
        else:
            log.debug(f"Skipped overview chart '{spec.chart_id}': {outcome.skipped_reason}")
        outcomes.append(outcome)
    return OverviewPackResult(output_dir=normalized_context.output_dir, results=tuple(outcomes))


def generate_overview_charts_from_ppdt(
    ppdt: PostProcessingDataTransfer,
    *,
    formats: Sequence[str] = DEFAULT_FORMATS,
    dpi: int = DEFAULT_DPI,
) -> OverviewPackResult:
    """Generate the overview chart pack from a finished run's ``PostProcessingDataTransfer``."""
    result_dir = Path(ppdt.simulation_parameters.result_directory)
    lifecycle_costs, component_costs = load_lifecycle_jsons(result_dir)
    metadata: Mapping[str, object] = {
        "seconds_per_timestep": ppdt.simulation_parameters.seconds_per_timestep,
        "year": ppdt.simulation_parameters.year,
        "country": getattr(ppdt.simulation_parameters, "country", "DE"),
    }
    context = OverviewChartContext(
        results=ppdt.results,
        output_dir=result_dir / OVERVIEW_SUBDIR,
        formats=tuple(formats),
        dpi=dpi,
        lifecycle_costs=lifecycle_costs,
        component_costs=component_costs,
        metadata=metadata,
    )
    return generate_overview_charts(context)


def generate_overview_charts_from_directory(
    results_dir: Path,
    *,
    output_dir: Optional[Path] = None,
    csv_path: Optional[Path] = None,
    formats: Sequence[str] = DEFAULT_FORMATS,
    dpi: int = DEFAULT_DPI,
) -> OverviewPackResult:
    """Generate the overview chart pack directly from a completed simulation results directory."""
    resolved_csv = csv_path if csv_path is not None else results_dir / "all_results.csv"
    df = pd.read_csv(resolved_csv, index_col=0) if resolved_csv.is_file() else pd.DataFrame()
    lifecycle_costs, component_costs = load_lifecycle_jsons(results_dir)
    target_dir = output_dir if output_dir is not None else results_dir / OVERVIEW_SUBDIR
    context = OverviewChartContext(
        results=ensure_datetime_index(df),
        output_dir=target_dir,
        formats=tuple(formats),
        dpi=dpi,
        lifecycle_costs=lifecycle_costs,
        component_costs=component_costs,
    )
    return generate_overview_charts(context)


def generate_economics_overview_from_directory(
    results_dir: Path | str,
    *,
    formats: Sequence[str] = DEFAULT_FORMATS,
    dpi: int = DEFAULT_DPI,
) -> OverviewChartResult:
    """Render Chart 09 once ``lifecycle_costs.json`` has been written into *results_dir*."""
    resolved_dir = Path(results_dir)
    lifecycle_costs, component_costs = load_lifecycle_jsons(resolved_dir)
    context = OverviewChartContext(
        results=pd.DataFrame(),
        output_dir=resolved_dir / OVERVIEW_SUBDIR,
        formats=tuple(formats),
        dpi=dpi,
        lifecycle_costs=lifecycle_costs,
        component_costs=component_costs,
    )
    return econ_waterfall.render_econ_waterfall(context)
