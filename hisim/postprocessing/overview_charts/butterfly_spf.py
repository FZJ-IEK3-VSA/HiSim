"""Monthly electricity balance and performance factor of the heat pump (Chart 06).

- Electricity: where it comes from is drawn upward, where it goes downward, which gives the chart the name butterfly.
  Both sides of a month are equally high. The share above each bar is the self-sufficiency of the month.
- Heat: what the heat generator gives the rooms and the hot water. For a heat pump the lines show the performance factor,
  the heat of the month divided by its electricity. It is no mean of the COP values, so an hour with much heat counts more.

The electricity needs an electricity meter, the heat a heat generator. A house that has only one of the two gets the chart
with one panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict, Final, List, Mapping, Optional, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim.postprocessing.overview_charts.columns import divide_rod_electricity, get_battery_charging_in_kw, get_battery_loss_in_kw, get_house_load_in_kw
from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_MONTHLY,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_grid_export_in_kw,
    get_grid_import_in_kw,
    get_household_elec_in_kw,
    get_hp_series,
    get_thermal_generator_series,
    months_of_run,
    overview_style,
    save_figure,
    sum_series,
)

CHART_ID: Final[str] = "butterfly_spf"
CHART_STEM: Final[str] = "overview_06_monthly_butterfly_spf"


class MonthlySums:
    """Adds up powers by month."""

    #: An energy of a month up to 1 Wh is a rounding error of the simulation.
    ROUNDING_ERROR_IN_KWH: ClassVar[float] = 0.001

    @staticmethod
    def in_kwh(power_in_kw: pd.Series, timestep_in_hours: float) -> np.ndarray:
        """Return the energy of each month of the run.

        Example: 2 kW in every step from January 1 to February 28 give 1488 and 1344 kWh.

        Args:
            power_in_kw: The power of each step, indexed by time.
            timestep_in_hours: The step length in hours.

        Returns:
            The energies in kWh, in the order of :func:`months_of_run`.
        """
        month_of_step, _ = months_of_run(pd.DatetimeIndex(power_in_kw.index))
        return np.asarray(np.bincount(month_of_step, weights=power_in_kw.to_numpy(dtype=float)) * timestep_in_hours, dtype=float)

    @classmethod
    def ratio(cls, part_in_kwh: np.ndarray, whole_in_kwh: np.ndarray) -> np.ndarray:
        """Return the first energy per second one, NaN for a month in which the second is only a rounding error."""
        ratios = np.full(len(whole_in_kwh), np.nan)
        np.divide(part_in_kwh, whole_in_kwh, out=ratios, where=whole_in_kwh > cls.ROUNDING_ERROR_IN_KWH)
        return ratios

    @staticmethod
    def refuse_not_finite(series: Mapping[str, Optional[pd.Series]]) -> None:
        """Refuse powers with a gap, which a sum would hide.

        Args:
            series: The powers by name; None for one the run does not have.

        Raises:
            ValueError: If a value is not finite; the message names the powers.
        """
        not_finite = [name for name, values in series.items() if values is not None and not np.isfinite(values.to_numpy(dtype=float)).all()]
        if not_finite:
            raise ValueError(f"The results have values that are not finite in {', '.join(not_finite)}.")


@dataclass(frozen=True)
class HeatPumpUse:
    """The heat of the heat pump and the electricity it takes for it, in kW by step.

    The two uses are the rooms and the hot water. The electricity of each is the compressor's and the backup rod's, as in
    the seasonal performance factor of the KPIs. The heat for the rooms is net of what defrosting takes back.

    Attributes:
        heat_rooms_in_kw: The heat for the rooms; cooling is not part of it.
        heat_hot_water_in_kw: The heat for the hot water.
        electricity_rooms_in_kw: The electricity for the heat for the rooms.
        electricity_hot_water_in_kw: The electricity for the heat for the hot water.
        electricity_total_in_kw: All electricity of the machine, which includes cooling and the pump of a ground source.
    """

    heat_rooms_in_kw: pd.Series
    heat_hot_water_in_kw: pd.Series
    electricity_rooms_in_kw: pd.Series
    electricity_hot_water_in_kw: pd.Series
    electricity_total_in_kw: pd.Series

    @classmethod
    def from_results(cls, results: pd.DataFrame) -> Tuple[Optional["HeatPumpUse"], str]:
        """Read the heat pump's heat and electricity from the result columns.

        Args:
            results: The result columns of the run.

        Returns:
            The powers and an empty text; None and an empty text without a heat pump; None and the reason if the results
            lack a column of the heat pump.

        Raises:
            ValueError: If a value is not finite.
        """
        hp = get_hp_series(results)
        if hp is None:
            return None, ""
        series = {
            "ThermalOutputPowerSH": hp.thermal_sh_in_kw,
            "ElectricalInputPowerSH": hp.elec_sh_in_kw,
            "ElectricalInputPowerHeatingRod": hp.elec_rod_in_kw,
            "ElectricalInputPowerTotalHeatpump": hp.elec_total_in_kw,
            "ThermalPowerDrawnForCooling": sum_series(results, field_names=("ThermalPowerDrawnForCooling",), power_to_kw=True),
        }
        if hp.thermal_dhw_in_kw is not None:
            series["ThermalOutputPowerDHW"] = hp.thermal_dhw_in_kw
            series["ElectricalInputPowerDHW"] = hp.elec_dhw_in_kw
        missing = [name for name, column in series.items() if column is None]
        if missing:
            return None, f"The results lack {', '.join(missing)}."
        MonthlySums.refuse_not_finite(series)
        values = {name: column for name, column in series.items() if column is not None}

        nothing = pd.Series(0.0, index=results.index)
        heat_rooms = values["ThermalOutputPowerSH"].where(values["ThermalPowerDrawnForCooling"] <= 0.0, 0.0)
        heat_hot_water = values.get("ThermalOutputPowerDHW", nothing)
        rod_rooms, rod_hot_water = divide_rod_electricity(values["ElectricalInputPowerHeatingRod"].to_numpy(), heat_rooms.to_numpy(), heat_hot_water.to_numpy())
        use = cls(
            heat_rooms_in_kw=heat_rooms,
            heat_hot_water_in_kw=heat_hot_water,
            electricity_rooms_in_kw=values["ElectricalInputPowerSH"] + rod_rooms,
            electricity_hot_water_in_kw=values.get("ElectricalInputPowerDHW", nothing) + rod_hot_water,
            electricity_total_in_kw=values["ElectricalInputPowerTotalHeatpump"],
        )
        return use, ""


@dataclass(frozen=True)
class MonthlyElectricity:
    """The electricity balance of the house by month, in kWh.

    Attributes:
        sources_in_kwh: Where the electricity comes from, by name.
        uses_in_kwh: Where it goes, by name. In every month the sum is that of the sources.
        self_sufficiency_in_percent: The share of the consumption that is not bought, by month; NaN without a consumption.
        self_sufficiency_of_run_in_percent: The same for the whole run.
    """

    #: The share of the load by which the devices may exceed it, since both are sums of many numbers.
    TOLERANCE: ClassVar[float] = 0.001

    sources_in_kwh: Dict[str, np.ndarray]
    uses_in_kwh: Dict[str, np.ndarray]
    self_sufficiency_in_percent: np.ndarray
    self_sufficiency_of_run_in_percent: float

    @classmethod
    def from_results(cls, results: pd.DataFrame, timestep_in_hours: float, heat_pump: Optional[HeatPumpUse]) -> Optional["MonthlyElectricity"]:
        """Read the balance of the electricity meter and divide it by devices.

        The meter counts the battery on both sides, its discharging as a source and its charging as a use. The
        self-sufficiency compares the import with what the devices use and the battery loses, as the KPI does. Example: a
        house that uses 390 kWh, loses 10 kWh in the battery and buys 100 kWh is self-sufficient to 75 %, whatever it
        exports. What neither the household nor the heat pump uses is shown as other devices.

        Args:
            results: The result columns of the run.
            timestep_in_hours: The step length in hours.
            heat_pump: The heat pump's powers, or None without one.

        Returns:
            The balance, or None without an electricity meter.

        Raises:
            ValueError: If a value is not finite, or if the devices use more than the meter counts.
        """
        discharging = sum_series(results, field_names=("DischargingPower",), load_types=("Electricity",), power_to_kw=True)
        series = {
            "import": get_grid_import_in_kw(results, timestep_in_hours),
            "export": get_grid_export_in_kw(results, timestep_in_hours),
            "production": sum_series(results, field_names=("ElectricityProductionInWatt",), power_to_kw=True),
            "load": get_house_load_in_kw(results),
            "household": get_household_elec_in_kw(results),
            "charging": get_battery_charging_in_kw(results),
            # The battery publishes its discharging as a negative power.
            "discharging": None if discharging is None else -discharging,
            "battery loss": get_battery_loss_in_kw(results, timestep_in_hours),
        }
        if any(series[name] is None for name in ("import", "export", "production", "load")):
            return None
        MonthlySums.refuse_not_finite(series)
        nothing = np.zeros(len(months_of_run(pd.DatetimeIndex(results.index))[1]))
        kwh = {name: nothing if power is None else MonthlySums.in_kwh(power, timestep_in_hours) for name, power in series.items()}
        rooms, hot_water, heat_pump_total = nothing, nothing, nothing
        if heat_pump is not None:
            rooms = MonthlySums.in_kwh(heat_pump.electricity_rooms_in_kw, timestep_in_hours)
            hot_water = MonthlySums.in_kwh(heat_pump.electricity_hot_water_in_kw, timestep_in_hours)
            heat_pump_total = MonthlySums.in_kwh(heat_pump.electricity_total_in_kw, timestep_in_hours)
        others = kwh["load"] - kwh["household"] - heat_pump_total
        if (others < -cls.TOLERANCE * kwh["load"] - MonthlySums.ROUNDING_ERROR_IN_KWH).any():
            raise ValueError(f"The household and the heat pump use up to {-others.min():.3f} kWh a month more than the electricity meter counts.")
        consumption = kwh["load"] + kwh["battery loss"]
        run = MonthlySums.ratio(kwh["import"].sum(keepdims=True), consumption.sum(keepdims=True))
        return cls(
            sources_in_kwh={
                "PV and other generation": kwh["production"] - kwh["discharging"],
                "Battery, discharging": kwh["discharging"],
                "Import from the grid": kwh["import"],
            },
            uses_in_kwh={
                "Household": kwh["household"],
                "Heat pump, rooms": rooms,
                "Heat pump, hot water": hot_water,
                "Heat pump, cooling and source pump": heat_pump_total - rooms - hot_water,
                "Other devices": others,
                "Battery, charging": kwh["charging"],
                "Export to the grid": kwh["export"],
            },
            self_sufficiency_in_percent=100.0 * (1.0 - MonthlySums.ratio(kwh["import"], consumption)),
            self_sufficiency_of_run_in_percent=float(100.0 * (1.0 - run[0])),
        )


@dataclass(frozen=True)
class MonthlyHeat:
    """The heat of the heat generator by month.

    Attributes:
        generator_label: The name of the generator.
        heat_in_kwh: The heat by what it is for, in kWh.
        performance_factors: For a heat pump the heat per electricity by what it is for, NaN in a month without it.
    """

    generator_label: str
    heat_in_kwh: Dict[str, np.ndarray]
    performance_factors: Dict[str, np.ndarray]

    @classmethod
    def from_results(cls, results: pd.DataFrame, timestep_in_hours: float, heat_pump: Optional[HeatPumpUse]) -> Optional["MonthlyHeat"]:
        """Read the heat of the heat pump or, without one, of the other heat generators.

        Args:
            results: The result columns of the run.
            timestep_in_hours: The step length in hours.
            heat_pump: The heat pump's powers, or None without one.

        Returns:
            The heat, or None without a heat generator.

        Raises:
            ValueError: If a value is not finite.
        """
        generator = get_thermal_generator_series(results)
        if generator is None:
            return None
        if heat_pump is not None:
            rooms, hot_water = (MonthlySums.in_kwh(heat, timestep_in_hours) for heat in (heat_pump.heat_rooms_in_kw, heat_pump.heat_hot_water_in_kw))
            for_rooms, for_hot_water = (
                MonthlySums.in_kwh(electricity, timestep_in_hours) for electricity in (heat_pump.electricity_rooms_in_kw, heat_pump.electricity_hot_water_in_kw)
            )
            return cls(
                generator_label=generator.label,
                heat_in_kwh={"Rooms": rooms, "Hot water": hot_water},
                performance_factors={
                    "Rooms": MonthlySums.ratio(rooms, for_rooms),
                    "Hot water": MonthlySums.ratio(hot_water, for_hot_water),
                    "Both": MonthlySums.ratio(rooms + hot_water, for_rooms + for_hot_water),
                },
            )
        series = {"Rooms": generator.thermal_sh_in_kw, "Hot water": generator.thermal_dhw_in_kw, "total": generator.thermal_total_in_kw}
        MonthlySums.refuse_not_finite(series)
        heat = {name: MonthlySums.in_kwh(power, timestep_in_hours) for name, power in series.items() if power is not None}
        # What a generator publishes only as a total, without telling what the heat is for.
        heat["Not divided"] = heat.pop("total") - sum(heat[name] for name in ("Rooms", "Hot water") if name in heat)
        return cls(generator_label=generator.label, heat_in_kwh=heat, performance_factors={})


class ButterflyStyle:
    """The colours and sizes of the chart."""

    #: The colours of the bars.
    COLORS: ClassVar[Mapping[str, str]] = {
        "PV and other generation": "#f9a825",
        "Battery, discharging": "#8e24aa",
        "Import from the grid": "#1565c0",
        "Household": "#546e7a",
        "Heat pump, rooms": "#ef6c00",
        "Heat pump, hot water": "#b71c1c",
        "Heat pump, cooling and source pump": "#4dd0e1",
        "Other devices": "#b0bec5",
        "Battery, charging": "#8e24aa",
        "Export to the grid": "#2e7d32",
        "Rooms": "#ffb74d",
        "Hot water": "#ef9a9a",
        "Not divided": "#ffb74d",
    }
    #: The colour and the marker of the performance factors.
    LINES: ClassVar[Mapping[str, Tuple[str, str]]] = {"Rooms": ("#e65100", "o"), "Hot water": ("#b71c1c", "s"), "Both": ("#263238", "^")}
    BAR_WIDTH: ClassVar[float] = 0.62


def _stack_bars(ax: Axes, energies_in_kwh: Mapping[str, np.ndarray], *, downward: bool = False) -> np.ndarray:
    """Draw energies on top of each other, or below each other, without those that are 0 in every month; return the height of the stack."""
    height = np.zeros(len(next(iter(energies_in_kwh.values()))))
    for name, in_kwh in energies_in_kwh.items():
        if (np.abs(in_kwh) <= MonthlySums.ROUNDING_ERROR_IN_KWH).all():
            continue
        sign = -1.0 if downward else 1.0
        ax.bar(np.arange(len(in_kwh)), sign * in_kwh, ButterflyStyle.BAR_WIDTH, bottom=sign * height, color=ButterflyStyle.COLORS[name], label=name)
        height = height + in_kwh
    return height


def _draw_electricity(ax: Axes, electricity: MonthlyElectricity) -> None:
    """Draw the balance with the self-sufficiency of each month above its bar."""
    height = _stack_bars(ax, electricity.sources_in_kwh)
    _stack_bars(ax, electricity.uses_in_kwh, downward=True)
    for month, share_in_percent in enumerate(electricity.self_sufficiency_in_percent):
        if np.isfinite(share_in_percent):
            ax.annotate(f"{share_in_percent:.0f} %", (month, height[month]), xytext=(0, 3), textcoords="offset points", ha="center", va="bottom", fontsize=9.0)
    ax.margins(y=0.08)
    ax.axhline(0.0, color="#212121", lw=1.0)
    ax.set_ylabel("Electricity [kWh per month]\nsources above 0, uses below 0")
    of_run = electricity.self_sufficiency_of_run_in_percent
    ax.set_title("Electricity balance" + (f", above the bars the self-sufficiency ({of_run:.1f} % over the run)" if np.isfinite(of_run) else ""))


def _draw_heat(ax: Axes, heat: MonthlyHeat) -> List[Axes]:
    """Draw the heat and, for a heat pump, the performance factors on an axis of their own; return the axes with a legend."""
    _stack_bars(ax, heat.heat_in_kwh)
    ax.axhline(0.0, color="#212121", lw=1.0)
    ax.set_ylabel("Heat [kWh per month]")
    ax.set_title(f"Heat of the {heat.generator_label.lower()}")
    if not any(np.isfinite(factors).any() for factors in heat.performance_factors.values()):
        return [ax]
    ax.set_title(f"Heat of the {heat.generator_label.lower()} and its performance factor (heat per electricity of the compressor and the backup rod)")
    right = ax.twinx()
    for name, factors in heat.performance_factors.items():
        if np.isfinite(factors).any():
            color, marker = ButterflyStyle.LINES[name]
            right.plot(np.arange(len(factors)), factors, color=color, marker=marker, mec="white", ms=7.0, lw=1.8, label=f"Performance factor, {name.lower()}")
    right.set_ylim(bottom=min(0.0, right.dataLim.y0))
    right.set_ylabel("Performance factor [-]")
    return [ax, right]


def draw_butterfly_spf(months: List[str], electricity: Optional[MonthlyElectricity], heat: Optional[MonthlyHeat]) -> Figure:
    """Draw the panels the run has values for, one below the other.

    Args:
        months: The names of the months.
        electricity: The electricity balance, or None.
        heat: The heat, or None if there is an electricity balance.

    Returns:
        The figure.
    """
    n_panels = int(electricity is not None) + int(heat is not None)
    fig = create_figure((14.5, 4.6 * n_panels))
    fig.suptitle("Monthly Electricity Balance and Heat", fontsize=13.0, fontweight="bold")
    panels = fig.subplots(n_panels, 1, squeeze=False)[:, 0]
    axes_with_legend = []
    if electricity is not None:
        _draw_electricity(panels[0], electricity)
        axes_with_legend.append([panels[0]])
    if heat is not None:
        axes_with_legend.append(_draw_heat(panels[-1], heat))
    for ax, sources in zip(panels, axes_with_legend, strict=True):
        ax.set_xticks(np.arange(len(months)), months)
        ax.grid(True, axis="y")
        ax.set_axisbelow(True)
        entries = [source.get_legend_handles_labels() for source in sources]
        handles, labels = [handle for handles, _ in entries for handle in handles], [label for _, labels in entries for label in labels]
        if handles:
            ax.legend(handles, labels, loc="upper left", bbox_to_anchor=(1.05, 1.0), borderaxespad=0.0, fontsize=8.5)
    return fig


def render_butterfly_spf(context: OverviewChartContext) -> OverviewChartResult:
    """Write the monthly electricity balance and heat, or say why they are left out."""
    if context.number_of_days < MIN_DAYS_FOR_MONTHLY:
        reason = f"Requires at least {MIN_DAYS_FOR_MONTHLY} days (got {context.number_of_days:.1f})."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    heat_pump, reason = HeatPumpUse.from_results(context.results)
    if reason:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    electricity = MonthlyElectricity.from_results(context.results, context.timestep_in_hours, heat_pump)
    heat = MonthlyHeat.from_results(context.results, context.timestep_in_hours, heat_pump)
    if electricity is None and heat is None:
        reason = "The run has neither an electricity meter nor a heat generator."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    _, months = months_of_run(pd.DatetimeIndex(context.results.index))
    with overview_style():
        fig = draw_butterfly_spf(months, electricity, heat)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
