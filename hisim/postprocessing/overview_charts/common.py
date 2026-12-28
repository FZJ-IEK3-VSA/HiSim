"""Shared styling, context dataclasses, and figure I/O helpers for system overview charts.

All module-level configuration objects are immutable so the package introduces zero
process-wide mutable state (verified by ``tests/test_calculation_state.py``). Styling is
always applied via :func:`overview_style` using :func:`matplotlib.rc_context` without
mutating global ``plt.rcParams``.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Dict, Final, Iterator, List, Mapping, Optional, Sequence, Tuple, cast

import matplotlib
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from hisim import log
from hisim.contracts.chartbase import SavedChartResolution
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.run_record import ComponentRunRecord
from hisim.loadtypes import StatisticRole
from hisim.postprocessing.overview_charts.columns import (
    HeatPumpSeries,
    ParsedColumn,
    ThermalGeneratorSeries,
    convert_energy_to_kwh,
    convert_power_to_kw,
    find_columns,
    first_series,
    get_battery_soc_in_percent,
    get_building_heat_delivered_in_kw,
    get_dhw_draw_in_liter,
    get_dhw_tank_temp_in_celsius,
    get_dhw_unmet_in_wh,
    get_emitter_inlet_temp_in_celsius,
    get_emitter_mass_flow_in_kg_per_second,
    get_emitter_return_temp_in_celsius,
    get_ems_temp_shift_in_kelvin,
    get_grid_export_in_kw,
    get_grid_import_in_kw,
    get_heating_season,
    get_household_elec_in_kw,
    get_hp_series,
    get_indoor_air_temp_in_celsius,
    get_outdoor_temp_in_celsius,
    get_pv_output_in_kw,
    get_signed_net_grid_in_kw,
    get_thermal_generator_series,
    parse_column_name,
    sum_series,
)
from hisim.simulation_day import SimulationDay

__all__ = [
    "CarpetGrid",
    "DEFAULT_DPI",
    "DEFAULT_FORMATS",
    "HeatPumpSeries",
    "MIN_DAYS_FOR_CALENDAR",
    "MIN_DAYS_FOR_CARPET",
    "MIN_DAYS_FOR_MONTHLY",
    "MONTH_NAMES",
    "OVERVIEW_RC_PARAMS",
    "OVERVIEW_SUBDIR",
    "OverviewChartContext",
    "OverviewChartResult",
    "OverviewPackResult",
    "ParsedColumn",
    "ThermalGeneratorSeries",
    "add_legend_beside",
    "convert_energy_to_kwh",
    "convert_power_to_kw",
    "create_figure",
    "design_supply_temp_in_celsius",
    "find_columns",
    "first_series",
    "get_battery_soc_in_percent",
    "get_building_heat_delivered_in_kw",
    "get_dhw_draw_in_liter",
    "get_dhw_tank_temp_in_celsius",
    "get_dhw_unmet_in_wh",
    "get_emitter_inlet_temp_in_celsius",
    "get_emitter_mass_flow_in_kg_per_second",
    "get_emitter_return_temp_in_celsius",
    "get_ems_temp_shift_in_kelvin",
    "get_grid_export_in_kw",
    "get_grid_import_in_kw",
    "get_heating_season",
    "get_household_elec_in_kw",
    "get_hp_series",
    "get_indoor_air_temp_in_celsius",
    "get_outdoor_temp_in_celsius",
    "get_pv_output_in_kw",
    "get_signed_net_grid_in_kw",
    "get_thermal_generator_series",
    "humanize_component_name",
    "load_lifecycle_jsons",
    "months_of_run",
    "overview_style",
    "parse_column_name",
    "rated_heat_pump_power_in_kw",
    "reshape_to_carpet",
    "save_figure",
    "sum_series",
]

MONTH_NAMES: Final[Tuple[str, ...]] = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
DEFAULT_DPI: Final[int] = SavedChartResolution.DPI
DEFAULT_FORMATS: Final[Tuple[str, ...]] = ("png",)
OVERVIEW_SUBDIR: Final[str] = "overview_charts"
MIN_DAYS_FOR_CARPET: Final[int] = 28
MIN_DAYS_FOR_CALENDAR: Final[int] = 28
MIN_DAYS_FOR_MONTHLY: Final[int] = 28

OVERVIEW_RC_PARAMS: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "font.family": "DejaVu Sans",
        "font.size": 9.5,
        "axes.titlesize": 11.0,
        "axes.titleweight": "bold",
        "axes.labelsize": 9.5,
        "axes.edgecolor": "#cccccc",
        "axes.linewidth": 0.8,
        "grid.color": "#e6e6e6",
        "grid.linewidth": 0.6,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "savefig.dpi": DEFAULT_DPI,
    }
)

_EMPTY_MAPPING: Final[Mapping[str, Any]] = MappingProxyType({})


@dataclass(frozen=True)
class OverviewChartResult:
    """Outcome of rendering one overview chart: either the written files or the reason why there are none."""

    chart_id: str
    stem: str
    paths: Tuple[Path, ...] = ()
    skipped_reason: Optional[str] = None

    def __post_init__(self) -> None:
        """Refuse a result with both files and a reason, or with neither.

        Raises:
            ValueError: If the two do not exclude each other.
        """
        if bool(self.paths) == bool(self.skipped_reason):
            raise ValueError(f"The chart {self.chart_id!r} needs either files or a reason why it has none, got {self.paths} and {self.skipped_reason!r}.")

    @property
    def rendered(self) -> bool:
        """Return True when at least one output file was written."""
        return bool(self.paths)


@dataclass(frozen=True)
class OverviewPackResult:
    """Aggregated outcome of running the system overview chart pack."""

    output_dir: Path
    results: Tuple[OverviewChartResult, ...]


@dataclass(frozen=True)
class OverviewChartContext:
    """Inputs shared by all overview chart generators, which only read them.

    Attributes:
        results: The result columns, with one row per step at regular times; empty for a chart that reads only costs.
        output_dir: The directory the charts are written to.
        formats: The file formats without a dot, for example ``("png", "pdf")``.
        dpi: The resolution of the charts in dots per inch.
        lifecycle_costs: The content of ``lifecycle_costs.json``, or None.
        component_costs: The content of ``component_costs.json``, or None.
        metadata: Values of the run that no result column holds, by name; ``design_supply_temp_in_celsius`` is the
            design supply temperature of the emitters, ``rated_heating_power_in_kw`` the rated heat output of the heat
            pumps. A name is absent where the run does not tell the value.
    """

    results: pd.DataFrame
    output_dir: Path
    formats: Tuple[str, ...] = DEFAULT_FORMATS
    dpi: int = DEFAULT_DPI
    lifecycle_costs: Optional[Mapping[str, Any]] = None
    component_costs: Optional[Mapping[str, Any]] = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAPPING)

    def __post_init__(self) -> None:
        """Refuse results without regular times, formats Matplotlib cannot write and values that are no numbers.

        Raises:
            TypeError: If the results have rows but no ``DatetimeIndex``.
            ValueError: If the steps differ in length, do not go forward or do not divide a day, if a format is unknown or
                none is named, if the resolution is not above 0, or if a value of ``metadata`` is not a finite number.
        """
        unknown = [name for name in self.formats if name not in FigureCanvasAgg.get_supported_filetypes()]
        if unknown or not self.formats:
            raise ValueError(f"The overview charts need at least one format Matplotlib can write, got {self.formats}.")
        if not self.dpi > 0:
            raise ValueError(f"The overview charts need a resolution above 0 dots per inch, got {self.dpi}.")
        no_numbers = {name: value for name, value in self.metadata.items() if not (isinstance(value, (int, float)) and math.isfinite(value))}
        if no_numbers:
            raise ValueError(f"The overview charts need finite numbers as values of the run, got {no_numbers}.")
        if len(self.results) == 0:
            return
        if not isinstance(self.results.index, pd.DatetimeIndex):
            raise TypeError(f"The overview charts need results over time, got a {type(self.results.index).__name__} as index.")
        steps = np.diff(self.results.index.to_numpy())
        if steps.size and (steps[0] <= np.timedelta64(0, "ns") or (steps != steps[0]).any()):
            raise ValueError("The overview charts need results at regular times, but the steps of the index differ or do not go forward.")
        SimulationDay.timesteps_per_day(self.timestep_in_seconds)

    @property
    def timestep_in_seconds(self) -> float:
        """Return the step length in seconds, the distance of the first two rows.

        A run covers whole days, so the only step of a run with one row is a day long.

        Raises:
            ValueError: If the results have no rows.
        """
        if len(self.results) == 0:
            raise ValueError(f"The step length cannot be read from results with {len(self.results)} rows.")
        if len(self.results) == 1:
            return float(SimulationDay.SECONDS_PER_DAY)
        return float((self.results.index[1] - self.results.index[0]).total_seconds())

    @property
    def timestep_in_hours(self) -> float:
        """Return the simulation step length in hours."""
        return self.timestep_in_seconds / 3600.0

    @property
    def steps_per_day(self) -> int:
        """Return the number of steps per day."""
        return SimulationDay.timesteps_per_day(self.timestep_in_seconds)

    @property
    def number_of_days(self) -> float:
        """Return the total simulated duration in days."""
        if len(self.results) == 0:
            return 0.0
        return len(self.results) * self.timestep_in_seconds / SimulationDay.SECONDS_PER_DAY


@dataclass(frozen=True)
class CarpetGrid:
    """2D (time-of-day x day) matrix plus calendar tick locations for carpet plots.

    Only :func:`reshape_to_carpet` makes one, so the matrix has ``steps_per_day`` rows and a column for each of
    ``day_dates``, and the three tuples have one entry for each month.
    """

    matrix: np.ndarray
    day_dates: pd.DatetimeIndex
    month_starts: Tuple[int, ...]
    month_midpoints: Tuple[float, ...]
    month_labels: Tuple[str, ...]
    steps_per_day: int


@contextlib.contextmanager
def overview_style() -> Iterator[None]:
    """Apply publication-quality overview Matplotlib styling inside a local context manager."""
    with matplotlib.rc_context(cast(Any, dict(OVERVIEW_RC_PARAMS))):
        yield


def create_figure(figsize: Tuple[float, float], *, constrained_layout: bool = True) -> Figure:
    """Create a headless Matplotlib Figure backed by ``FigureCanvasAgg``."""
    fig = Figure(figsize=figsize, layout="constrained" if constrained_layout else None)
    FigureCanvasAgg(fig)
    return fig


def add_legend_beside(ax: Axes, sources: Sequence[Axes]) -> None:
    """Put one legend to the right of a panel that names what is labelled on several axes, such as the two of a twin axis.

    Args:
        ax: The axes of the panel that get the legend.
        sources: The axes whose labels it names, in this order; without any label there is no legend.
    """
    entries = [source.get_legend_handles_labels() for source in sources]
    handles = [handle for of_source, _ in entries for handle in of_source]
    labels = [label for _, of_source in entries for label in of_source]
    if handles:
        ax.legend(handles, labels, loc="upper left", bbox_to_anchor=(1.05, 1.0), borderaxespad=0.0, fontsize=8.5)


def save_figure(
    fig: Figure,
    output_dir: Path,
    stem: str,
    *,
    formats: Sequence[str] = DEFAULT_FORMATS,
    dpi: int = DEFAULT_DPI,
) -> Tuple[Path, ...]:
    """Save a Matplotlib figure in each requested format and release its canvas memory.

    If one format fails, the files of the chart are removed again, so that no part of a failed chart is left.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    try:
        for fmt in formats:
            target = output_dir / f"{stem}.{fmt}"
            written.append(target)
            fig.savefig(target, dpi=dpi, bbox_inches="tight", format=fmt)
    except Exception:
        for target in written:
            target.unlink(missing_ok=True)
        raise
    finally:
        fig.clear()
    return tuple(written)


