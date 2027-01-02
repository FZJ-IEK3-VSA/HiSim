"""The temperature of the rooms rated by the categories of EN 16798-1 (Chart 10).

Up to three panels stand side by side; a season without steps in the run has none:

- the heating season, with the fixed limits of the standard for it,
- the rest of the year, with the fixed limits for a cooled house or the adaptive ones, which follow the outdoor
  temperature of the days before, for a house without a cooling device; the REHVA Journal describes this division
  of the standard (rehva.eu/rehva-journal/chapter/european-standardisation-on-thermal-environment),
- how many hours are in which category.

The standard rates the operative temperature, what a person in the room feels from the air and the surfaces around. The
comfort KPIs of the building compare the room air with the set temperatures instead, so their hours are others.

All hours of the run count, also those in which nobody is at home. The first category is the strictest; the second is the
usual one for a home. The standard is not free, so its numbers here come from published texts that quote it, which are
named at each number.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Final, List, Optional, Tuple, Union

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim.postprocessing.overview_charts.columns import convert_power_to_kw, find_columns, refuse_not_finite
from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    first_series,
    get_heating_season,
    get_indoor_air_temp_in_celsius,
    get_outdoor_temp_in_celsius,
    overview_style,
    parse_column_name,
    reshape_to_carpet,
    save_figure,
)

CHART_ID: Final[str] = "en16798_comfort"
CHART_STEM: Final[str] = "overview_10_en16798_adaptive_comfort"


class ComfortBand:
    """The bands the six limits of the three categories divide the temperatures into, from cold to warm, by number."""

    NAMES: ClassVar[Tuple[str, ...]] = (
        "Colder than category III",
        "Category III, cold side",
        "Category II, cold side",
        "Category I",
        "Category II, warm side",
        "Category III, warm side",
        "Warmer than category III",
    )
    #: The number after the last band, for the steps the standard has no limits for.
    NOT_RATED: ClassVar[int] = len(NAMES)
    #: The numbers of the bands of the categories I and II.
    CATEGORY_I_OR_II: ClassVar[Tuple[int, ...]] = (2, 3, 4)


@dataclass(frozen=True)
class ComfortLimits:
    """The limits of the operative temperature for homes, as straight lines over the running mean of the outdoor temperature.

    Attributes:
        name: What the limits are for, a part of the panel's title.
        at_zero_in_celsius: The limits at a running mean of 0 °C, rising: the lower ones of the categories III, II and I and
            the upper ones of I, II and III.
        slope: By how many K the limits rise per K of the running mean; 0 for fixed limits.
        lowest_running_mean_in_celsius: The running mean from which on the limits hold.
        highest_running_mean_in_celsius: The running mean up to which they hold.
    """

    #: How far a temperature may be beyond a limit and still count as equal to it: 0.33 * 20 + 15.8 is 22.400000000000002.
    ROUNDING_ERROR_IN_KELVIN: ClassVar[float] = 1e-9

    name: str
    at_zero_in_celsius: Tuple[float, float, float, float, float, float]
    slope: float = 0.0
    lowest_running_mean_in_celsius: float = -np.inf
    highest_running_mean_in_celsius: float = np.inf

    @classmethod
    def for_heating(cls) -> "ComfortLimits":
        """Return the limits of the heating season: 21, 20 and 18 °C, and 25 °C for all three categories.

        Source: the table "Temperature range winter" for residential buildings, bedrooms, that the REHVA Journal quotes from
        EN 16798-1:2019 (rehva.eu/rehva-journal/chapter/new-health-comfort-promoting-cen-standard).
        """
        return cls("heating season", (18.0, 20.0, 21.0, 25.0, 25.0, 25.0))

    @classmethod
    def for_cooled_house(cls) -> "ComfortLimits":
        """Return the limits of a cooled house outside the heating season: 23.5 to 25.5, 23 to 26 and 22 to 27 °C.

        Source: "Temperature range summer" in the table named at :meth:`for_heating`.
        """
        return cls("outside the heating season, cooled house", (22.0, 23.0, 23.5, 25.5, 26.0, 27.0))

    @classmethod
    def for_house_without_cooling(cls) -> "ComfortLimits":
        """Return the adaptive limits of a house that nothing cools, for a running mean from 10 to 30 °C.

        The most comfortable temperature is 0.33 times the running mean plus 18.8 °C. Category I reaches from 3 K below to 2 K
        above it, II from 4 K below to 3 K above, III from 5 K below to 4 K above: 25.4 °C and 22.4 to 27.4 °C for I at 20 °C.

        Source: the function ``adaptive_en`` of the Python package pythermalcomfort, which implements EN 16798-1:2019.
        """
        best = 18.8
        return cls("outside the heating season, no cooling", (best - 5.0, best - 4.0, best - 3.0, best + 2.0, best + 3.0, best + 4.0), 0.33, 10.0, 30.0)

    def at(self, running_mean_in_celsius: np.ndarray) -> np.ndarray:
        """Return the six limits in °C, one row each, for every running mean."""
        return np.asarray(np.add.outer(np.array(self.at_zero_in_celsius), self.slope * running_mean_in_celsius))

    def bands_of(self, operative_in_celsius: np.ndarray, running_mean_in_celsius: np.ndarray) -> np.ndarray:
        """Return the number of the band of each temperature; a temperature equal to a limit is within the category.

        Args:
            operative_in_celsius: The operative temperatures.
            running_mean_in_celsius: The running mean of the outdoor temperature at the same times.

        Returns:
            Positions in :attr:`ComfortBand.NAMES`, or :attr:`ComfortBand.NOT_RATED` where the limits do not hold.
        """
        above_limits_in_kelvin = operative_in_celsius - self.at(running_mean_in_celsius)
        within = self.ROUNDING_ERROR_IN_KELVIN
        bands = (above_limits_in_kelvin[:3] >= -within).sum(axis=0) + (above_limits_in_kelvin[3:] > within).sum(axis=0)
        holds = (running_mean_in_celsius >= self.lowest_running_mean_in_celsius) & (running_mean_in_celsius <= self.highest_running_mean_in_celsius)
        positions: np.ndarray = np.where(holds, bands, ComfortBand.NOT_RATED)
        return positions


@dataclass(frozen=True)
class RoomTemperatures:
    """What the chart needs of a run, by step.

    Attributes:
        operative_in_celsius: The operative temperature of the rooms.
        running_mean_in_celsius: The running mean of the outdoor temperature, the same all day.
        is_heating_season: Whether the step is in the heating season of the heating curve.
        is_cooled: Whether the building has a device that can cool the rooms, also if it never runs, since the standard asks
            whether there is mechanical cooling and not how often it runs.
        step_in_hours: The length of a step.
    """

    #: The weight of the room air in the operative temperature; the rest is that of the inner surfaces. ISO 13790, equation
    #: C.12, the standard the building model follows, as quoted by the open RC_BuildingSimulator of ETH Zurich.
    WEIGHT_OF_AIR: ClassVar[float] = 0.3
    #: The weight of yesterday's running mean in today's; the rest is that of yesterday's mean. This formula and 0.8 are
    #: equation 2 in aceee.org/files/proceedings/2008/data/papers/7_693.pdf, which quotes EN 15251, the standard before. For
    #: EN 16798-1 the documentation of pythermalcomfort's ``running_mean_outdoor_temperature`` names 0.8 too, and
    #: seven days; the REHVA Journal has a sum over seven days as an approximation for places without a record of the mean.
    WEIGHT_OF_OLDER_DAYS: ClassVar[float] = 0.8

    operative_in_celsius: np.ndarray
    running_mean_in_celsius: np.ndarray
    is_heating_season: np.ndarray
    is_cooled: bool
    step_in_hours: float

    @classmethod
    def from_context(cls, context: OverviewChartContext) -> Tuple[Optional["RoomTemperatures"], str]:
        """Read the temperatures of the first building.

        A house counts as cooled if the building says that it has a cooling device, or if any device draws heat from the rooms:
        a heat pump can cool a building whose configuration does not say so.

        Args:
            context: The results of the run.

        Returns:
            The temperatures and an empty text, or None and what is missing.

        Raises:
            ValueError: If a value is not finite, if the building publishes no surface temperature in °C or not whether it has a
                cooling device, or if the heat drawn for cooling is not a power.
        """
        air = get_indoor_air_temp_in_celsius(context.results)
        if air is None:
            return None, "The run has no building that publishes its room temperature in °C."
        outdoor = get_outdoor_temp_in_celsius(context.results)
        if outdoor is None:
            return None, "The run has no outdoor temperature in °C."
        season = get_heating_season(context.results)
        if season is None:
            return None, "The run has no heating curve that tells the heating season, and the limits depend on it."
        building = parse_column_name(str(air.name)).component_name
        surface = first_series(context.results, field_names=("TemperatureInternalSurface",), component_names=(building,), units=("°C",))
        if surface is None:
            raise ValueError(f"The building {building!r} publishes no TemperatureInternalSurface in °C.")
        has_cooling_device = first_series(context.results, field_names=("RoomsHaveACoolingDevice",), component_names=(building,))
        if has_cooling_device is None:
            raise ValueError(f"The building {building!r} does not publish RoomsHaveACoolingDevice.")
        # Every device that cools a room publishes this; a heat pump that cools the heating water does it through the emitters.
        cooling_columns = find_columns(context.results, field_names=("HeatDrawnForCoolingInWatt",))
        cooling = [convert_power_to_kw(context.results[column], column) for column in cooling_columns]
        refuse_not_finite({str(series.name): series for series in (air, outdoor, season, surface, has_cooling_device, *cooling)})
        outdoor_by_day = reshape_to_carpet(outdoor, context.steps_per_day)
        if outdoor_by_day is None:
            return None, "The run does not consist of whole days that begin at midnight, which the running mean of the outdoor temperature needs."
        temperatures = cls(
            operative_in_celsius=cls.WEIGHT_OF_AIR * air.to_numpy(dtype=float) + (1.0 - cls.WEIGHT_OF_AIR) * surface.to_numpy(dtype=float),
            running_mean_in_celsius=np.repeat(cls.running_mean_of_days_before(outdoor_by_day.matrix.mean(axis=0)), context.steps_per_day),
            is_heating_season=season.to_numpy(dtype=float) > 0.5,
            is_cooled=bool((has_cooling_device > 0.5).any()) or any((heat > 0.0).any() for heat in cooling),
            step_in_hours=context.timestep_in_hours,
        )
        return temperatures, ""

    @classmethod
    def running_mean_of_days_before(cls, daily_means_in_celsius: np.ndarray) -> np.ndarray:
        """Return for each day the running mean of the outdoor temperature, which counts the days before it.

        It is 0.2 times yesterday's mean plus 0.8 times yesterday's running mean. The days before the run are unknown, so the
        first day stands for them: 10, 20 and 20 °C give 10, 10 and 12 °C. After ten days this start weighs a tenth.

        Args:
            daily_means_in_celsius: The mean outdoor temperatures of consecutive days, at least one.

        Returns:
            The running mean for each of these days.
        """
        of_yesterday = pd.Series(daily_means_in_celsius).shift(1, fill_value=daily_means_in_celsius[0])
        return np.asarray(of_yesterday.ewm(alpha=1.0 - cls.WEIGHT_OF_OLDER_DAYS, adjust=False).mean())

    def by_season(self) -> Tuple["SeasonPanel", ...]:
        """Return a panel for the heating season and one for the rest of the year, each only if the run has steps in it."""
        other_limits = ComfortLimits.for_cooled_house() if self.is_cooled else ComfortLimits.for_house_without_cooling()
        parts = [(ComfortLimits.for_heating(), "#ef6c00", self.is_heating_season), (other_limits, "#1565c0", ~self.is_heating_season)]
        return tuple(
            SeasonPanel(limits, color, self.operative_in_celsius[steps], self.running_mean_in_celsius[steps], self.step_in_hours)
            for limits, color, steps in parts
            if steps.any()
        )


@dataclass(frozen=True)
class SeasonPanel:
    """The temperatures of one season over the running mean, with the limits that hold in it.

    Attributes:
        limits: The limits.
        color: The colour of the season in the panel of the hours.
        operative_in_celsius: The operative temperature of the rooms, by step.
        running_mean_in_celsius: The running mean of the outdoor temperature, by step.
        step_in_hours: The length of a step.
    """

    #: The categories with their colours, the widest first, which is the order of their lower limits in :class:`ComfortLimits`.
    CATEGORIES: ClassVar[Tuple[Tuple[str, str], ...]] = (("III", "#ffe0b2"), ("II", "#dcedc8"), ("I", "#a5d6a7"))
    #: Into how many cells each axis is divided. A year of one-minute steps has too many points to draw each.
    CELLS_PER_AXIS: ClassVar[int] = 60

    limits: ComfortLimits
    color: str
    operative_in_celsius: np.ndarray
    running_mean_in_celsius: np.ndarray
    step_in_hours: float

    def hours_by_band(self) -> np.ndarray:
        """Return the hours in each band of :attr:`ComfortBand.NAMES`, and last those that are not rated."""
        bands = self.limits.bands_of(self.operative_in_celsius, self.running_mean_in_celsius)
        return np.bincount(bands, minlength=ComfortBand.NOT_RATED + 1) * self.step_in_hours

    @property
    def title(self) -> str:
        """Return how much of the season is in category I or II, for example "98 % of 5,088 rated hours in category I or II"."""
        hours = self.hours_by_band()
        rated = float(hours[: ComfortBand.NOT_RATED].sum())
        name = self.limits.name.capitalize()
        if rated == 0.0:
            return f"{name}:\nno limits at these outdoor temperatures"
        within = float(hours[list(ComfortBand.CATEGORY_I_OR_II)].sum())
        return f"{name}:\n{100.0 * within / rated:.0f} % of {rated:,.0f} rated hours in category I or II"

    def draw(self, ax: Axes) -> None:
        """Draw how many hours have which temperatures, above the areas of the three categories.

        A cell without hours stays empty. Where the limits hold for no running mean the panel shows, it has no areas.
        """
        low, high = float(self.running_mean_in_celsius.min()) - 1.0, float(self.running_mean_in_celsius.max()) + 1.0
        ends = np.clip([low, high], self.limits.lowest_running_mean_in_celsius, self.limits.highest_running_mean_in_celsius)
        limits = self.limits.at(ends) if ends[0] < ends[1] else np.empty((0, 2))
        shown_in_celsius = np.append(limits, [self.operative_in_celsius.min(), self.operative_in_celsius.max()])
        bottom, top = float(shown_in_celsius.min()) - 1.0, float(shown_in_celsius.max()) + 1.0
        for (name, color), lower, upper in zip(self.CATEGORIES, limits[:3], limits[:2:-1], strict=False):
            ax.fill_between(ends, lower, upper, color=color, lw=0.0, label=f"Category {name}")
        cells = ax.hist2d(
            self.running_mean_in_celsius,
            self.operative_in_celsius,
            bins=self.CELLS_PER_AXIS,
            range=[[low, high], [bottom, top]],
            weights=np.full(len(self.operative_in_celsius), self.step_in_hours),
            cmin=1e-9,
            cmap="cividis_r",
            vmin=0.0,
            rasterized=True,
        )[3]
        ax.figure.colorbar(cells, ax=ax, pad=0.015).set_label("Hours in the cell [h]")
        for limit in limits:
            ax.plot(ends, limit, color="#33691e", lw=0.8)
        ax.set_xlabel("Running mean of the outdoor temperature\nof the days before [°C]")
        ax.set_ylabel("Operative temperature of the rooms [°C]")
        if len(limits):
            ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=3, fontsize=8.0)


@dataclass(frozen=True)
class HoursPanel:
    """How many hours of the seasons are in which band.

    Attributes:
        seasons: The panels of the seasons.
    """

    seasons: Tuple[SeasonPanel, ...]

    @property
    def title(self) -> str:
        """Return the title of the panel."""
        return "Hours by category"

    def draw(self, ax: Axes) -> None:
        """Draw a bar for each band, cold ones at the bottom, divided by season; one for the hours without limits only if there are any."""
        hours_by_season = [season.hours_by_band() for season in self.seasons]
        total = np.sum(hours_by_season, axis=0)
        names = list(ComfortBand.NAMES) + (["Not rated, no limits at\nthis running mean"] if total[ComfortBand.NOT_RATED] > 0.0 else [])
        rows = np.arange(len(names))
        left = np.zeros(len(names))
        digits = 1 if total.sum() < 1000.0 else 0
        for season, hours in zip(self.seasons, hours_by_season, strict=True):
            ax.barh(rows, hours[: len(names)], left=left, color=season.color, label=season.limits.name.capitalize())
            left += hours[: len(names)]
        for row in range(len(names)):
            text = f"{total[row]:,.{digits}f} h ({100.0 * total[row] / total.sum():.1f} %)"
            ax.annotate(text, (total[row], row), xytext=(4.0, 0.0), textcoords="offset points", va="center")
        ax.set_yticks(rows, labels=names)
        ax.set_xlim(0.0, 1.35 * total.max())
        ax.set_xlabel("Hours of the run, also when nobody is at home [h]")
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=2, fontsize=8.0)


def draw_en16798_comfort(temperatures: RoomTemperatures) -> Figure:
    """Draw the seasons of the run and the hours by category beside each other.

    Args:
        temperatures: The temperatures of the rooms.

    Returns:
        The figure.
    """
    seasons = temperatures.by_season()
    panels: List[Union[SeasonPanel, HoursPanel]] = [*seasons, HoursPanel(seasons)]
    fig = create_figure((0.6 + 6.0 * len(panels), 5.8))
    of_air = RoomTemperatures.WEIGHT_OF_AIR
    fig.suptitle(f"Operative temperature of the rooms ({of_air:g} air + {1.0 - of_air:g} inner surfaces) rated by EN 16798-1", fontweight="bold")
    for ax, panel in zip(fig.subplots(1, len(panels), squeeze=False)[0], panels, strict=True):
        panel.draw(ax)
        ax.set_title(panel.title)
    return fig


def render_en16798_comfort(context: OverviewChartContext) -> OverviewChartResult:
    """Write how the rooms are rated, or say why the chart is left out."""
    if len(context.results) == 0:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason="The results have no steps.")
    temperatures, missing = RoomTemperatures.from_context(context)
    if temperatures is None:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=missing)
    with overview_style():
        fig = draw_en16798_comfort(temperatures)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
