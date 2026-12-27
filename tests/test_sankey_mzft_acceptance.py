"""Acceptance tests for epic acceptance bead hisim-mzft and D13/report integration (2d7a).

Verifies for both a heat-pump twin and a gas-boiler twin that:
- balance_report.json (schema 7) closes with 0 undeclared components and 0 closing errors;
- energy_sankey.json contains complete electricity, heat and overall views with 0 undeclared nodes;
- plotly overall.html is retired (spec D13) while per-carrier plotly HTMLs remain;
- PLOT_SANKEY writes matplotlib overall.{png,pdf,svg,layout.json} with 0 layout faults and 0 overlaps.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from hisim.energy_system.executor import run_energy_system

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.extendedbase2
@pytest.mark.parametrize(
    ("twin_file", "expected_carriers"),
    [
        (
            "household_heatpump_building_sizer.composed.energy_system.yaml",
            {"electricity", "space_heating_heat", "domestic_hot_water_heat", "ambient_heat"},
        ),
        (
            "household_gas_building_sizer.composed.energy_system.yaml",
            {"electricity", "space_heating_heat", "domestic_hot_water_heat", "natural_gas"},
        ),
    ],
)
def test_twin_writes_complete_sankeys_with_no_undeclared_nodes_and_zero_layout_faults(
    tmp_path: Path, twin_file: str, expected_carriers: set[str]
) -> None:
    """Both the heat-pump twin and gas-boiler twin close with 0 undeclared nodes and clean matplotlib Sankeys."""
    raw = (REPO_ROOT / "energy_systems" / twin_file).read_text(encoding="utf-8")
    es_path = tmp_path / twin_file
    es_path.write_text(raw.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    sp_path = tmp_path / "one_week_sankey.simulation.yaml"
    sp_path.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-01-01T00:00:00",
                "end_date": "2021-01-08T00:00:00",
                "seconds_per_timestep": 900,
                "country": "DE",
                "logging_level": 3,
                "post_processing_options": ["COMPUTE_KPIS", "PLOT_SANKEY"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "results"
    run_energy_system(es_path, sp_path, result_directory=str(out_dir))

    report: Dict[str, Any] = json.loads((out_dir / "balance_report.json").read_text(encoding="utf-8"))
    assert report["schema"] == "hisim.energy_balance/7"
    assert report["verdict"] == "closes"
    assert report["undeclared"] == []
    assert all(entry["verdict"] == "closes" for entry in report["components"])

    sankey_dir = out_dir / "energy_sankeys"
    diagrams: Dict[str, Any] = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert {"overall", *expected_carriers} <= set(diagrams)
    for view_name in ("overall", "electricity", "space_heating_heat"):
        nodes = diagrams[view_name]["nodes"]
        assert not [n for n in nodes if n["kind"] == "undeclared"], f"Undeclared node in {view_name}"
        assert not [n for n in nodes if n["name"] == "unaccounted"], f"Unaccounted node in {view_name}"

    # Spec D13: plotly overall.html is retired; per-carrier plotly HTMLs remain alongside matplotlib overall.*
    assert not (sankey_dir / "overall.html").exists()
    assert (sankey_dir / "electricity.html").exists()
    assert (sankey_dir / "space_heating_heat.html").exists()

    # Matplotlib Sankey outputs exist and have zero faults / zero overlaps.
    for ext in ("png", "pdf", "svg", "layout.json"):
        assert (sankey_dir / f"overall.{ext}").exists(), f"Missing overall.{ext}"
    assert not (sankey_dir / "overall.layout_error.json").exists()
    layout_doc = json.loads((sankey_dir / "overall.layout.json").read_text(encoding="utf-8"))
    assert layout_doc["faults"] == []
    assert layout_doc["overlaps"] == []
