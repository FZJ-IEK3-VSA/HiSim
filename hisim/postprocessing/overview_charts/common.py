"""Shared styling, context dataclasses, and figure I/O helpers for system overview charts.

All module-level configuration objects are immutable so the package introduces zero
process-wide mutable state (verified by ``tests/test_calculation_state.py``). Styling is
always applied via :func:`overview_style` using :func:`matplotlib.rc_context` without
mutating global ``plt.rcParams``.
"""

from __future__ import annotations

import contextlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, Final, Iterator, List, Mapping, Optional, Sequence, Tuple, cast

import matplotlib
import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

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
    get_daily_net_grid_in_kwh,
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
    "convert_energy_to_kwh",
    "convert_power_to_kw",
    "create_figure",
    "ensure_datetime_index",
    "find_columns",
    "first_series",
    "get_battery_soc_in_percent",
    "get_building_heat_delivered_in_kw",
    "get_daily_net_grid_in_kwh",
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
    "overview_style",
    "parse_column_name",
    "reshape_to_carpet",
    "save_figure",
    "sum_series",
]

MONTH_NAMES: Final[Tuple[str, ...]] = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
DEFAULT_DPI: Final[int] = 150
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

_HUMAN_LABEL_MAP: Final[Mapping[str, str]] = MappingProxyType(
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


@dataclass(frozen=True)
class OverviewChartResult:
    """Outcome of rendering one overview chart."""

    chart_id: str
    stem: str
    paths: Tuple[Path, ...] = ()
    skipped_reason: Optional[str] = None

    @property
    def rendered(self) -> bool:
        """Return True when at least one output file was written."""
        return bool(self.paths) and self.skipped_reason is None


@dataclass(frozen=True)
class OverviewPackResult:
    """Aggregated outcome of running the system overview chart pack."""

    output_dir: Path
    results: Tuple[OverviewChartResult, ...]

    @property
    def rendered_paths(self) -> Tuple[Path, ...]:
        """Return every written chart path across all rendered figures."""
        return tuple(path for item in self.results for path in item.paths)

    @property
    def skipped(self) -> Tuple[OverviewChartResult, ...]:
        """Return all skipped chart outcomes."""
        return tuple(item for item in self.results if not item.rendered)


@dataclass(frozen=True)
class OverviewChartContext:
    """Immutable inputs shared by all overview chart generators."""

    results: pd.DataFrame
    output_dir: Path
    formats: Tuple[str, ...] = DEFAULT_FORMATS
    dpi: int = DEFAULT_DPI
    lifecycle_costs: Optional[Mapping[str, Any]] = None
    component_costs: Optional[Mapping[str, Any]] = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAPPING)

    @property
    def timestep_in_seconds(self) -> float:
        """Return the simulation step length in seconds inferred from the index or metadata."""
        meta_step = self.metadata.get("seconds_per_timestep")
        if isinstance(meta_step, (int, float)) and meta_step > 0:
            return float(meta_step)
        if isinstance(self.results.index, pd.DatetimeIndex) and len(self.results.index) >= 2:
            delta_s = float((self.results.index[1] - self.results.index[0]).total_seconds())
            if delta_s > 0:
                return delta_s
        return 900.0

    @property
    def timestep_in_hours(self) -> float:
        """Return the simulation step length in hours."""
        return self.timestep_in_seconds / 3600.0

    @property
    def steps_per_day(self) -> int:
        """Return the integer number of simulation steps per 24-hour day."""
        return max(1, int(round(86400.0 / self.timestep_in_seconds)))

    @property
    def number_of_days(self) -> float:
        """Return the total simulated duration in days."""
        if len(self.results) == 0:
            return 0.0
        return float(len(self.results)) / float(self.steps_per_day)


@dataclass(frozen=True)
class CarpetGrid:
    """2D (time-of-day x day) matrix plus calendar tick locations for carpet plots."""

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


def save_figure(
    fig: Figure,
    output_dir: Path,
    stem: str,
    *,
    formats: Sequence[str] = DEFAULT_FORMATS,
    dpi: int = DEFAULT_DPI,
) -> Tuple[Path, ...]:
    """Save a Matplotlib figure in each requested format and release its canvas memory."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    normalized_formats = tuple(fmt.lstrip(".").lower() for fmt in formats if fmt.strip()) or DEFAULT_FORMATS
    try:
        for fmt in normalized_formats:
            target = output_dir / f"{stem}.{fmt}"
            fig.savefig(target, dpi=dpi, bbox_inches="tight", format=fmt)
            written.append(target)
    finally:
        fig.clear()
    return tuple(written)


def ensure_datetime_index(df: pd.DataFrame) -> pd.DataFrame:
    """Return a view/copy of *df* with a ``DatetimeIndex`` when its index can be parsed."""
    if isinstance(df.index, pd.DatetimeIndex) or len(df) == 0:
        return df
    try:
        parsed = pd.to_datetime(df.index)
    except (ValueError, TypeError):
        return df
    copied = df.copy()
    copied.index = parsed
    return copied


def reshape_to_carpet(series: pd.Series, steps_per_day: int) -> Optional[CarpetGrid]:
    """Reshape a regular time-indexed series into a ``(steps_per_day, n_days)`` carpet grid."""
    if not isinstance(series.index, pd.DatetimeIndex):
        return None
    n_days = len(series) // steps_per_day
    if n_days < 1:
        return None
    trimmed = series.iloc[: n_days * steps_per_day]
    matrix = trimmed.to_numpy(dtype=float).reshape(n_days, steps_per_day).T
    day_dates = trimmed.index[::steps_per_day]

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


def humanize_component_name(raw_name: str, entry: Optional[Mapping[str, Any]] = None) -> str:
    """Convert raw HiSim component identifiers into concise publication-ready display labels."""
    if entry is not None:
        kpi_tag = entry.get("kpi_tag")
        if isinstance(kpi_tag, str) and kpi_tag.strip():
            cleaned = kpi_tag.strip()
            replacements = (
                ("Heat Pump For SH and DHW", "Heat Pump"),
                ("Storage For Space Heating Hot Water", "Space Heating Buffer"),
                ("Storage For Domestic Hot Water", "DHW Tank"),
                ("Heat Distribution System", "Heat Distribution"),
            )
            for old, new in replacements:
                if cleaned == old:
                    return new
            return cleaned
        asset_class = entry.get("asset_class")
        if isinstance(asset_class, str) and asset_class.strip():
            mapped = _HUMAN_LABEL_MAP.get(asset_class.strip().lower())
            if mapped:
                return mapped
    tail = raw_name.rsplit("-", maxsplit=1)[-1]
    mapped_tail = _HUMAN_LABEL_MAP.get(tail.lower())
    if mapped_tail:
        return mapped_tail
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tail).replace("_", " ").strip()
    return spaced or raw_name


def load_lifecycle_jsons(results_dir: Path) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Load ``lifecycle_costs.json`` and ``component_costs.json`` from *results_dir* if present."""
    lc_path = results_dir / "lifecycle_costs.json"
    cc_path = results_dir / "component_costs.json"
    lifecycle_costs: Optional[Dict[str, Any]] = None
    component_costs: Optional[Dict[str, Any]] = None
    if lc_path.is_file():
        lifecycle_costs = json.loads(lc_path.read_text(encoding="utf-8"))
    if cc_path.is_file():
        component_costs = json.loads(cc_path.read_text(encoding="utf-8"))
    return lifecycle_costs, component_costs
