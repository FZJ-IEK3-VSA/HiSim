"""How the heat pump, the emitters and the battery are run (Chart 08).

Up to three panels stand side by side:

- how long the heat pump's compressor runs from each start to its stop,
- the temperatures of the water that enters and leaves the emitters,
- by how much the battery's state of charge moves within a day, by month.

A house without the component of a panel gets the chart without that panel, and the log says why.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict, Final, List, Optional, Tuple, Union

import numpy as np
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator, NullFormatter

from hisim import log
from hisim.contracts.compressor_running_time import CompressorRunningTime, HeatingRuns
from hisim.postprocessing.energy_balance.statistics import LoopStatistics
from hisim.postprocessing.overview_charts.columns import refuse_not_finite
from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    find_columns,
    first_series,
    get_battery_soc_in_percent,
    get_emitter_inlet_temp_in_celsius,
    get_emitter_mass_flow_in_kg_per_second,
    get_emitter_return_temp_in_celsius,
    months_of_run,
    overview_style,
    parse_column_name,
    reshape_to_carpet,
    save_figure,
)

CHART_ID: Final[str] = "cycling_hydronics"
CHART_STEM: Final[str] = "overview_08_cycling_hydronics_battery"


@dataclass(frozen=True)
class CompressorSteps:
    """What a heat pump publishes about its compressor, step by step.

    Attributes:
        on_off_state: The operating mode, with the values :class:`CompressorRunningTime` names.
        counter_on_off: The starts counted so far.
        space_heating_ratio: The share of the step in which it heats or cools the rooms' circuit at full output, from 0 to 1.
        heating_share: The share of the step in which the compressor heats, from 0 to 1.
    """

    on_off_state: np.ndarray
    counter_on_off: np.ndarray
    space_heating_ratio: np.ndarray
    heating_share: np.ndarray

    @staticmethod
    def names_of_heat_pumps(context: OverviewChartContext) -> List[str]:
        """Return the names of the heat pumps that publish their operating mode."""
        return [parse_column_name(column).component_name for column in find_columns(context.results, field_names=("OnOffStateHeatpump",))]

    @classmethod
    def from_context(cls, context: OverviewChartContext, name: str) -> "CompressorSteps":
        """Read the steps of one heat pump.

        Args:
            context: The results of the run.
            name: The name of the heat pump.

        Returns:
            The steps.

        Raises:
            ValueError: If a value is not finite, or if the heat pump lacks an output that tells how long it runs.
        """
        outputs = ("OnOffStateHeatpump", "CounterOnOff", "ThermalOutputPowerSH", "ActualPartLoadRatioSh", "ThermalPowerAtMinimumLoadSpaceHeatingInWatt")
        found = {field: first_series(context.results, field_names=(field,), component_names=(name,)) for field in outputs}
        # A heat pump that heats no hot water does not publish this ratio.
        hot_water_ratio = first_series(context.results, field_names=("ActualPartLoadRatioDhw",), component_names=(name,))
        refuse_not_finite({**found, "ActualPartLoadRatioDhw": hot_water_ratio})
        values = {field: series.to_numpy(dtype=float) for field, series in found.items() if series is not None}
        missing = [field for field in outputs if field not in values]
        if missing:
            raise ValueError(f"The heat pump {name!r} publishes no {', '.join(missing)}.")
        heating_share = CompressorRunningTime.share_of_each_step(
            on_off_state=values["OnOffStateHeatpump"],
            space_heating_thermal_power_in_watt=values["ThermalOutputPowerSH"],
            space_heating_ratio=values["ActualPartLoadRatioSh"],
            hot_water_ratio=None if hot_water_ratio is None else hot_water_ratio.to_numpy(dtype=float),
            minimum_output_in_watt=values["ThermalPowerAtMinimumLoadSpaceHeatingInWatt"],
        )
        return cls(
            on_off_state=values["OnOffStateHeatpump"],
            counter_on_off=values["CounterOnOff"],
            space_heating_ratio=values["ActualPartLoadRatioSh"],
            heating_share=heating_share,
        )


@dataclass(frozen=True)
class CompressorPanel:
    """How long the compressors of the heat pumps run from each start to the stop.

    Attributes:
        runs: The lengths of the runs of all heat pumps, at least one.
    """

    #: The marks of the time axis, in min. The axis always holds the mark at 30 min.
    TICKS_IN_MINUTES: ClassVar[Dict[int, str]] = {1: "1 min", 5: "5 min", 30: "30 min", 120: "2 h", 480: "8 h", 1440: "1 d", 10080: "7 d", 43200: "30 d"}
    NUMBER_OF_BARS: ClassVar[int] = 24

    runs: HeatingRuns

    @classmethod
    def from_context(cls, context: OverviewChartContext) -> Tuple[Optional["CompressorPanel"], str]:
        """Read the runs of every heat pump from its operating mode and its count of starts.

        Args:
            context: The results of the run.

        Returns:
            The panel and an empty text, or None and what the run has instead.

        Raises:
            ValueError: If a value is not finite, if a part-load ratio is not from 0 to 1, or if a heat pump lacks an
                output that tells how long it runs.
        """
        heat_pumps = CompressorSteps.names_of_heat_pumps(context)
        if not heat_pumps:
            return None, "no heat pump that publishes its operating mode"
        of_each = [cls.runs_of(context, name) for name in heat_pumps]
        runs = HeatingRuns(
            for_the_rooms_in_minutes=tuple(length for of_one in of_each for length in of_one.for_the_rooms_in_minutes),
            for_hot_water_only_in_minutes=tuple(length for of_one in of_each for length in of_one.for_hot_water_only_in_minutes),
        )
        if not runs.for_the_rooms_in_minutes and not runs.for_hot_water_only_in_minutes:
            return None, "a heat pump that never heats"
        return cls(runs=runs), ""

    @staticmethod
    def runs_of(context: OverviewChartContext, name: str) -> HeatingRuns:
        """Return the runs of one heat pump.

        Args:
            context: The results of the run.
            name: The name of the heat pump.

        Returns:
            The lengths of its runs.

        Raises:
            ValueError: If a value is not finite, if a part-load ratio is not from 0 to 1, or if the heat pump lacks an
                output that tells how long it runs.
        """
        steps = CompressorSteps.from_context(context, name)
        return CompressorRunningTime.heating_runs(
            on_off_state=steps.on_off_state,
            counter_on_off=steps.counter_on_off,
            running_minutes=steps.heating_share * context.timestep_in_seconds / 60.0,
        )

    @property
    def title(self) -> str:
        """Return the title of the panel."""
        return "How long the heat pump runs"

    def draw(self, ax: Axes) -> None:
        """Draw how many runs have which length, on a logarithmic time axis."""
        limit = HeatingRuns.SHORTEST_MEDIAN_RUN_IN_MINUTES
        for_the_rooms, for_hot_water_only = self.runs.for_the_rooms_in_minutes, self.runs.for_hot_water_only_in_minutes
        uses = ((for_the_rooms, "For the rooms", "#ef6c00"), (for_hot_water_only, "Only for the hot water", "#00897b"))
        lengths_by_use, names, colors = zip(*(use for use in uses if use[0]), strict=True)
        lengths = [limit, *for_the_rooms, *for_hot_water_only]
        low, high = 0.8 * min(lengths), 1.25 * max(lengths)
        ax.hist(
            lengths_by_use,
            bins=np.geomspace(low, high, self.NUMBER_OF_BARS + 1).tolist(),
            stacked=True,
            color=colors,
            label=[f"{name} ({len(runs)}, median {np.median(runs):.0f} min)" for runs, name in zip(lengths_by_use, names, strict=True)],
        )
        if for_the_rooms:
            ax.axvline(limit, color="#c62828", ls="--", lw=1.3, label=f"Shortest plausible median for the rooms, {limit:g} min (estimate)")
        ax.set_xscale("log")
        ticks = {minutes: label for minutes, label in self.TICKS_IN_MINUTES.items() if low <= minutes <= high}
        ax.set_xticks(list(ticks), labels=list(ticks.values()))
        ax.xaxis.set_minor_formatter(NullFormatter())
        ax.set_xlim(low, high)
        ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax.margins(y=0.25)
        ax.set_xlabel("Time from a start to the next stop\n(at the beginning and end of the simulation the part within it)")
        ax.set_ylabel("Number of runs")
        ax.legend(loc="upper left", fontsize=8.0, framealpha=1.0)


@dataclass(frozen=True)
class EmitterPanel:
    """The emitter supply and circuit return (pipe-water mean) temperatures in the steps in which water flows.

    Attributes:
        inlet_in_celsius: The water that enters the emitters, behind the mixing valve, by step.
        return_in_celsius: The circuit's return water (pipe-water mean while running), by step.
        drawn_in_kg_per_second: The water drawn from the buffer or the generator, less than flows through the emitters
            while the valve mixes.
        design_supply_in_celsius: The design supply temperature of the emitters, or None if the run does not tell one.
    """

    #: The width and height of a cell of the picture. The steps in a cell are drawn together with the mean of their flow:
    #: of the several hundred thousand points of a year of one-minute steps most would lie hidden under others.
    CELL_IN_KELVIN: ClassVar[float] = 0.5
    #: The temperature differences between inlet and return that are drawn as lines, in K.
    SPREADS_IN_KELVIN: ClassVar[Tuple[int, ...]] = (0, 5, 10, 15, 20)

    inlet_in_celsius: np.ndarray
    return_in_celsius: np.ndarray
    drawn_in_kg_per_second: np.ndarray
    design_supply_in_celsius: Optional[float]

    @classmethod
    def from_context(cls, context: OverviewChartContext) -> Tuple[Optional["EmitterPanel"], str]:
        """Read the temperatures of one heat distribution system.

        Args:
            context: The results of the run and the design supply temperature.

        Returns:
            The panel and an empty text, or None and what the run has instead.

        Raises:
            ValueError: If a value is not finite, or if the system publishes no return temperature in °C or no flow in kg/s.
        """
        inlet = get_emitter_inlet_temp_in_celsius(context.results)
        if inlet is None:
            return None, "no heat distribution system that publishes the temperature of its emitters"
        name = parse_column_name(str(inlet.name)).component_name
        water_return = get_emitter_return_temp_in_celsius(context.results, component_names=(name,))
        drawn = get_emitter_mass_flow_in_kg_per_second(context.results, component_names=(name,))
        if water_return is None or drawn is None:
            raise ValueError(f"The heat distribution system {name!r} publishes no WaterTemperatureOutput in °C or no WaterMassFlowHDS in kg/s.")
        refuse_not_finite({str(series.name): series for series in (inlet, water_return, drawn)})
        flows = LoopStatistics.flowing_steps(drawn.to_numpy(dtype=float))
        if not flows.any():
            return None, "a heat distribution system in which water never flows"
        panel = cls(
            inlet_in_celsius=inlet.to_numpy(dtype=float)[flows],
            return_in_celsius=water_return.to_numpy(dtype=float)[flows],
            drawn_in_kg_per_second=drawn.to_numpy(dtype=float)[flows],
            design_supply_in_celsius=context.metadata.get("design_supply_temp_in_celsius"),
        )
        return panel, ""

    @property
    def title(self) -> str:
        """Return how much the circuit return differs from emitter supply, e.g. ``"Emitters: circuit return 5.2 K cooler, mean of the steps with flow"``.

        Every step with flow counts the same. The flow through the emitters is not published and the water drawn is less
        than it, so there is no weight for the mean.
        """
        spread = float(np.mean(self.inlet_in_celsius - self.return_in_celsius))
        return f"Emitters: circuit return {abs(spread):.1f} K {'cooler' if spread >= 0.0 else 'warmer'}, mean of the steps with flow"

    @classmethod
    def cell_edges(cls, temps_in_celsius: np.ndarray) -> np.ndarray:
        """Return the edges of the cells that hold all temperatures, for example 20.0, 20.5 and 21.0 for 20.1 and 20.5 °C."""
        first, last = (int(np.floor(limit / cls.CELL_IN_KELVIN)) for limit in (temps_in_celsius.min(), temps_in_celsius.max()))
        return np.arange(first, last + 2) * cls.CELL_IN_KELVIN

    def mean_flow_by_cell(self, return_edges: np.ndarray, inlet_edges: np.ndarray) -> np.ndarray:
        """Return the mean of the water drawn in the steps of each cell, in kg/s, with a row for each inlet cell; NaN for a cell without a step."""
        edges = [inlet_edges, return_edges]
        steps, _, _ = np.histogram2d(self.inlet_in_celsius, self.return_in_celsius, bins=edges)
        flow, _, _ = np.histogram2d(self.inlet_in_celsius, self.return_in_celsius, bins=edges, weights=self.drawn_in_kg_per_second)
        return np.asarray(np.divide(flow, steps, out=np.full_like(flow, np.nan), where=steps > 0.0))

    def draw(self, ax: Axes) -> None:
        """Draw which pairs of temperatures occur and, as their colour, how much water is drawn then."""
        return_edges, inlet_edges = self.cell_edges(self.return_in_celsius), self.cell_edges(self.inlet_in_celsius)
        cells = ax.pcolormesh(return_edges, inlet_edges, self.mean_flow_by_cell(return_edges, inlet_edges), cmap="viridis", vmin=0.0, rasterized=True)
        ax.figure.colorbar(cells, ax=ax, pad=0.015).set_label("Water drawn from the buffer or generator, mean [kg/s]")
        low, high = return_edges[0] - 1.0, return_edges[-1] + 1.0
        shown = inlet_edges if self.design_supply_in_celsius is None else np.append(inlet_edges, self.design_supply_in_celsius)
        bottom, top = shown.min() - 1.0, shown.max() + 1.0
        for spread in self.SPREADS_IN_KELVIN:
            end = min(high, top - spread)
            if end > low and end + spread > bottom:
                ax.plot([low, high], [low + spread, high + spread], color="#78909c", ls="-" if spread == 0 else ":", lw=1.1)
                ax.annotate(f"{spread} K", (end, end + spread), xytext=(-4.0, -4.0), textcoords="offset points", ha="right", va="top", fontsize=8.0, color="#455a64")
        if self.design_supply_in_celsius is not None:
            ax.axhline(self.design_supply_in_celsius, color="#c62828", ls="--", lw=1.3, label=f"Design supply temperature, {self.design_supply_in_celsius:g} °C")
            ax.legend(loc="lower right", fontsize=8.0)
        ax.set_xlim(low, high)
        ax.set_ylim(bottom, top)
        ax.set_xlabel("Circuit return water (pipe mean) [°C]\n(lines: the same difference between emitter supply and circuit return)")
        ax.set_ylabel("Water entering the emitters [°C]")


@dataclass(frozen=True)
class BatteryPanel:
    """By how much the state of charge of the battery moves within a day.

    Attributes:
        swing_in_percent: The highest less the lowest state of charge of each day, in percent of the capacity. The battery
            publishes its charge at the end of a step, so a day begins with the last value of the day before. The charge at
            the beginning of the run is not published.
        month_of_day: The number of the month each day is in, from 0 for the first month of the run.
        month_names: The names of the months.
    """

    swing_in_percent: np.ndarray
    month_of_day: np.ndarray
    month_names: Tuple[str, ...]

    @classmethod
    def from_context(cls, context: OverviewChartContext) -> Tuple[Optional["BatteryPanel"], str]:
        """Read the state of charge day by day.

        Args:
            context: The results of the run.

        Returns:
            The panel and an empty text, or None and what the run has instead.

        Raises:
            ValueError: If a value is not finite, or if the state of charge has a unit other than a share or percent.
        """
        soc = get_battery_soc_in_percent(context.results)
        if soc is None:
            return None, "no battery that publishes its state of charge"
        refuse_not_finite({str(soc.name): soc})
        by_day = reshape_to_carpet(soc, context.steps_per_day)
        if by_day is None:
            return None, "a battery, but not whole days that begin at midnight"
        month_of_day, month_names = months_of_run(by_day.day_dates)
        last_of_day_before = np.append(by_day.matrix[0, 0], by_day.matrix[-1, :-1])
        swing_in_percent = np.ptp(np.vstack((last_of_day_before, by_day.matrix)), axis=0)
        return cls(swing_in_percent=swing_in_percent, month_of_day=month_of_day, month_names=tuple(month_names)), ""

    @property
    def title(self) -> str:
        """Return the mean of the days, for example ``"Battery: the charge moves by 63 % of the capacity a day on average"``."""
        return f"Battery: the charge moves by {np.mean(self.swing_in_percent):.0f} % of the capacity a day on average"

    def draw(self, ax: Axes) -> None:
        """Draw how the days of each month are distributed."""
        months = list(range(len(self.month_names)))
        parts = ax.violinplot([self.swing_in_percent[self.month_of_day == month] for month in months], positions=months, showmedians=True, widths=0.8)
        for body in parts["bodies"]:  # type: ignore[attr-defined]
            body.set(facecolor="#43a047", alpha=0.6)
        for name in ("cbars", "cmins", "cmaxes"):
            parts[name].set(color="#43a047", lw=1.0)
        parts["cmedians"].set(color="#1b5e20", lw=2.0, label="Median of the days")
        ax.set_xticks(months, labels=self.month_names, rotation=45 if len(months) > 6 else 0)
        ax.set_ylim(0.0, 105.0)
        ax.set_ylabel("Highest less lowest state of charge of a day [%]")
        ax.legend(loc="upper right", fontsize=8.0)


Panel = Union[CompressorPanel, EmitterPanel, BatteryPanel]


def draw_cycling_hydronics(panels: List[Panel]) -> Figure:
    """Draw the panels beside each other.

    Args:
        panels: The panels, at least one.

    Returns:
        The figure.

    Raises:
        ValueError: If there is no panel.
    """
    fig = create_figure((0.6 + 6.4 * len(panels), 5.6))
    for ax, panel in zip(fig.subplots(1, len(panels), squeeze=False)[0], panels, strict=True):
        panel.draw(ax)
        ax.set_title(panel.title)
        ax.grid(True)
        ax.set_axisbelow(True)
    return fig


def render_cycling_hydronics(context: OverviewChartContext) -> OverviewChartResult:
    """Write how the heat pump, the emitters and the battery are run, or say why the chart is left out."""
    if len(context.results) == 0:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason="The results have no steps.")
    found = [kind.from_context(context) for kind in (CompressorPanel, EmitterPanel, BatteryPanel)]
    panels = [panel for panel, _ in found if panel is not None]
    if not panels:
        reason = f"The run has {', '.join(instead for _, instead in found)}."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    for panel, instead in found:
        if panel is None:
            log.information(f"A panel of the overview chart '{CHART_ID}' is left out: the run has {instead}.")
    with overview_style():
        fig = draw_cycling_hydronics(panels)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
