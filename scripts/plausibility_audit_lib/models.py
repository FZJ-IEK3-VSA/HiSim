"""Data models and artifact loaders for the HiSim plausibility audit runner."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pandas as pd
import yaml

SEVERITY_ORDER: Dict[str, int] = {"P0": 0, "P1": 1, "P2": 2, "INFO": 3}

REFRIGERANT_MAX_SUPPLY_IN_CELSIUS: Dict[str, float] = {
    "R32": 60.0,
    "R410A": 60.0,
    "R407C": 55.0,
    "R290": 75.0,
    "R744": 80.0,
}

# Standard modern monocrystalline PV module areal density (W_p / m^2), e.g. Trina 435 W / 1.979 m^2.
DEFAULT_PV_POWER_DENSITY_IN_WATT_PER_M2: float = 219.8


@dataclass(frozen=True)
class Finding:
    """Single deterministic or VLM plausibility audit finding."""

    severity: str
    family: str
    check_id: str
    summary: str
    detail: str
    evidence_path: str = ""
    scenario_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Serialize finding to a JSON-compatible dictionary."""
        return {
            "severity": self.severity,
            "family": self.family,
            "check_id": self.check_id,
            "summary": self.summary,
            "detail": self.detail,
            "evidence_path": self.evidence_path,
            "scenario_id": self.scenario_id,
        }


