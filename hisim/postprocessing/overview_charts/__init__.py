"""Publication-quality Matplotlib system overview diagnostic chart pack for HiSim.

This package implements the modular figures specified in ``roadmap/plausibility_audit_spec.md``
(Section 2) and wired to :attr:`hisim.postprocessingoptions.PostProcessingOptions.PLOT_SYSTEM_OVERVIEW`.
"""

from hisim.postprocessing.overview_charts.common import (
    DEFAULT_DPI,
    DEFAULT_FORMATS,
    OVERVIEW_SUBDIR,
    OverviewChartContext,
    OverviewChartResult,
    OverviewPackResult,
)
from hisim.postprocessing.overview_charts.runner import (
    generate_overview_charts,
    generate_overview_charts_from_directory,
    generate_overview_charts_from_ppdt,
)

__all__ = [
    "DEFAULT_DPI",
    "DEFAULT_FORMATS",
    "OVERVIEW_SUBDIR",
    "OverviewChartContext",
    "OverviewChartResult",
    "OverviewPackResult",
    "generate_overview_charts",
    "generate_overview_charts_from_directory",
    "generate_overview_charts_from_ppdt",
]
