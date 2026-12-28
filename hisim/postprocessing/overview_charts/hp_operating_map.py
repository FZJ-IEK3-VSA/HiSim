"""Heat pump operating map (Chart 02): efficiency and heat output over the outdoor temperature.

- Panel A: the COP of every step in which the heat pump heats the rooms or the hot water, coloured by the temperature of
  the water it supplies, with one Carnot curve for each of the two and the outdoor temperatures at which it defrosts.
- Panel B: how often the heat pump gives which heat output, with the steps in which the backup rod helps, the heat the
  building gets on each day, and the rated and the lowest output of the machine.

Every number comes from the run. What the run does not tell is left out, for example the rated output.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Final, Optional, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.colors import Normalize
from matplotlib.figure import Figure

from hisim.postprocessing.overview_charts.columns import sum_series
from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_building_heat_delivered_in_kw,
    get_hp_series,
    get_outdoor_temp_in_celsius,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "hp_operating_map"
CHART_STEM: Final[str] = "overview_02_hp_operating_map"


@dataclass(frozen=True)
class HeatPumpMode:
    """The steps in which the heat pump heats one of its two consumers, the rooms or the hot water.

    Attributes:
        outdoor_temp_in_celsius: The outdoor temperature of these steps.
        cop: The heat over the electricity of the compressor and the backup rod.
        supply_temp_in_celsius: The temperature of the water the heat pump supplies.
    """

    #: The offset between °C and K.
    ZERO_CELSIUS_IN_KELVIN: ClassVar[float] = 273.15

    outdoor_temp_in_celsius: np.ndarray
    cop: np.ndarray
    supply_temp_in_celsius: np.ndarray

    @classmethod
    def carnot_cop(cls, outdoor_temp_in_celsius: np.ndarray, supply_temp_in_celsius: np.ndarray) -> np.ndarray:
        """Return the highest COP physics allows between two temperatures; NaN where the outdoor air is not colder than the water.

        For example, 35 °C water at 0 °C outdoors gives 308.15 K / 35 K = 8.8.
        """
        lift_in_kelvin = np.asarray(supply_temp_in_celsius - outdoor_temp_in_celsius, dtype=float)
        lift_in_kelvin = np.where(lift_in_kelvin > 0.0, lift_in_kelvin, np.nan)
        return np.asarray((supply_temp_in_celsius + cls.ZERO_CELSIUS_IN_KELVIN) / lift_in_kelvin, dtype=float)

    def median_carnot_share(self) -> Optional[float]:
        """Return the median over the steps of the COP as a share of the Carnot COP, or None if no step has a lift."""
        share = self.cop / self.carnot_cop(self.outdoor_temp_in_celsius, self.supply_temp_in_celsius)
        share = share[np.isfinite(share)]
        return float(np.median(share)) if share.size else None


@dataclass(frozen=True)
class HeatPumpOperation:
    """What the chart shows of the heat pump.

    Attributes:
        outdoor_temp_in_celsius: The outdoor temperature of every step.
        heat_in_kw: The heat output of every step, for the rooms and the hot water together, with the backup rod's.
        rod_in_kw: The electricity of the backup rod, which is also its heat, of every step.
        is_defrosting: The steps with a defrosting in them.
        defrost_hours: How long the machine defrosted in the whole run, which is less than the steps of ``is_defrosting``.
        space_heating: The steps that heat the rooms.
        hot_water: The steps that heat the hot water.
        lowest_heat_in_kw: The lowest output the compressor holds without switching off and on, or None.
        has_ground_source: True if the machine runs a brine or well pump, so that its source is not the outdoor air.
    """

    #: A power below 1 W is a rounding error of the simulation, not an operation.
    ROUNDING_ERROR_IN_KW: ClassVar[float] = 0.001

    outdoor_temp_in_celsius: np.ndarray
    heat_in_kw: np.ndarray
    rod_in_kw: np.ndarray
    is_defrosting: np.ndarray
    defrost_hours: float
    space_heating: HeatPumpMode
    hot_water: HeatPumpMode
    lowest_heat_in_kw: Optional[float]
    has_ground_source: bool

    @classmethod
    def from_results(cls, results: pd.DataFrame) -> Tuple[Optional["HeatPumpOperation"], str]:
        """Read the heat pump's operation from the result columns.

        The heat output contains the heat of the backup rod, the electricity of the compressor does not contain the rod's.
        The rod's electricity is therefore added to it. Example: 8 kW of heat from 1.5 kW for the compressor and
        2 kW for the rod is a COP of 2.3 and not of 5.3. If several heat pumps heat the rooms and the hot water in the
        same step, the rod's electricity is divided like the heat.

        Args:
            results: The result columns of the run.

        Returns:
            The operation and an empty text, or None and the reason why the chart cannot be drawn.

        Raises:
            ValueError: If a value is not finite.
        """
        hp = get_hp_series(results)
        if hp is None:
            return None, "The run has no heat pump that heats water (no ThermalOutputPowerSH or ThermalOutputPowerDHW)."
        series = {
            "TemperatureOutside": get_outdoor_temp_in_celsius(results),
            "ThermalOutputPowerSH": hp.thermal_sh_in_kw,
            "ElectricalInputPowerSH": hp.elec_sh_in_kw,
            "TemperatureOutputSH": hp.supply_temp_sh_in_celsius,
            "ElectricalInputPowerHeatingRod": hp.elec_rod_in_kw,
            "DefrostHeatFromCircuitInWatt": hp.defrost_heat_in_kw,
            "DefrostTimeInSeconds": sum_series(results, field_names=("DefrostTimeInSeconds",), units=("s",)),
        }
        if hp.thermal_dhw_in_kw is not None:
            series["ThermalOutputPowerDHW"] = hp.thermal_dhw_in_kw
            series["ElectricalInputPowerDHW"] = hp.elec_dhw_in_kw
            series["TemperatureOutputDHW"] = hp.supply_temp_dhw_in_celsius
        missing = [name for name, column in series.items() if column is None]
        if missing:
            return None, f"The results lack {', '.join(missing)}."
        values = {name: column.to_numpy(dtype=float) for name, column in series.items() if column is not None}
        not_finite = [name for name, column in values.items() if not np.isfinite(column).all()]
        if not_finite:
            raise ValueError(f"The results have values that are not finite in {', '.join(not_finite)}.")

        outdoor_temp_in_celsius = values["TemperatureOutside"]
        nothing = np.zeros(len(results), dtype=float)
        # Defrosting during a hot water charge takes heat out of the space heating circuit: its output is then negative.
        heat_sh_in_kw = np.maximum(values["ThermalOutputPowerSH"], 0.0)
        heat_dhw_in_kw = np.maximum(values.get("ThermalOutputPowerDHW", nothing), 0.0)
        heat_in_kw = heat_sh_in_kw + heat_dhw_in_kw
        rod_in_kw = values["ElectricalInputPowerHeatingRod"]
        rod_per_heat = np.divide(rod_in_kw, heat_in_kw, out=np.zeros_like(heat_in_kw), where=heat_in_kw > 0.0)

        def mode(heat_of_mode_in_kw: np.ndarray, compressor_in_kw: np.ndarray, supply_temp_in_celsius: np.ndarray) -> HeatPumpMode:
            electricity_in_kw = compressor_in_kw + rod_per_heat * heat_of_mode_in_kw
            active = (heat_of_mode_in_kw > cls.ROUNDING_ERROR_IN_KW) & (electricity_in_kw > cls.ROUNDING_ERROR_IN_KW)
            return HeatPumpMode(outdoor_temp_in_celsius[active], heat_of_mode_in_kw[active] / electricity_in_kw[active], supply_temp_in_celsius[active])

        space_heating = mode(heat_sh_in_kw, values["ElectricalInputPowerSH"], values["TemperatureOutputSH"])
        hot_water = mode(heat_dhw_in_kw, values.get("ElectricalInputPowerDHW", nothing), values.get("TemperatureOutputDHW", nothing))
        if space_heating.cop.size + hot_water.cop.size == 0:
            return None, "The heat pump never heats in this run."

        lowest = sum_series(results, field_names=("ThermalPowerAtMinimumLoadSpaceHeatingInWatt",), power_to_kw=True)
        source_pump = sum_series(results, field_names=("ElectricalInputPowerBrinePump",), power_to_kw=True)
        operation = cls(
            outdoor_temp_in_celsius=outdoor_temp_in_celsius,
            heat_in_kw=heat_in_kw,
            rod_in_kw=rod_in_kw,
            is_defrosting=values["DefrostHeatFromCircuitInWatt"] > cls.ROUNDING_ERROR_IN_KW,
            defrost_hours=float(values["DefrostTimeInSeconds"][-1]) / 3600.0,
            space_heating=space_heating,
            hot_water=hot_water,
            lowest_heat_in_kw=None if lowest is None else float(lowest.iloc[-1]),
            has_ground_source=source_pump is not None and bool((source_pump > 0.0).any()),
        )
        return operation, ""


def one_marker_per_cell(x: np.ndarray, y: np.ndarray, color_value: np.ndarray, *, cell_size: Tuple[float, float]) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Put the points of a scatter chart that lie on top of each other together.

    A year of one-minute steps has several hundred thousand points, which take half a minute to draw. Example: with
    cells of 0.1 by 0.02 the points (1.01, 3.001) and (0.99, 2.999) become one at (1.0, 3.0).

    Args:
        x: The horizontal positions.
        y: The vertical positions.
        color_value: The value of each point that gives its colour.
        cell_size: The width and the height of a cell, in the units of ``x`` and ``y``.

    Returns:
        The positions of the cells that have a point, and the mean of the colour value in each.
    """
    cells, cell_of_point = np.unique(np.round(np.column_stack((x / cell_size[0], y / cell_size[1]))), axis=0, return_inverse=True)
    cell_of_point = cell_of_point.reshape(-1)
    points_per_cell = np.bincount(cell_of_point, minlength=len(cells))
    mean_color_value = np.bincount(cell_of_point, weights=color_value, minlength=len(cells)) / points_per_cell
    return cells[:, 0] * cell_size[0], cells[:, 1] * cell_size[1], mean_color_value


