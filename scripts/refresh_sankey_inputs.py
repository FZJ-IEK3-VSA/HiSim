#!/usr/bin/env python3
"""Record the Sankey figure's inputs of finished runs under tests/sankey_inputs/<name>/, trimmed to what it reads.

Usage::

    python scripts/refresh_sankey_inputs.py <result dir> [<result dir> ...]

Each result directory becomes ``tests/sankey_inputs/<directory name>/`` with four small files: the ``overall`` view
of ``energy_sankey.json``, the keys of ``balance_report.json`` the figure reads (schema, step length and count,
verdicts, classes, undeclared components), the KPIs of ``all_kpis.json`` the caption and the metrics read, and the
energy system's name plus every component's ``power_in_watt`` from ``realized.energy_system.yaml``. The layout tests
render these recordings, so a change of the layout engine is checked without running a simulation.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml


class SankeyInputRecorder:
    """Trims the four input files of one result directory to what the Sankey figure reads and writes them."""

    #: Where the recordings go, relative to the repository root.
    TARGET = Path("tests") / "sankey_inputs"
    #: The balance report's keys the figure reads.
    BALANCE_KEYS = ("schema", "seconds_per_timestep", "timesteps", "verdict", "undeclared")
    #: The prefixes of the KPI names the figure reads.
    KPI_PREFIXES = (
        "Total energy from grid",
        "Total energy to grid",
        "Self-consumption rate of electricity",
        "Self-sufficiency rate of electricity",
        "Conditioned floor area",
    )

    @staticmethod
    def trimmed_balance(balance: Dict[str, Any]) -> Dict[str, Any]:
        """Return the balance report with only the keys the figure reads and each component's name, class and verdict."""
        result = {key: balance[key] for key in SankeyInputRecorder.BALANCE_KEYS if key in balance}
        result["components"] = [{"component": c["component"], "class": c["class"], "verdict": c["verdict"]} for c in balance.get("components", [])]
        return result

    @staticmethod
    def trimmed_kpis(document: Dict[str, Any]) -> Dict[str, Any]:
        """Return the KPI document with only the KPIs the figure reads, in the document's own nesting."""
        result: Dict[str, Any] = {}
        for building, categories in document.items():
            for category, entries in (categories or {}).items():
                for name, entry in (entries or {}).items():
                    if name.startswith(SankeyInputRecorder.KPI_PREFIXES):
                        result.setdefault(building, {}).setdefault(category, {})[name] = {"value": entry.get("value"), "unit": entry.get("unit")}
        return result

    @staticmethod
    def trimmed_realized(realized: Dict[str, Any]) -> Dict[str, Any]:
        """Return the realized record with only its name and every component's ``power_in_watt``."""
        components = {}
        for name, spec in (realized.get("components") or {}).items():
            config = (spec or {}).get("config") or {}
            if "power_in_watt" in config:
                components[name] = {"config": {"power_in_watt": config["power_in_watt"]}}
        return {"name": realized.get("name"), "components": components}

    @staticmethod
    def record(directory: Path, target_root: Path) -> Path:
        """Write the trimmed inputs of one result directory and return the recording's directory."""
        view_path = next(p for p in (directory / "energy_sankeys" / "energy_sankey.json", directory / "energy_sankey.json") if p.is_file())
        target = target_root / directory.name
        target.mkdir(parents=True, exist_ok=True)
        view = json.loads(view_path.read_text(encoding="utf-8"))
        (target / "energy_sankey.json").write_text(json.dumps({"overall": view["overall"]}, indent=1) + "\n", encoding="utf-8")
        balance = json.loads((directory / "balance_report.json").read_text(encoding="utf-8"))
        (target / "balance_report.json").write_text(json.dumps(SankeyInputRecorder.trimmed_balance(balance), indent=1) + "\n", encoding="utf-8")
        kpi_path = directory / "all_kpis.json"
        if kpi_path.is_file():
            kpis = json.loads(kpi_path.read_text(encoding="utf-8"))
            (target / "all_kpis.json").write_text(json.dumps(SankeyInputRecorder.trimmed_kpis(kpis), indent=1) + "\n", encoding="utf-8")
        realized_path = directory / "realized.energy_system.yaml"
        if realized_path.is_file():
            realized = yaml.safe_load(realized_path.read_text(encoding="utf-8"))
            (target / "realized.energy_system.yaml").write_text(yaml.safe_dump(SankeyInputRecorder.trimmed_realized(realized), sort_keys=True), encoding="utf-8")
        return target


def main(arguments: List[str]) -> int:
    """Record every result directory given; return 2 without arguments."""
    if not arguments:
        print(__doc__, file=sys.stderr)
        return 2
    for directory in arguments:
        print(SankeyInputRecorder.record(Path(directory), SankeyInputRecorder.TARGET))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