def reshape_to_carpet(series: pd.Series, steps_per_day: int) -> Optional[CarpetGrid]:
    """Reshape a series into a carpet: one column per day, one row per step of the day, midnight at the bottom.

    Args:
        series: The values, indexed by time.
        steps_per_day: The number of steps per day.

    Returns:
        The carpet, or None if the series is not made of whole days of equal steps that begin at midnight.

    Raises:
        ValueError: If a day has no step.
    """
    if steps_per_day < 1:
        raise ValueError(f"A carpet needs at least one step per day, got {steps_per_day}.")
    if not isinstance(series.index, pd.DatetimeIndex) or len(series) == 0 or len(series) % steps_per_day != 0:
        return None
    first = series.index[0].normalize()
    if not series.index.equals(pd.date_range(first, periods=len(series), freq=pd.Timedelta(days=1) / steps_per_day)):
        return None
    n_days = len(series) // steps_per_day
    matrix = series.to_numpy(dtype=float).reshape(n_days, steps_per_day).T
    day_dates = series.index[::steps_per_day]

    month_starts_list: List[int] = [0]
    for day_idx in range(1, n_days):
        if day_dates[day_idx].month != day_dates[day_idx - 1].month:
            month_starts_list.append(day_idx)
    boundaries = month_starts_list + [n_days]
    midpoints = tuple((start + end) / 2.0 - 0.5 for start, end in zip(boundaries, boundaries[1:], strict=False))
    labels = tuple(MONTH_NAMES[day_dates[start].month - 1] for start in month_starts_list)
    return CarpetGrid(
        matrix=matrix,
        day_dates=day_dates,
        month_starts=tuple(month_starts_list),
        month_midpoints=midpoints,
        month_labels=labels,
        steps_per_day=steps_per_day,
    )