def _draw_efficiency(fig: Figure, ax: Axes, operation: HeatPumpOperation) -> None:
    """Draw panel A: the COP over the outdoor temperature, coloured by the temperature of the supplied water."""
    outdoor_temp_in_celsius = operation.outdoor_temp_in_celsius
    supplies = np.concatenate([operation.space_heating.supply_temp_in_celsius, operation.hot_water.supply_temp_in_celsius])
    norm = Normalize(vmin=float(supplies.min()), vmax=float(supplies.max()))
    highest_cop = max(float(mode.cop.max()) for mode in (operation.space_heating, operation.hot_water) if mode.cop.size)
    grid_in_celsius = np.linspace(float(outdoor_temp_in_celsius.min()), float(outdoor_temp_in_celsius.max()), 200)
    markers = None
    for name, mode, marker, size, line_style in (
        ("Space heating", operation.space_heating, "o", 6.0, "-"),
        ("Hot water", operation.hot_water, "^", 16.0, "--"),
    ):
        if mode.cop.size == 0:
            continue
        x, y, color_value = one_marker_per_cell(mode.outdoor_temp_in_celsius, mode.cop, mode.supply_temp_in_celsius, cell_size=(0.1, 0.02))
        markers = ax.scatter(x, y, c=color_value, cmap="plasma", norm=norm, s=size, marker=marker, alpha=0.6, edgecolors="none", label=name, rasterized=True)
        share = mode.median_carnot_share()
        if share is not None and not operation.has_ground_source:
            supply_in_celsius = float(np.median(mode.supply_temp_in_celsius))
            curve = share * mode.carnot_cop(grid_in_celsius, np.full_like(grid_in_celsius, supply_in_celsius))
            ax.plot(grid_in_celsius, curve, ls=line_style, color="#00695c", lw=1.6, label=f"{name}: {share:.0%} of Carnot at {supply_in_celsius:.0f} °C water (medians)")
    if operation.is_defrosting.any():
        defrosting_in_celsius = outdoor_temp_in_celsius[operation.is_defrosting]
        coldest, warmest = float(defrosting_in_celsius.min()), float(defrosting_in_celsius.max())
        label = f"Defrosts at {coldest:.1f} to {warmest:.1f} °C, {operation.defrost_hours:,.1f} h in total"
        ax.axvspan(coldest, warmest, color="#bbdefb", alpha=0.35, lw=0.0, zorder=0, label=label)
    ax.set_ylim(0.0, 1.08 * highest_cop)
    ax.set_ylabel("COP of the step, compressor and backup rod [-]")
    ax.set_title("A. Efficiency")
    if markers is not None:
        fig.colorbar(markers, ax=ax, pad=0.015).set_label("Temperature of the supplied water [°C]")


