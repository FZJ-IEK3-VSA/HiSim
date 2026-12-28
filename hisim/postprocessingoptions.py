"""Module containing PostProcessingOptions enum for configuring post-processing features in HiSim.

This module provides the PostProcessingOptions IntEnum class which defines various options
for enabling or disabling specific post-processing features such as plotting, exporting,
and KPI calculations.
"""
from enum import IntEnum, unique
from typing import ClassVar, Dict, Final, Iterable


class RemovedPostProcessingOptions:
    """Removed options and what to do instead, for the error a simulation-parameters file gets that still names one.

    A removed option that is not listed here gets the error for an unknown option, which lists the options there are.
    """

    #: What to do instead of an option of the PDF report.
    NO_PDF_REPORT: Final[str] = "HiSim writes no PDF report any more. Delete the option; charts, tables and KPIs have options of their own"

    #: What to do instead of an option of the old cost calculation.
    ONE_COST_ENGINE: Final[str] = "the lifecycle cost engine computes all costs. Delete the option, and use COMPUTE_LIFECYCLE_COSTS for the costs of the run"

    #: The name of a removed option -> what to do instead.
    ADVICE: ClassVar[Dict[str, str]] = {
        "GENERATE_PDF_REPORT": NO_PDF_REPORT,
        "WRITE_COMPONENTS_TO_REPORT": NO_PDF_REPORT,
        "WRITE_ALL_OUTPUTS_TO_REPORT": NO_PDF_REPORT,
        "WRITE_NETWORK_CHARTS_TO_REPORT": NO_PDF_REPORT,
        "INCLUDE_CONFIGS_IN_PDF_REPORT": NO_PDF_REPORT,
        "INCLUDE_IMAGES_IN_PDF_REPORT": NO_PDF_REPORT,
        "COMPUTE_OPEX": ONE_COST_ENGINE,
        "COMPUTE_CAPEX": ONE_COST_ENGINE,
        "WRITE_COMPONENT_CONFIGS_TO_JSON": "nothing reads the file it wrote. Every run writes realized.energy_system.yaml; delete the option",
        "WRITE_CONFIGS_FOR_SCENARIO_EVALUATION_TO_JSON": (
            "nothing reads the file it wrote. Every run writes realized.energy_system.yaml; delete the option"
        ),
        "WRITE_KPIS_TO_JSON_FOR_BUILDING_SIZER": (
            "the building-sizer program that read its file is gone. Delete the option, and use COMPUTE_KPIS with WRITE_KPIS_TO_JSON for the KPIs of the run"
        ),
        "PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION": (
            "the scenario-evaluation reader is gone and nothing reads its CSVs. Delete the option, "
            "and use COMPUTE_KPIS with WRITE_KPIS_TO_JSON, or EXPORT_TO_CSV, for the results of the run"
        ),
    }


@unique
class PostProcessingOptions(IntEnum):

    """Enum class for enabling / disabling parts of the post processing.

    The numbers are the wire form: a stored option set names them, so a number is never reused
    for a different option. 9, 10, 11, 12, 14, 15, 17, 18, 20, 21, 22 and 25 are therefore gaps rather than free numbers --
    they were options of the PDF report, of the old cost calculation, or options whose files nobody reads any more (:class:`RemovedPostProcessingOptions`). A new
    option takes the next number after the highest, so an old option set can never come back meaning something else.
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
    COMPUTE_KPIS = 19
    WRITE_KPIS_TO_JSON = 23
    EXPORT_TO_PKL = 24
    EXPORT_MONTHLY_RESULTS = 26
    EXPORT_RESULTS_IN_ONE_FILE = 27
    # Runs the lifecycle cost engine (roadmap/cost_spec.md), the only source of costs and emissions. It
    # only adds files: no other file of a run depends on it. A RenoVisor result is assembled from them and requires them.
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
    # Writes the system overview charts into overview_charts/: every chart registered in
    # hisim/postprocessing/overview_charts/runner.py, and after them the chart of the lifecycle costs, which
    # needs one of the options that calculate them (requests_lifecycle_costs). A chart whose data the run
    # lacks is left out and the log says why.
    PLOT_SYSTEM_OVERVIEW = 32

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
