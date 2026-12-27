"""Shared chart output resolution contract across post-processing and lifecycle cost plots."""


class SavedChartResolution:
    """The one resolution, in dots per inch, at which HiSim saves its output and lifecycle cost charts.

    The output charts (line, carpet, single day, monthly bar; through
    :class:`~hisim.postprocessing.chartbase.ChartFontsAndSize`) and the lifecycle cost charts
    (``hisim.economics.report_plots``) are drawn at this resolution. A chart's size in inches and
    its font sizes in points do not depend on it, so only the number of pixels changes. Example: a
    6 x 4 inch line chart is 1800 x 1200 pixels at 300 dpi. 300 dpi is the usual print resolution;
    at 600 dpi a full-year run wrote 143 MB of time-series images for no visible gain. The energy
    Sankey diagrams have a resolution of their own.
    """

    #: Dots per inch of these charts.
    DPI: int = 300