@dataclass(frozen=True)
class DeltaEntry:
    """Base-vs-tip metric delta entry."""

    metric: str
    baseline_value: float
    current_value: float
    abs_delta: float
    rel_delta_percent: Optional[float]
    unit: str
    flagged: bool
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Serialize delta entry to a JSON-compatible dictionary."""
        return {
            "metric": self.metric,
            "baseline_value": self.baseline_value,
            "current_value": self.current_value,
            "abs_delta": self.abs_delta,
            "rel_delta_percent": self.rel_delta_percent,
            "unit": self.unit,
            "flagged": self.flagged,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ScenarioSpec:
    """Definition of one scenario in the curated plausibility audit matrix."""

    scenario_id: str
    slug: str
    description: str
    base_yaml_relpath: str
    mutate_yaml: Optional[Callable[[Dict[str, Any]], None]] = None


@dataclass
class ScenarioAuditResult:
    """Aggregated deterministic audit result for a single scenario or results directory."""

    scenario_id: str
    results_dir: str
    csv_dir: str
    findings: List[Finding] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)
    metric_units: Dict[str, str] = field(default_factory=dict)
    family_status: Dict[str, str] = field(default_factory=dict)
    vlm_report: Optional[Dict[str, Any]] = None
    deltas: List[DeltaEntry] = field(default_factory=list)
    lifecycle_skipped_reason: Optional[str] = None
    elapsed_seconds: float = 0.0

    @property
    def p0_count(self) -> int:
        """Count of P0 findings."""
        return sum(1 for finding in self.findings if finding.severity == "P0")

    @property
    def p1_count(self) -> int:
        """Count of P1 findings."""
        return sum(1 for finding in self.findings if finding.severity == "P1")

    @property
    def p2_count(self) -> int:
        """Count of P2 findings."""
        return sum(1 for finding in self.findings if finding.severity == "P2")

    def to_dict(self) -> Dict[str, Any]:
        """Serialize scenario audit result to a JSON-compatible dictionary."""
        return {
            "scenario_id": self.scenario_id,
            "results_dir": self.results_dir,
            "csv_dir": self.csv_dir,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
            "counts": {"P0": self.p0_count, "P1": self.p1_count, "P2": self.p2_count},
            "family_status": dict(self.family_status),
            "metrics": dict(self.metrics),
            "metric_units": dict(self.metric_units),
            "findings": [f.to_dict() for f in self.findings],
            "deltas": [d.to_dict() for d in self.deltas],
            "lifecycle_skipped_reason": self.lifecycle_skipped_reason,
            "vlm_report": self.vlm_report,
        }


def load_json_optional(path: Path) -> Optional[Dict[str, Any]]:
    """Read a JSON object from ``path`` if it exists, otherwise return ``None``."""
    if not path.is_file():
        return None
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(loaded, dict):
        return loaded
    return None


def load_yaml_optional(path: Path) -> Optional[Dict[str, Any]]:
    """Read a YAML mapping from ``path`` if it exists, otherwise return ``None``."""
    if not path.is_file():
        return None
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if isinstance(loaded, dict):
        return loaded
    return None


def flatten_kpis(raw_kpis: Optional[Dict[str, Any]]) -> Dict[str, Tuple[Optional[float], str, str, str]]:
    """Flatten ``all_kpis.json`` into ``{key: (value, unit, tag, display_name)}``."""
    flat: Dict[str, Tuple[Optional[float], str, str, str]] = {}
    if not raw_kpis:
        return flat
    for _building, groups in raw_kpis.items():
        if not isinstance(groups, dict):
            continue
        for tag, items in groups.items():
            if not isinstance(items, dict):
                continue
            for key, entry in items.items():
                if not isinstance(entry, dict):
                    continue
                raw_val = entry.get("value")
                val: Optional[float]
                if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                    val = float(raw_val)
                else:
                    val = None
                unit = str(entry.get("unit") or "")
                display_name = str(entry.get("name") or key)
                flat[str(key)] = (val, unit, str(tag), display_name)
    return flat


def find_csv_file(results_dir: Path, csv_dir: Optional[Path], filename: str) -> Optional[Path]:
    """Locate a CSV file in ``csv_dir`` first, then in ``results_dir``."""
    candidates: List[Path] = []
    if csv_dir is not None:
        candidates.append(csv_dir / filename)
    candidates.append(results_dir / filename)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_csv_optional(path: Optional[Path], *, parse_dates: bool = False) -> Optional[pd.DataFrame]:
    """Load a CSV time-series file with index column 0 if ``path`` exists."""
    if path is None or not path.is_file():
        return None
    return pd.read_csv(path, index_col=0, parse_dates=parse_dates)


def find_columns(columns: Sequence[str], *substrings: str) -> List[str]:
    """Return all column names containing every substring (case-sensitive)."""
    return [col for col in columns if all(sub in col for sub in substrings)]


def find_first_column(columns: Sequence[str], *substrings: str) -> Optional[str]:
    """Return the first column name matching all substrings, or ``None``."""
    matches = find_columns(columns, *substrings)
    return matches[0] if matches else None


def parse_power_to_kw(value: float, unit: str) -> Optional[float]:
    """Convert a power measurement in W, kW, or MW into kW."""
    u = unit.strip().lower()
    if u in {"kw", "kilowatt"}:
        return value
    if u in {"w", "watt"}:
        return value / 1000.0
    if u in {"mw", "megawatt"}:
        return value * 1000.0
    return None


_VALUE_UNIT_RE = re.compile(r"^\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*([a-zA-Z%/°·]+)\s*$")


def parse_number_and_unit(text: str) -> Optional[Tuple[float, str]]:
    """Parse strings like ``'8.41 kW'`` or ``'0.01 kW'`` into ``(float, unit)``."""
    match = _VALUE_UNIT_RE.match(text.strip())
    if not match:
        return None
    num_str = match.group(1).replace(",", "")
    try:
        return float(num_str), match.group(2)
    except ValueError:
        return None


def extract_sankey_panel_values(results_dir: Path) -> Dict[str, Tuple[float, str, str]]:
    """Extract label->(value, unit, source_file) pairs from Sankey layout JSON and SVG.

    Checks ``energy_sankeys/overall.layout.json`` (``data_panels`` if present) and
    ``energy_sankeys/overall.svg`` text node pairs so both structured and rendered panels
    are audited.
    """
    extracted: Dict[str, Tuple[float, str, str]] = {}
    sankey_dir = results_dir / "energy_sankeys"
    layout_path = sankey_dir / "overall.layout.json"
    layout = load_json_optional(layout_path)
    if layout and isinstance(layout.get("data_panels"), (list, dict)):
        panels = layout["data_panels"]
        sections = panels if isinstance(panels, list) else panels.values()
        for section in sections:
            rows = section.get("rows", []) if isinstance(section, dict) else []
            for row in rows:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    label = str(row[0]).strip()
                    parsed = parse_number_and_unit(str(row[1]))
                    if parsed is not None:
                        extracted[label] = (parsed[0], parsed[1], str(layout_path))

    svg_path = sankey_dir / "overall.svg"
    if svg_path.is_file():
        try:
            tree = ET.parse(svg_path)
            texts = ["".join(elem.itertext()).strip() for elem in tree.iter() if elem.tag.endswith("text")]
            for idx in range(len(texts) - 1):
                label = texts[idx]
                if label in {"Peak grid import", "Peak grid export"} and label not in extracted:
                    parsed = parse_number_and_unit(texts[idx + 1])
                    if parsed is not None:
                        extracted[label] = (parsed[0], parsed[1], str(svg_path))
        except ET.ParseError:
            pass
    return extracted