def months_of_run(times: pd.DatetimeIndex) -> Tuple[np.ndarray, List[str]]:
    """Return which month of the run each step is in, and the names of the months.

    Args:
        times: The time of each step, in order and without a missing month.

    Returns:
        For each step the number of its month, from 0 for the first one, and the names in the same order. A name has the
        year if the run touches more than one: a run from December 2021 to January 2022 gives "Dec 2021" and "Jan 2022".
    """
    months_since_year_0 = times.year.to_numpy() * 12 + times.month.to_numpy() - 1
    first, last = int(months_since_year_0[0]), int(months_since_year_0[-1])
    several_years = first // 12 != last // 12
    names = [f"{MONTH_NAMES[month % 12]} {month // 12}" if several_years else MONTH_NAMES[month % 12] for month in range(first, last + 1)]
    return months_since_year_0 - first, names


def design_supply_temp_in_celsius(components: Sequence[ComponentRunRecord]) -> Optional[float]:
    """Return the design supply temperature of the emitters, as their loops declare it.

    Args:
        components: The components of the run.

    Returns:
        The temperature in °C, for example 35.0 for a floor heating; None if no loop declares one or if they differ,
        since a chart draws one limit.
    """
    limits = {
        port_set.loop.design_supply_temperature_in_celsius
        for component in components
        for port_set in component.port_sets + component.balance_port_sets
        if port_set.loop.design_supply_temperature_in_celsius is not None
    }
    if len(limits) > 1:
        log.warning(f"Overview charts: the emitters have different design supply temperatures, {sorted(limits)} °C, so none is drawn.")
    return limits.pop() if len(limits) == 1 else None


