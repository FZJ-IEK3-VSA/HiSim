"""Distribution of the room and the hot-water temperature by month (Chart 04), known as a ridgeline or joy plot.

Each month is one row with a curve that shows which temperatures were frequent in it; red dots mark the lowest and the
highest value of the month. Behind the rows the chart shades where it is too cold or unusually warm, and beside each row
it says for how many hours the month was there.

The room and the hot-water tank each have a panel. A house that has only one of the two gets the chart with one panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Final, List, Optional, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from scipy.ndimage import gaussian_filter1d

from hisim.contracts.kpi_names import ComfortKpiNames
from hisim.postprocessing.energy_balance.statistics import StorageTemperatureThresholds
from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_MONTHLY,
    MONTH_NAMES,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    first_series,
    get_dhw_tank_temp_in_celsius,
    get_indoor_air_temp_in_celsius,
    overview_style,
    parse_column_name,
    save_figure,
)

CHART_ID: Final[str] = "monthly_ridgeline"
CHART_STEM: Final[str] = "overview_04_monthly_ridgelines"


def lowest_in_celsius(results: pd.DataFrame, field_name: str) -> Optional[float]:
    """Return the lowest value of a set temperature over the run, in °C.

    Args:
        results: The result columns of the run.
        field_name: The output, for example ``"SetHeatingTemperatureOfStepInCelsius"``.

    Returns:
        The temperature, or None if no component publishes the output.

    Raises:
        ValueError: If a value is not finite.
    """
    series = first_series(results, field_names=(field_name,), units=("°C",))
    if series is None:
        return None
    if not np.isfinite(series.to_numpy(dtype=float)).all():
        raise ValueError(f"The results have values that are not finite in {series.name!r}.")
    return float(series.min())


@dataclass(frozen=True)
class MonthlyTemperatures:
    """One panel: a temperature of the run and the limits it is compared with.

    Attributes:
        title: What the temperature is of, with the component's name.
        temp_in_celsius: The temperature of every step.
        cold_label: What it means to be below the lower limit.
        cold_limit_in_celsius: The lower limit, or None if the run does not tell it.
        warm_label: What it means to be above the upper limit.
        warm_limit_in_celsius: The upper limit, or None if the run does not tell it.
    """

    title: str
    temp_in_celsius: pd.Series
    cold_label: str
    cold_limit_in_celsius: Optional[float]
    warm_label: str
    warm_limit_in_celsius: Optional[float]

    def __post_init__(self) -> None:
        """Refuse a temperature that is not finite.

        Raises:
            ValueError: If a step has no finite value; the message names the column.
        """
        if not np.isfinite(self.temp_in_celsius.to_numpy(dtype=float)).all():
            raise ValueError(f"The results have values that are not finite in {self.temp_in_celsius.name!r}.")

    @classmethod
    def of_the_room(cls, results: pd.DataFrame) -> Optional["MonthlyTemperatures"]:
        """Read the indoor air temperature, or return None without a building.

        The limits are those of the building's comfort KPIs. The lower one follows the heating set temperature: with
        20 °C it is 19 °C. Where a night setback lowers the set temperature, the lowest one counts, so that a room
        below the limit was too cold at any time of the day.

        Args:
            results: The result columns of the run.

        Returns:
            The panel or None.
        """
        temp_in_celsius = get_indoor_air_temp_in_celsius(results)
        if temp_in_celsius is None:
            return None
        set_temp_in_celsius = lowest_in_celsius(results, "SetHeatingTemperatureOfStepInCelsius")
        return cls(
            title=f"Indoor air, {parse_column_name(str(temp_in_celsius.name)).component_name}",
            temp_in_celsius=temp_in_celsius,
            cold_label=f"More than {ComfortKpiNames.UNDERHEATING_TOLERANCE_IN_KELVIN:g} K below the heating set temperature",
            cold_limit_in_celsius=None if set_temp_in_celsius is None else set_temp_in_celsius - ComfortKpiNames.UNDERHEATING_TOLERANCE_IN_KELVIN,
            warm_label="Overheated",
            warm_limit_in_celsius=ComfortKpiNames.OVERHEATING_THRESHOLD_IN_CELSIUS,
        )

    @classmethod
    def of_the_hot_water_tank(cls, results: pd.DataFrame) -> Optional["MonthlyTemperatures"]:
        """Read the temperature of the hot-water tank, or return None without one.

        The upper limit is the lowest set temperature the controller asks the heat generator to supply. The energy
        manager raises it to store surplus electricity: with 60 °C that becomes 70 °C, and a tank at 66 °C holds surplus.

        Args:
            results: The result columns of the run.

        Returns:
            The panel or None.
        """
        temp_in_celsius = get_dhw_tank_temp_in_celsius(results)
        if temp_in_celsius is None:
            return None
        return cls(
            title=f"Hot-water tank, {parse_column_name(str(temp_in_celsius.name)).component_name}",
            temp_in_celsius=temp_in_celsius,
            cold_label="Too cold for a warm tap",
            cold_limit_in_celsius=StorageTemperatureThresholds.BELOW_IN_CELSIUS,
            warm_label="Hotter than the regular supply",
            warm_limit_in_celsius=lowest_in_celsius(results, "SupplyTemperatureSetForDHWInCelsius"),
        )

    def by_month(self) -> List[Tuple[str, np.ndarray]]:
        """Return the values of every month of the run, in the order of time.

        Returns:
            The name and the values of each month; the name has the year if the run touches more than one, for example "Jan 2022".
        """
        times = pd.DatetimeIndex(self.temp_in_celsius.index)
        several_years = times[0].year != times[-1].year
        return [
            (f"{MONTH_NAMES[month - 1]} {year}" if several_years else MONTH_NAMES[month - 1], values.to_numpy(dtype=float))
            for (year, month), values in self.temp_in_celsius.groupby([times.year, times.month])
        ]


class RidgelineStyle:
    """The sizes and colours of the chart."""

    #: The number of cells the temperature axis is divided into.
    CELLS: ClassVar[int] = 400
    #: The standard deviation of the smoothing in cells. It is 1 % of the axis: enough to smooth the curve, too little to
    #: join two frequent temperatures into one.
    SMOOTHING_IN_CELLS: ClassVar[int] = 4
    #: The share of the axis that stays free on either side of the values, more than the smoothing spreads them.
    MARGIN: ClassVar[float] = 0.05
    #: The height of the highest point of each curve; the rows are 1 apart.
    PEAK_HEIGHT: ClassVar[float] = 0.85
    COLD: ClassVar[str] = "#1565c0"
    USUAL: ClassVar[str] = "#2e7d32"
    WARM: ClassVar[str] = "#e65100"
    CURVE: ClassVar[str] = "#607d8b"
    EXTREMES: ClassVar[str] = "#b71c1c"


def distribution_curve(values: np.ndarray, low: float, high: float) -> Tuple[np.ndarray, np.ndarray]:
    """Return how frequent the values are between two limits, as a smooth curve.

    The values are counted in narrow cells and the counts smoothed with a bell curve of fixed width. This gives a curve
    for any number of values: a month that stays at 21 °C is one narrow peak there, and one that is at 20 °C half of the
    time and at 24 °C the other half has two equal ones.

    Args:
        values: The values, all between ``low`` and ``high``.
        low: The left end of the axis.
        high: The right end of the axis.

    Returns:
        The centres of the cells, and the height of the curve, whose highest point is 1.
    """
    counts, edges = np.histogram(values, bins=RidgelineStyle.CELLS, range=(low, high))
    heights = gaussian_filter1d(counts.astype(float), sigma=RidgelineStyle.SMOOTHING_IN_CELLS, mode="constant")
    return (edges[:-1] + edges[1:]) / 2.0, np.asarray(heights / heights.max(), dtype=float)


def _draw_panel(ax: Axes, panel: MonthlyTemperatures, timestep_in_hours: float) -> None:
    """Draw one temperature with a row for each month, the first month at the top."""
    cold, warm = panel.cold_limit_in_celsius, panel.warm_limit_in_celsius
    shown = [float(panel.temp_in_celsius.min()), float(panel.temp_in_celsius.max())] + [limit for limit in (cold, warm) if limit is not None]
    margin = RidgelineStyle.MARGIN * max(max(shown) - min(shown), 1.0)
    low, high = min(shown) - margin, max(shown) + margin

    if cold is not None:
        ax.axvspan(low, cold, color=RidgelineStyle.COLD, alpha=0.14, lw=0.0, label=f"{panel.cold_label} (< {cold:g} °C)")
    ax.axvspan(low if cold is None else cold, high if warm is None else warm, color=RidgelineStyle.USUAL, alpha=0.08, lw=0.0)
    if warm is not None:
        ax.axvspan(warm, high, color=RidgelineStyle.WARM, alpha=0.14, lw=0.0, label=f"{panel.warm_label} (> {warm:g} °C)")

    months = panel.by_month()
    notes = []
    for row, (_, values) in enumerate(months):
        x, heights = distribution_curve(values, low, high)
        ax.fill_between(x, row, row - RidgelineStyle.PEAK_HEIGHT * heights, color=RidgelineStyle.CURVE, alpha=0.75, lw=0.0)
        ax.plot(x, row - RidgelineStyle.PEAK_HEIGHT * heights, color="#263238", lw=0.8)
        coldest, warmest = float(values.min()), float(values.max())
        label = "Lowest and highest value of the month" if row == 0 else None
        ax.plot([coldest, warmest], [row, row], ls="none", marker="o", ms=3.5, color=RidgelineStyle.EXTREMES, label=label)
        note = f"{coldest:.1f} to {warmest:.1f} °C"
        if cold is not None and coldest < cold:
            note += f"\n{np.count_nonzero(values < cold) * timestep_in_hours:.3g} h < {cold:g} °C"
        if warm is not None and warmest > warm:
            note += f"\n{np.count_nonzero(values > warm) * timestep_in_hours:.3g} h > {warm:g} °C"
        notes.append(note)

    rows = np.arange(len(months))
    ax.set_yticks(rows, [name for name, _ in months], fontweight="bold")
    beside = ax.secondary_yaxis("right")
    beside.set_yticks(rows - 0.4, notes, fontsize=7.5)
    beside.tick_params(length=0.0)
    ax.set_xlim(low, high)
    ax.set_ylim(len(months) - 0.8, -1.0)
    ax.grid(True, axis="y")
    ax.set_xlabel("Temperature [°C]")
    ax.set_title(panel.title)


def draw_monthly_ridgeline(panels: List[MonthlyTemperatures], timestep_in_hours: float) -> Figure:
    """Draw the panels side by side.

    Args:
        panels: The temperatures, at least one.
        timestep_in_hours: The step length in hours.

    Returns:
        The figure.
    """
    months = len(panels[0].by_month())
    fig = create_figure((7.8 * len(panels), 2.6 + 0.62 * max(months, 4)))
    fig.suptitle("Distribution of the Temperatures by Month (each curve scaled to its own peak)", fontsize=13.0, fontweight="bold")
    for part, panel in zip(fig.subfigures(1, len(panels), squeeze=False)[0], panels, strict=True):
        _draw_panel(part.subplots(), panel, timestep_in_hours)
        part.legend(loc="outside lower center", fontsize=8.5, frameon=False)
    return fig


def render_monthly_ridgeline(context: OverviewChartContext) -> OverviewChartResult:
    """Write the monthly distributions of the room and the hot-water temperature, or say why they are left out."""
    if context.number_of_days < MIN_DAYS_FOR_MONTHLY:
        reason = f"Requires at least {MIN_DAYS_FOR_MONTHLY} days (got {context.number_of_days:.1f})."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    candidates = (MonthlyTemperatures.of_the_room(context.results), MonthlyTemperatures.of_the_hot_water_tank(context.results))
    panels = [panel for panel in candidates if panel is not None]
    if not panels:
        reason = "The run has neither a building nor a hot-water tank that publishes its temperature."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    with overview_style():
        fig = draw_monthly_ridgeline(panels, context.timestep_in_hours)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
