"""The files of one finished run, read once for every check of the plausibility audit."""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pandas as pd

from hisim.components.building import Building
from hisim.components.simple_water_storage import SimpleHotWaterStorage, SimpleHotWaterStorageConfig
from hisim.components.stratified_hot_water_storage import StratifiedHotWaterStorage, StratifiedHotWaterStorageConfig
from hisim.contracts.cost_errors import CostDataError
from hisim.economics.exports import ExportFileNames
from hisim.economics.results import EvaluationMatrix
from hisim.economics.serialization import read_results
from hisim.loadtypes import EnergyBalanceCarrier
from hisim.postprocessing.energy_balance.figure.metrics import Metrics
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from scripts.plausibility_audit_lib.models import find_csv_file, load_csv_optional, load_json_optional, load_yaml_optional


@dataclass(frozen=True)
class RunData:
    """What the audit reads of one run. A file the run did not write is None, and the checks that read it are skipped.

    Example: ``RunData.load(Path("results/house"))`` and then ``run.series("heating-HeatPump", "COP")``.

    Attributes:
        results_dir: The result directory.
        csv_dir: The directory looked into first for the two CSV files, when it is another one.
        simulation: ``realized.simulation.yaml``: period, step length and options of the run.
        balance: ``balance_report.json``.
        raw_kpis: ``all_kpis.json``.
        realized: ``realized.energy_system.yaml``, every configuration with its final values.
        realized_audit: ``realized.audit.yaml``, where the sized values come from.
        results: ``all_results.csv``, one row per step and one column per output.
        monthly: ``all_results_monthly.csv``.
    """

    #: A result column: the component, its output's field name, and load type and unit in brackets.
    COLUMN: ClassVar["re.Pattern[str]"] = re.compile(r"^(?P<component>.+) - (?P<field>[^\[]+?) \[[^\]]*\]$")
    RESULTS_FILE: ClassVar[str] = "all_results.csv"
    MONTHLY_FILE: ClassVar[str] = "all_results_monthly.csv"
    KPI_FILE: ClassVar[str] = "all_kpis.json"
    BALANCE_FILE: ClassVar[str] = "balance_report.json"
    REALIZED_FILE: ClassVar[str] = "realized.energy_system.yaml"
    SIMULATION_FILE: ClassVar[str] = "realized.simulation.yaml"

    results_dir: Path
    csv_dir: Optional[Path]
    simulation: Optional[Dict[str, Any]]
    balance: Optional[Dict[str, Any]]
    raw_kpis: Optional[Dict[str, Any]]
    realized: Optional[Dict[str, Any]]
    realized_audit: Optional[Dict[str, Any]]
    results: Optional[pd.DataFrame]
    monthly: Optional[pd.DataFrame]

    @classmethod
    def load(cls, results_dir: Path, csv_dir: Optional[Path] = None) -> "RunData":
        """Read the files of a result directory.

        Raises:
            ValueError: If the directory holds neither a balance report nor KPIs nor a simulation record. It is no
                result directory then, and an audit that skipped every check would look like a clean run.
        """
        read_files = (cls.SIMULATION_FILE, cls.BALANCE_FILE, cls.KPI_FILE)
        if not any((results_dir / name).is_file() for name in read_files):
            raise ValueError(f"{results_dir} is no HiSim result directory: it holds none of {', '.join(read_files)}.")
        return cls(
            results_dir=results_dir,
            csv_dir=csv_dir,
            simulation=load_yaml_optional(results_dir / cls.SIMULATION_FILE),
            balance=load_json_optional(results_dir / cls.BALANCE_FILE),
            raw_kpis=load_json_optional(results_dir / cls.KPI_FILE),
            realized=load_yaml_optional(results_dir / cls.REALIZED_FILE),
            realized_audit=load_yaml_optional(results_dir / "realized.audit.yaml"),
            results=load_csv_optional(find_csv_file(results_dir, csv_dir, cls.RESULTS_FILE), parse_dates=True),
            monthly=load_csv_optional(find_csv_file(results_dir, csv_dir, cls.MONTHLY_FILE), parse_dates=True),
        )

    def path(self, filename: str) -> str:
        """Return where a file of the run lies, or would lie, as the evidence of a finding."""
        return str(find_csv_file(self.results_dir, self.csv_dir, filename) or self.results_dir / filename)

    @cached_property
    def seconds_per_timestep(self) -> int:
        """The step length, in s."""
        source = self.simulation if self.simulation is not None else self.balance
        if source is None:
            raise ValueError(f"{self.results_dir} states no step length: {self.SIMULATION_FILE} and {self.BALANCE_FILE} are missing.")
        return int(source["seconds_per_timestep"])

    @cached_property
    def expected_steps(self) -> int:
        """The number of steps the simulation parameters ask for, or the balance's own count without their record."""
        if self.simulation is not None:
            start, end = (datetime.datetime.fromisoformat(str(self.simulation[key])) for key in ("start_date", "end_date"))
            return round((end - start).total_seconds() / self.seconds_per_timestep)
        if self.balance is None:
            raise ValueError(f"{self.results_dir} states no simulated period: {self.SIMULATION_FILE} and {self.BALANCE_FILE} are missing.")
        return int(self.balance["timesteps"])

    @property
    def hours_per_step(self) -> float:
        """The step length, in h."""
        return self.seconds_per_timestep / 3600.0

    @property
    def run_hours(self) -> float:
        """The length of the run, in h."""
        return self.expected_steps * self.hours_per_step

    @property
    def is_full_year(self) -> bool:
        """Whether the run covers a year, so that a bound per year applies to it."""
        return Metrics.is_full_year(self.run_hours, self.seconds_per_timestep)

    @cached_property
    def kpis(self) -> Optional[KpiFinder]:
        """The KPIs by building, tag, name and source; None when the run wrote none."""
        return None if self.raw_kpis is None else KpiFinder(self.raw_kpis)

    def kpi(self, name: str, tag: Optional[str] = None) -> Dict[Tuple[str, str], float]:
        """Return the values of the KPI ``name`` by building and reporting component; entries without a number are left out.

        A KPI derived from several components has the empty component name. Example: ``run.kpi("Max power from grid")``
        gives ``{("BUI1", "grid-ElectricityMeter"): 6.6}``.
        """
        if self.kpis is None:
            return {}
        return {
            (address.building, address.source.name if address.source is not None else ""): float(entry["value"])
            for address, entry in self.kpis.entries(name=name, tag=tag)
            if entry["value"] is not None
        }

    @cached_property
    def costs(self) -> Optional[EvaluationMatrix]:
        """The lifecycle costs of the run by perspective; None when it has none to read, and `why_no_costs` says why."""
        return self._stored_costs[0]

    @property
    def why_no_costs(self) -> Optional[str]:
        """Why `costs` is None: the run wrote none, or the reader's own words for an older, incomplete or damaged evaluation."""
        return self._stored_costs[1]

    @cached_property
    def _stored_costs(self) -> Tuple[Optional[EvaluationMatrix], Optional[str]]:
        """The stored lifecycle costs, or the reason why there are none."""
        try:
            matrix = read_results(str(self.results_dir))
        except CostDataError as error:
            return None, str(error)
        return matrix, None if matrix is not None else f"the run wrote no {ExportFileNames.LIFECYCLE_COSTS_FILE_NAME}"

    @cached_property
    def columns(self) -> Mapping[Tuple[str, str], str]:
        """The column of ``all_results.csv`` of every output, by component and field name."""
        return self._columns_of(self.results)

    @cached_property
    def monthly_columns(self) -> Mapping[Tuple[str, str], str]:
        """The column of ``all_results_monthly.csv`` of every output, by component and field name."""
        return self._columns_of(self.monthly)

    @classmethod
    def _columns_of(cls, table: Optional[pd.DataFrame]) -> Dict[Tuple[str, str], str]:
        """Return the columns of a result table by component and field name."""
        matches = [] if table is None else [cls.COLUMN.match(str(column)) for column in table.columns]
        return {(match["component"], match["field"]): match.string for match in matches if match is not None}

    def publishers(self, field_name: str) -> List[str]:
        """Return the components with a result column of an output, in the order of the columns."""
        return [component for component, field in self.columns if field == field_name]

    def series(self, component: str, field_name: str) -> pd.Series:
        """Return one output of a component over the run, one value per step.

        Raises:
            KeyError: If the component has no such result column; ask :meth:`publishers` first.
        """
        if self.results is None:
            raise KeyError(f"The run has no {self.RESULTS_FILE}.")
        return self.results[self.columns[(component, field_name)]].astype(float)

    @cached_property
    def components(self) -> Dict[str, Dict[str, Any]]:
        """The realized components by name: their class, configuration and wiring."""
        return dict((self.realized or {}).get("components") or {})

    def config(self, component: str) -> Dict[str, Any]:
        """Return the realized configuration of a component; empty when the run does not record it."""
        return dict((self.components.get(component) or {}).get("config") or {})

    def components_of(self, class_path: str) -> List[str]:
        """Return the names of the realized components of one class, given by its dotted path."""
        return [name for name, entry in self.components.items() if entry.get("class") == class_path]

    def balance_components(self, class_name: str) -> List[Dict[str, Any]]:
        """Return the balance entries of the components of one class."""
        return [entry for entry in (self.balance or {}).get("components", []) if entry["class"] == class_name]

    def buffers(self) -> List[str]:
        """Return the names of the realized space-heating buffers, mixed and layered."""
        return [name for config in (SimpleHotWaterStorageConfig, StratifiedHotWaterStorageConfig) for name in self.components_of(config.MAIN_CLASS)]

    def balanced_buffers(self) -> List[Dict[str, Any]]:
        """Return the balance entries of the space-heating buffers, mixed and layered."""
        return [entry for buffer in (SimpleHotWaterStorage, StratifiedHotWaterStorage) for entry in self.balance_components(buffer.__name__)]

    def space_heat_of_buildings_in_kilowatt_hour(self) -> Dict[str, float]:
        """Return the space heat each building got over the run, in kWh, by its name; 0 for one that nothing heats."""
        carrier = EnergyBalanceCarrier.SPACE_HEATING_HEAT.value
        return {
            entry["component"]: float(entry["carriers"].get(carrier, {}).get("consumption_kwh", 0.0))
            for entry in self.balance_components(Building.__name__)
        }

    @staticmethod
    def released_loss_in_kilowatt_hour(entry: Mapping[str, Any]) -> float:
        """Return what a store lost over the run, in kWh: its loss, and the heat it released into the heated zone.

        A store in the heated zone books its whole loss as heat for the rooms (``production_kwh`` of ``room_heat``) and
        none as a loss.
        """
        return float(entry["loss_kwh"]) + float(entry["carriers"].get("room_heat", {}).get("production_kwh", 0.0))