def rated_heat_pump_power_in_kw(components: Sequence[ComponentRunRecord]) -> Optional[float]:
    """Return the rated heat output of the heat pumps whose output :func:`get_hp_series` returns, summed like it.

    Args:
        components: The components of the run.

    Returns:
        The power in kW, for example 8.2; None if the run has no such heat pump.
    """
    ratings_in_watt = [
        output.statistic.rated_in_watt
        for component in components
        if any(output.field_name == "ThermalOutputPowerSH" for output in component.outputs)
        for output in component.outputs
        if output.statistic is not None and output.statistic.role == StatisticRole.THERMAL_OUTPUT_POWER and output.statistic.rated_in_watt is not None
    ]
    return sum(ratings_in_watt) / 1000.0 if ratings_in_watt else None


class ComponentLabels:
    """The names the overview charts show for components."""

    #: By KPI tag, where the tag itself is too long for a chart.
    BY_KPI_TAG: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            KpiTagEnumClass.HEATPUMP_SPACE_HEATING_AND_DOMESTIC_HOT_WATER.value: "Heat Pump",
            KpiTagEnumClass.STORAGE_HOT_WATER_SPACE_HEATING.value: "Space Heating Buffer",
            KpiTagEnumClass.STORAGE_DOMESTIC_HOT_WATER.value: "DHW Tank",
            KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM.value: "Heat Distribution",
        }
    )
    #: By asset class, or by the last part of a component's name, in lower case.
    BY_CLASS_OR_NAME: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "pv": "PV System",
            "pvsystem": "PV System",
            "heatpump": "Heat Pump",
            "buffer": "Space Heating Buffer",
            "spaceheatingstorage": "Space Heating Buffer",
            "dhwstorage": "DHW Tank",
            "domestichotwaterstorage": "DHW Tank",
            "heatdistributionsystem": "Heat Distribution",
            "floorheating": "Floor Heating",
            "radiator": "Radiators",
            "electricitymeter": "Electricity Meter",
            "battery": "Battery Storage",
            "ems": "Energy Management System",
            "energymanagementsystem": "Energy Management System",
            "gasheater": "Gas Boiler",
            "gasboiler": "Gas Boiler",
            "districtheating": "District Heating",
            "solarthermal": "Solar Thermal",
            "chp": "CHP Unit",
        }
    )


