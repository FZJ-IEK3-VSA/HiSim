"""The records of the plausibility audit (findings, skipped checks, results, scenarios) and the readers of a run's files."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Optional, Sequence, Tuple

import pandas as pd
import yaml

from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder


class Severity:
    """The severities a finding can have, worst first."""

    P0: ClassVar[str] = "P0"
    P1: ClassVar[str] = "P1"
    P2: ClassVar[str] = "P2"
    #: Every severity, worst first: the order of the report's lists.
    ALL: ClassVar[Tuple[str, ...]] = (P0, P1, P2)


@dataclass(frozen=True)
class Finding:
    """One thing the audit found: a failed deterministic check, or a defect the image auditor saw.

    Attributes:
        severity: One of :attr:`Severity.ALL`.
        family: The check family, a column of the scorecard; ``vlm:<category>`` for a defect in an image.
        check_id: The check that failed.
        summary: One sentence with the number that is wrong.
        detail: The numbers and names behind it.
        evidence_path: The file that shows it.
        scenario_id: The audited scenario.
        subject: What of the scenario the check judged, a component for instance; empty for a check of the whole run.
        bead: The task that names this fault, for a check that fails on purpose until the task is closed.
    """

    severity: str
    family: str
    check_id: str
    summary: str
    detail: str
    evidence_path: str = ""
    scenario_id: str = ""
    subject: str = ""
    bead: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Return the finding as a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class SkippedCheck:
    """A check that could not run, with the reason: what the run lacks."""

    check_id: str
    family: str
    reason: str
    subject: str = ""


@dataclass(frozen=True)
class DeltaEntry:
    """How far one metric moved between the baseline and the audited run."""

    metric: str
    baseline_value: float
    current_value: float
    abs_delta: float
    rel_delta_percent: Optional[float]
    unit: str
    flagged: bool
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Return the delta as a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class ScenarioSpec:
    """One energy system the audit runs: a shipped file, or a shipped file with a change.

    Attributes:
        scenario_id: The name of the scenario in the report.
        slug: The name of its files.
        description: What the scenario stresses.
        base_yaml_relpath: The shipped file, relative to the repository.
        mutate_yaml: Changes the loaded file; None runs the shipped file itself.
        country: The country whose prices the run pays, a country code of ``SimulationParameters``.
        year: The simulated year, that of the weather file where the file is of one year.
    """

    scenario_id: str
    slug: str
    description: str
    base_yaml_relpath: str
    mutate_yaml: Optional[Callable[[Dict[str, Any]], None]] = None
    country: str = "DE"
    year: int = 2021


@dataclass
class ScenarioAuditResult:
    """What the audit found in one result directory.

    ``findings`` holds the failed checks and, once :meth:`attach_vlm_report` was called, the defects of the images;
    ``passed`` and ``skipped`` hold the other checks, so that every check of the catalogue stands in one of the three.
    """

    scenario_id: str
    results_dir: str
    csv_dir: str
    findings: List[Finding] = field(default_factory=list)
    passed: List[str] = field(default_factory=list)
    skipped: List[SkippedCheck] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)
    metric_units: Dict[str, str] = field(default_factory=dict)
    family_status: Dict[str, str] = field(default_factory=dict)
    vlm_report: Optional[Dict[str, Any]] = None
    deltas: List[DeltaEntry] = field(default_factory=list)
    comparison_note: str = ""
    baseline_findings: Optional[List[Tuple[str, str]]] = None
    lifecycle_skipped_reason: Optional[str] = None
    elapsed_seconds: float = 0.0

    def count(self, severity: str) -> int:
        """Return the number of findings of one severity."""
        return sum(1 for finding in self.findings if finding.severity == severity)

    def attach_vlm_report(self, vlm_report: Dict[str, Any], findings: Sequence[Finding]) -> None:
        """Add the image auditor's report and its findings, which count like those of the deterministic checks."""
        self.vlm_report = vlm_report
        self.findings.extend(findings)

    def to_dict(self) -> Dict[str, Any]:
        """Return the result as a JSON-compatible dictionary, without the image auditor's own report."""
        return {
            "scenario_id": self.scenario_id,
            "results_dir": self.results_dir,
            "csv_dir": self.csv_dir,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
            "counts": {severity: self.count(severity) for severity in Severity.ALL},
            "family_status": dict(self.family_status),
            "metrics": dict(self.metrics),
            "metric_units": dict(self.metric_units),
            "findings": [finding.to_dict() for finding in self.findings],
            "passed": list(self.passed),
            "skipped": [asdict(skipped) for skipped in self.skipped],
            "deltas": [delta.to_dict() for delta in self.deltas],
            "comparison_note": self.comparison_note,
            "lifecycle_skipped_reason": self.lifecycle_skipped_reason,
        }


