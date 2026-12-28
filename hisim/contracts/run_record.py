"""Frozen run-record contract crossing the simulator -> postprocessing seam.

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
from hisim.contracts.energy_ports import ComponentKind, EnergyPort, FluidLoopChannel, FluidLoopEnd, FluidLoopError, FluidLoopPortSetRecord, MeteredExchange, StatisticTag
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

    @staticmethod
    def column_header(component_name: str, display_name: str, load_type: lt.LoadTypes, unit: lt.Units) -> str:
        """Return the header of an output's column in the result table, for example ``"Meter - FromGrid [Electricity - W]"``.

        The simulator writes the header from the live output and post-processing looks the column up from the record.

        Args:
            component_name: The component the output belongs to.
            display_name: The name the output is shown under.
            load_type: What the output carries.
            unit: The output's unit.

        Returns:
            The header.
        """
        return component_name + " - " + display_name + " [" + load_type + " - " + unit + "]"

    def get_pretty_name(self) -> str:
        """Return the result-table column header for this output (:meth:`column_header`)."""
        return self.column_header(self.component_name, self.display_name, self.load_type, self.unit)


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
    """Frozen plain-data snapshot of one component's metadata, ports, wiring, and KPIs after a run.

    ``port_sets`` are all fluid loops the component declares, ``balance_port_sets`` those of them it books in the energy
    balance. They are the same unless a component keeps a loop out of the balance: the rules about the fluid read the
    first, the balance the second.
    """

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

    def __post_init__(self) -> None:
        """Refuse a record that books a fluid loop the component does not declare.

        Raises:
            FluidLoopError: Naming the first such loop: the rules that read ``port_sets`` would never see it.
        """
        for port_set in self.balance_port_sets:
            if port_set not in self.port_sets:
                raise FluidLoopError(f"The energy balance books the fluid loop {port_set.label}, which {self.component_name} does not declare.")

    @staticmethod
    def port_sets_of(component: Any) -> Tuple[FluidLoopEnd, ...]:
        """Return every fluid-loop port set a component declares, also those the energy balance does not book.

        The build reads them from the live component, the evaluation after the run from its record. For example, a
        boiler has two, ``space_heating`` and ``dhw``, also in a house whose hot water another device heats.

        Args:
            component: The record of a component, or the component itself, whose ``port_sets`` is a method. A stand-in
                for a component needs that method too: one without it has not said whether it has a loop.

        Returns:
            The port sets.
        """
        return component.port_sets if isinstance(component, ComponentRunRecord) else tuple(component.port_sets())

    @property
    def building_label(self) -> str:
        """Return the building object this component is grouped under in post-processing."""
        return self.component_id.building_label


@dataclass(frozen=True)
class RunParameters:
    """Frozen plain-data copy of the simulation parameters that post-processing and economics read."""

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

    @classmethod
    def from_simulation_parameters(cls, params: SimulationParameters) -> "RunParameters":
        """Freeze the post-processing and economics fields of a :class:`SimulationParameters` instance."""
        return cls(
            result_directory=params.result_directory,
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
        )


@dataclass(frozen=True)
class PostProcessingInput:
    """Frozen record of one finished simulation run handed from the simulator to post-processing.

    The result tables are handed over, not copied, since a year of minute steps is large: a reader must not write into them.
    """

    results: pd.DataFrame
    outputs: Tuple[ComponentOutputRecord, ...]
    components: Tuple[ComponentRunRecord, ...]
    run_parameters: RunParameters
    mode: int = 1
    setup_function: str = "setup_function"
    execution_time_in_s: float = 0.0
    scenario_name: str = ""
    description: str = ""
    setup_kind: Optional[SetupKind] = None
    results_monthly: Optional[pd.DataFrame] = None
    results_cumulative: Optional[pd.DataFrame] = None

    def with_component_kpis(self, kpis_by_component: Mapping[str, Tuple[KpiEntry, ...]]) -> "PostProcessingInput":
        """Return a copy of this run record with pre-computed component KPI entries frozen on each component.

        Args:
            kpis_by_component: The KPI entries of every component of the run by its name; empty for one that reports none.

        Returns:
            The copy.

        Raises:
            ValueError: If a component of the run is missing, or a name belongs to no component of the run.
        """
        names = {component.component_name for component in self.components}
        if names != set(kpis_by_component):
            raise ValueError(
                f"The KPI entries must name every component of the run and no other; missing: {sorted(names - set(kpis_by_component))}, "
                f"unknown: {sorted(set(kpis_by_component) - names)}."
            )
        updated = tuple(replace(component, kpi_entries=kpis_by_component[component.component_name]) for component in self.components)
        return replace(self, components=updated)