def humanize_component_name(raw_name: str, entry: Optional[Mapping[str, Any]] = None) -> str:
    """Convert raw HiSim component identifiers into concise publication-ready display labels."""
    if entry is not None:
        kpi_tag = entry.get("kpi_tag")
        if isinstance(kpi_tag, str) and kpi_tag.strip():
            return ComponentLabels.BY_KPI_TAG.get(kpi_tag.strip(), kpi_tag.strip())
        asset_class = entry.get("asset_class")
        if isinstance(asset_class, str) and asset_class.strip():
            mapped = ComponentLabels.BY_CLASS_OR_NAME.get(asset_class.strip().lower())
            if mapped:
                return mapped
    tail = raw_name.rsplit("-", maxsplit=1)[-1]
    mapped_tail = ComponentLabels.BY_CLASS_OR_NAME.get(tail.lower())
    if mapped_tail:
        return mapped_tail
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tail).replace("_", " ").strip()
    return spaced or raw_name


def load_lifecycle_jsons(results_dir: Path) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Load ``lifecycle_costs.json`` and ``component_costs.json`` from *results_dir*, None for a file that is absent.

    Raises:
        json.JSONDecodeError: If a file is there but is not JSON: the cost engine wrote it broken.
        ValueError: If a file holds something else than one JSON object.
    """

    def load(name: str) -> Optional[Dict[str, Any]]:
        path = results_dir / name
        if not path.is_file():
            return None
        content = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(content, dict):
            raise ValueError(f"The file {path} has to hold one JSON object, but holds a {type(content).__name__}.")
        return content

    return load("lifecycle_costs.json"), load("component_costs.json")