def load_json_optional(path: Path) -> Optional[Dict[str, Any]]:
    """Return the JSON object in ``path``, or None when there is no such file.

    Raises:
        ValueError: If the file holds no JSON, or JSON that is no object: a broken file is no missing one.
    """
    if not path.is_file():
        return None
    return _require_mapping(json.loads(path.read_text(encoding="utf-8")), path)


def load_yaml_optional(path: Path) -> Optional[Dict[str, Any]]:
    """Return the YAML mapping in ``path``, or None when there is no such file.

    Raises:
        ValueError: If the file holds something other than a mapping.
    """
    if not path.is_file():
        return None
    return _require_mapping(yaml.safe_load(path.read_text(encoding="utf-8")), path)


def _require_mapping(loaded: Any, path: Path) -> Dict[str, Any]:
    """Return a parsed document that is a mapping, refusing any other with the name of its file."""
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} holds a {type(loaded).__name__}, not a mapping of names to values.")
    return loaded


def flatten_kpis(raw_kpis: Optional[Dict[str, Any]]) -> Dict[str, Tuple[Optional[float], str, str, str]]:
    """Return every KPI of ``all_kpis.json`` as ``{key: (value, unit, tag, name)}``, the value None where it is no number.

    The key is the one of the file; with several buildings it carries the building in front (``BUI2: Battery losses``),
    so that no building's KPI replaces another's.
    """
    entries = KpiFinder(raw_kpis or {}).entries()
    several_buildings = len({address.building for address, _ in entries}) > 1
    flat: Dict[str, Tuple[Optional[float], str, str, str]] = {}
    for address, entry in entries:
        raw_value = entry["value"]
        is_number = isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool)
        key = f"{address.building}: {address.key}" if several_buildings else address.key
        flat[key] = (float(raw_value) if is_number else None, str(entry.get("unit") or ""), address.tag, address.name)
    return flat


def parse_power_to_kw(value: float, unit: str) -> Optional[float]:
    """Return a power stated in W, kW or MW in kW, or None for any other unit. Example: 800 W is 0.8 kW."""
    kilowatts_per_unit = {"W": 1e-3, "kW": 1.0, "MW": 1e3}
    return value * kilowatts_per_unit[unit] if unit in kilowatts_per_unit else None


def find_csv_file(results_dir: Path, csv_dir: Optional[Path], filename: str) -> Optional[Path]:
    """Return the path of a CSV file, looked for in ``csv_dir`` first and then in ``results_dir``, or None."""
    directories = [results_dir] if csv_dir is None else [csv_dir, results_dir]
    return next((directory / filename for directory in directories if (directory / filename).is_file()), None)


def load_csv_optional(path: Optional[Path], *, parse_dates: bool = False) -> Optional[pd.DataFrame]:
    """Return a CSV file as a table with its first column as the index, or None when there is no such file."""
    if path is None or not path.is_file():
        return None
    return pd.read_csv(path, index_col=0, parse_dates=parse_dates)