def _draw_heat_output(fig: Figure, ax: Axes, operation: HeatPumpOperation, context: OverviewChartContext) -> None:
    """Draw panel B: how often which heat output occurs, the backup rod, the building's heat and the machine's limits."""
    heats = operation.heat_in_kw > operation.ROUNDING_ERROR_IN_KW
    density = ax.hexbin(operation.outdoor_temp_in_celsius[heats], operation.heat_in_kw[heats], gridsize=36, cmap="YlGnBu", mincnt=1, bins="log")
    fig.colorbar(density, ax=ax, pad=0.015).set_label("Steps per cell (logarithmic)")
    highest_in_kw = float(operation.heat_in_kw.max())

    rod_runs = operation.rod_in_kw > operation.ROUNDING_ERROR_IN_KW
    if rod_runs.any():
        rod_energy_in_kwh = float(operation.rod_in_kw.sum()) * context.timestep_in_hours
        label = f"Backup rod helps (steps: {int(rod_runs.sum()):,}, {rod_energy_in_kwh:,.1f} kWh)"
        ax.scatter(
            operation.outdoor_temp_in_celsius[rod_runs], operation.heat_in_kw[rod_runs], color="#d50000", marker="X", s=40, label=label, zorder=5, rasterized=True
        )

    building_heat_in_kw = get_building_heat_delivered_in_kw(context.results)
    if building_heat_in_kw is not None:
        by_day = pd.DataFrame({"outdoor": operation.outdoor_temp_in_celsius, "heat": building_heat_in_kw.to_numpy(dtype=float)}, index=context.results.index)
        by_day = by_day.resample("D").mean()
        by_day = by_day[by_day["heat"] > 0.0]
        if len(by_day):
            name = "Heat to the building, mean of a day"
            ax.scatter(by_day["outdoor"], by_day["heat"], color="#ef6c00", s=14, edgecolors="white", linewidths=0.4, label=name, zorder=4)

    rated_in_kw: Optional[float] = context.metadata.get("rated_heating_power_in_kw")
    for limit_in_kw, line_style, name in (
        (rated_in_kw, "--", "Rated heat output at the design point"),
        (operation.lowest_heat_in_kw, ":", "Lowest output without cycling"),
    ):
        if limit_in_kw is not None:
            ax.axhline(limit_in_kw, color="#37474f", ls=line_style, lw=1.3, label=f"{name} ({limit_in_kw:.2f} kW)")
            highest_in_kw = max(highest_in_kw, limit_in_kw)

    ax.set_ylim(0.0, 1.08 * highest_in_kw)
    ax.set_ylabel("Heat output, space heating and hot water [kW]")
    ax.set_title("B. Heat Output")


def draw_operating_map(operation: HeatPumpOperation, context: OverviewChartContext) -> Figure:
    """Draw the two panels side by side.

    Args:
        operation: The heat pump's operation.
        context: The inputs of the chart, for the building's heat and the rated output.

    Returns:
        The figure.
    """
    fig = create_figure((15.0, 7.6))
    efficiency, heat_output = fig.subplots(1, 2, sharex=True)
    fig.suptitle("Heat Pump over the Outdoor Temperature", fontsize=13.0, fontweight="bold")
    _draw_efficiency(fig, efficiency, operation)
    _draw_heat_output(fig, heat_output, operation, context)
    for ax in (efficiency, heat_output):
        ax.set_xlabel("Outdoor temperature [°C]")
        ax.grid(True)
        ax.set_axisbelow(True)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.1), fontsize=8.5, frameon=False)
    return fig


def render_hp_operating_map(context: OverviewChartContext) -> OverviewChartResult:
    """Write the heat pump's operating map, or say why it is left out."""
    operation, reason = HeatPumpOperation.from_results(context.results)
    if operation is None:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    with overview_style():
        fig = draw_operating_map(operation, context)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
