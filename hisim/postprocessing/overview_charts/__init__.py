"""Publication-quality Matplotlib system overview diagnostic chart pack for HiSim.

:attr:`hisim.postprocessingoptions.PostProcessingOptions.PLOT_SYSTEM_OVERVIEW` draws every chart
that is registered in :data:`hisim.postprocessing.overview_charts.runner.CHART_REGISTRY`, one module
per chart, and once the lifecycle costs are calculated the chart of the costs
(:func:`hisim.postprocessing.overview_charts.runner.generate_cost_chart_from_ppdt`). ``roadmap/plausibility_audit_spec.md`` (Section 2) describes the full pack.
"""

from hisim.postprocessing.overview_charts.common import DEFAULT_DPI, DEFAULT_FORMATS, OVERVIEW_SUBDIR, OverviewChartContext, OverviewChartResult, OverviewPackResult
from hisim.postprocessing.overview_charts.runner import generate_cost_chart_from_ppdt, generate_overview_charts, generate_overview_charts_from_ppdt

__all__ = [
    "DEFAULT_DPI",
    "DEFAULT_FORMATS",
    "OVERVIEW_SUBDIR",
    "OverviewChartContext",
    "OverviewChartResult",
    "OverviewPackResult",
    "generate_cost_chart_from_ppdt",
    "generate_overview_charts",
    "generate_overview_charts_from_ppdt",
]
