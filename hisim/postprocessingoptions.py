"""Module containing PostProcessingOptions enum for configuring post-processing features in HiSim.

This module provides the PostProcessingOptions IntEnum class which defines various options
for enabling or disabling specific post-processing features such as plotting, exporting,
and KPI calculations.
"""
from enum import IntEnum, unique
from typing import Final, Iterable, Mapping, Optional


#: Option names that were retired and are refused by name when a parameter file still lists them.
#: Their integer wire values are documented on :class:`PostProcessingOptions` and are never reused.
RETIRED_POST_PROCESSING_OPTIONS: Final[Mapping[str, str]] = {
    "GENERATE_PDF_REPORT": "the PDF report was retired (hisim-retire-pdf-report-be23)",
    "WRITE_COMPONENTS_TO_REPORT": "the PDF report was retired (hisim-retire-pdf-report-be23)",
    "WRITE_ALL_OUTPUTS_TO_REPORT": "the PDF report was retired (hisim-retire-pdf-report-be23)",
    "WRITE_NETWORK_CHARTS_TO_REPORT": "the PDF report was retired (hisim-retire-pdf-report-be23)",
    "INCLUDE_CONFIGS_IN_PDF_REPORT": "the PDF report was retired (hisim-retire-pdf-report-be23)",
    "INCLUDE_IMAGES_IN_PDF_REPORT": "the PDF report was retired (hisim-retire-pdf-report-be23)",
    "WRITE_COMPONENT_CONFIGS_TO_JSON": "the v1 scenario.json writer was retired (F-9, #774)",
    "WRITE_CONFIGS_FOR_SCENARIO_EVALUATION_TO_JSON": "the v1 scenario.json writer was retired (F-9, #774)",
}


@unique
class PostProcessingOptions(IntEnum):

    """Enum class for enabling / disabling parts of the post processing.

    The numbers are the wire form: a stored option set names them, so a number is never reused
    for a different option. Several numbers are therefore gaps rather than free numbers:

    - 9, 10, 11, 12, 14 and 15 were ``GENERATE_PDF_REPORT``, ``WRITE_COMPONENTS_TO_REPORT``,
      ``WRITE_ALL_OUTPUTS_TO_REPORT``, ``WRITE_NETWORK_CHARTS_TO_REPORT``,
      ``INCLUDE_CONFIGS_IN_PDF_REPORT`` and ``INCLUDE_IMAGES_IN_PDF_REPORT``, which built the
      retired PDF report (``hisim-retire-pdf-report-be23``).
    - 21 and 25 were ``WRITE_COMPONENT_CONFIGS_TO_JSON`` and
      ``WRITE_CONFIGS_FOR_SCENARIO_EVALUATION_TO_JSON``, which wrote the v1 ``scenario.json``
      and retired with its writer on 2026-09-18 (F-9), the reader of that format having gone
      in #708.

    A new option takes the next number after the highest, so an old option set can never come
    back meaning something else.
    """

    PLOT_LINE = 1
    PLOT_CARPET = 2
    PLOT_SANKEY = 3
    PLOT_SINGLE_DAYS = 4
    PLOT_MONTHLY_BAR_CHARTS = 5
    OPEN_DIRECTORY_IN_EXPLORER = 6
    EXPORT_TO_CSV = 7
    MAKE_NETWORK_CHARTS = 8
    PLOT_SPECIAL_TESTING_SINGLE_DAY = 13
    PROVIDE_DETAILED_ITERATION_LOGGING = 16
    COMPUTE_OPEX = 17
    COMPUTE_CAPEX = 18
    COMPUTE_KPIS = 19
    PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION = 20
    # A run without a Building component writes no sizer JSON at all: its KPIs carry no
    # conditioned floor area, which every per-m2 field of that file is normalized by.
    WRITE_KPIS_TO_JSON_FOR_BUILDING_SIZER = 22
    WRITE_KPIS_TO_JSON = 23
    EXPORT_TO_PKL = 24
    EXPORT_MONTHLY_RESULTS = 26
    EXPORT_RESULTS_IN_ONE_FILE = 27
    # Runs the parallel lifecycle cost engine (roadmap/cost_spec.md). Opt-in and side-effect free:
    # only writes new files; all legacy outputs stay identical.
    COMPUTE_LIFECYCLE_COSTS = 28
    # Additionally writes the human-readable lifecycle reports: cost_summary.md,
    # lifecycle_report.html (plausibility panel + charts along the calculation chain) and
    # matplotlib PNGs. Implies COMPUTE_LIFECYCLE_COSTS.
    LIFECYCLE_COST_REPORT = 29
    # Writes balance_report.json plus a Sankey per energy carrier (hisim-energy-sankeys-9uoo). Only decides the
    # files: the energy balance of every component that declares energy ports is checked in every
    # run, and one that does not close fails the run whether this is set or not.
    EXPORT_ENERGY_BALANCE = 30
    # Additionally writes cost_audit_timeline_heatmap.png, the year x cost category ledger heatmap,
    # beside cost_audit.csv; the only lifecycle cost file that needs matplotlib without the report.
    # Implies COMPUTE_LIFECYCLE_COSTS.
    LIFECYCLE_COST_AUDIT_HEATMAP = 31

    @staticmethod
    def retired_reason(name: str) -> Optional[str]:
        """Return why ``name`` was retired, or ``None`` if it is not a retired option name."""
        return RETIRED_POST_PROCESSING_OPTIONS.get(name)

    @staticmethod
    def requests_lifecycle_costs(options: Iterable[int]) -> bool:
        """Return whether an option set runs the lifecycle cost engine.

        ``COMPUTE_LIFECYCLE_COSTS`` asks for it directly; ``LIFECYCLE_COST_REPORT`` and ``LIFECYCLE_COST_AUDIT_HEATMAP``
        add files the engine writes, so each implies it. The post-processing and the setup rules both ask this
        question, and a rule that missed one of the implying options would let that run fail after the simulation.

        Args:
            options: The run's post-processing options; plain numbers compare equal to the members they stand for.

        Returns:
            True if any of the three options is in ``options``.
        """
        implying = (
            PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS,
            PostProcessingOptions.LIFECYCLE_COST_REPORT,
            PostProcessingOptions.LIFECYCLE_COST_AUDIT_HEATMAP,
        )
        return any(option in implying for option in options)
