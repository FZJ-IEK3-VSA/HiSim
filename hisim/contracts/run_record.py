"""Frozen run-record contract crossing the simulator -> postprocessing seam (hisim-seam-run-record-8c2e).

The simulator freezes one :class:`PostProcessingInput` at the end of a simulation run from each component's
:meth:`~hisim.component.Component.run_record` (:class:`ComponentRunRecord`), the registered outputs
(:class:`ComponentOutputRecord`), the wired inputs (:class:`ComponentInputRecord`), and the run parameters
(:class:`RunParameters`). Post-processing reads only these plain frozen contract types and never imports
``hisim.component``, ``hisim.component_wrapper``, ``hisim.energy_port``, ``hisim.config.channels``,
``hisim.components``, or ``hisim.simulator``.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Mapping, Optional, Tuple

import pandas as pd

from hisim import loadtypes as lt
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import ComponentKind, EnergyPort, FluidLoopChannel, FluidLoopPortSetRecord, MeteredExchange, StatisticTag
from hisim.contracts.kpi_structure import KpiEntry, KpiSource
from hisim.contracts.setup_kind import SetupKind
from hisim.simulationparameters import FigureFormat, SimulationParameters

if TYPE_CHECKING:
    from hisim.config import ComponentID, DisplayConfig


@dataclass(frozen=True)
class ComponentOutputRecord:
    """Frozen plain-data snapshot of one declared component output."""

    component_name: str
    field_name: str
    full_name: str
    display_name: str
    load_type: lt.LoadTypes
    unit: lt.Units
    component_id: ComponentID
    aggregation: lt.OutputAggregation
    output_description: Optional[str] = None
    postprocessing_flag: Optional[Tuple[Any, ...]] = None
    energy_port: Optional[EnergyPort] = None
    fluid_loop: Optional[FluidLoopChannel] = None
    statistic: Optional[StatisticTag] = None
    may_be_non_finite: bool = False
    global_index: int = -1
    source_component_class: Optional[str] = None
    display_config: Optional[DisplayConfig] = None

    @property
    def building_label(self) -> str:
        """Return the building object this output is grouped under in post-processing."""
        return self.component_id.building_label

    def get_pretty_name(self) -> str:
        """Return the result-table column header for this output."""
        return self.component_name + " - " + self.display_name + " [" + self.load_type + " - " + self.unit + "]"


@dataclass(frozen=True)
class ComponentInputRecord:
    """Frozen plain-data snapshot of one declared component input and its resolved source wiring."""

    component_name: str
    field_name: str
    fullname: str
    load_type: lt.LoadTypes
    unit: lt.Units
    is_mandatory: bool = False
    allow_unconnected_mandatory: bool = False
    src_object_name: Optional[str] = None
    src_field_name: Optional[str] = None
    source_output: Optional[ComponentOutputRecord] = None
    energy_port: Optional[EnergyPort] = None
    fluid_loop: Optional[FluidLoopChannel] = None


@dataclass(frozen=True)
class ComponentRunRecord:
    """Frozen plain-data snapshot of one component's metadata, ports, wiring, and KPIs after a run."""

    component_name: str
    component_id: ComponentID
    class_name: str
    class_path: str
    component_kind: Optional[ComponentKind] = None
    display_config: Optional[DisplayConfig] = None
    cost_relevance: CostRelevance = CostRelevance.UNDECLARED
    energy_ports_exempt_because: Optional[str] = None
    outputs: Tuple[ComponentOutputRecord, ...] = ()
    inputs: Tuple[ComponentInputRecord, ...] = ()
    metered_exchanges: Tuple[MeteredExchange, ...] = ()
    port_sets: Tuple[FluidLoopPortSetRecord, ...] = ()
    balance_port_sets: Tuple[FluidLoopPortSetRecord, ...] = ()
    kpi_entries: Optional[Tuple[KpiEntry, ...]] = None
    kpi_source: Optional[KpiSource] = None

    @property
    def building_label(self) -> str:
        """Return the building object this component is grouped under in post-processing."""
        return self.component_id.building_label


@dataclass(frozen=True)
class RunParameters:
    """Frozen plain-data copy of the simulation parameters that post-processing reads."""

    result_directory: str
    figure_format: FigureFormat
    start_date: datetime.datetime
    end_date: datetime.datetime
    year: int
    duration: datetime.timedelta
    seconds_per_timestep: int
    timesteps: int
    post_processing_options: Tuple[Any, ...] = ()
    multiple_buildings: bool = False
    lifecycle_costs_required: bool = False
    country: str = "DE"
    weather_year: Optional[int] = None

    @classmethod
    def from_simulation_parameters(cls, params: SimulationParameters) -> "RunParameters":
        """Freeze the post-processing and economics fields of a :class:`SimulationParameters` instance."""
        return cls(
            result_directory=str(params.result_directory or ""),
            figure_format=params.figure_format,
            start_date=params.start_date,
            end_date=params.end_date,
            year=params.year,
            duration=params.duration,
            seconds_per_timestep=params.seconds_per_timestep,
            timesteps=params.timesteps,
            post_processing_options=tuple(params.post_processing_options),
            multiple_buildings=bool(params.multiple_buildings),
            lifecycle_costs_required=bool(getattr(params, "lifecycle_costs_required", False)),
            country=str(getattr(params, "country", "DE")),
            weather_year=params.weather_year,
        )


@dataclass(frozen=True)
class PostProcessingInput:
    """Frozen record of one finished simulation run handed from the simulator to post-processing."""

    results: pd.DataFrame
    outputs: Tuple[ComponentOutputRecord, ...]
    components: Tuple[ComponentRunRecord, ...]
    run_parameters: RunParameters
    mode: int = 1
    setup_function: str = "setup_function"
    module_filename: str = ""
    execution_time_in_s: float = 0.0
    scenario_name: str = ""
    description: str = ""
    setup_kind: Optional[SetupKind] = None
    results_monthly: Optional[pd.DataFrame] = None
    results_hourly: Optional[pd.DataFrame] = None
    results_cumulative: Optional[pd.DataFrame] = None
    results_daily: Optional[pd.DataFrame] = None

    def with_component_kpis(self, kpis_by_component: Mapping[str, Tuple[KpiEntry, ...]]) -> "PostProcessingInput":
        """Return a copy of this run record with pre-computed component KPI entries frozen on each component."""
        updated = tuple(
            replace(component, kpi_entries=kpis_by_component[component.component_name])
            if component.component_name in kpis_by_component
            else component
            for component in self.components
        )
        return replace(self, components=updated)
