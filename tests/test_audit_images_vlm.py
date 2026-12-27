"""Unit tests for Stage 2 local VLM chart auditor (scripts/audit_images_vlm.py)."""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest
import yaml

from scripts.audit_images_vlm import (
    PROMPT_VERSION,
    _extract_top_kpis,
    audit_images_directory,
    build_sidecar,
    classify_chart_family,
    compute_cache_key,
    discover_pngs,
    extract_json_object,
    load_ground_truth_context,
    main,
)

# Minimal valid 1x1 transparent PNG bytes.
_TINY_PNG_BYTES: bytes = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _create_mock_results(base_dir: Path) -> Path:
    """Populate a mock HiSim results folder with PNGs across all chart families and artifacts."""
    base_dir.mkdir(parents=True, exist_ok=True)
    (base_dir / "energy_sankeys").mkdir(exist_ok=True)
    (base_dir / "Building" / "TemperatureIndoorAir").mkdir(parents=True, exist_ok=True)

    (base_dir / "energy_sankeys" / "overall.png").write_bytes(_TINY_PNG_BYTES)
    (base_dir / "lifecycle_component_costs_greenfield_gross.png").write_bytes(_TINY_PNG_BYTES + b"lc")
    (base_dir / "overview_01_synchronized_carpets.png").write_bytes(_TINY_PNG_BYTES + b"ov")
    (base_dir / "Building" / "TemperatureIndoorAir" / "line.png").write_bytes(_TINY_PNG_BYTES + b"ln")

    (base_dir / "all_kpis.json").write_text(
        json.dumps(
            {
                "BUI1": {
                    "GENERAL": {
                        "Max power from grid": {"name": "Max power from grid", "value": 8.41, "unit": "kW"},
                        "Max power to grid": {"name": "Max power to grid", "value": 17.72, "unit": "kW"},
                        "Total energy from grid": {"name": "Total energy from grid", "value": 1496.9, "unit": "kWh"},
                        "PV production": {"name": "PV production", "value": 22381.7, "unit": "kWh"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (base_dir / "balance_report.json").write_text(json.dumps({"verdict": "closes"}), encoding="utf-8")
    (base_dir / "energy_sankeys" / "overall.layout.json").write_text(
        json.dumps({"warnings": [{"component": "dhw-DHWStorage", "kind": "unmet_dhw"}]}),
        encoding="utf-8",
    )
    (base_dir / "lifecycle_costs.json").write_text(
        json.dumps(
            {
                "greenfield_gross": {
                    "total_npv_in_euro": 79681.0,
                    "equivalent_annual_cost_in_euro": 5356.0,
                    "monthly_cost_year1_in_euro": 43.57,
                    "npv_by_category": {"INVESTMENT": 62197.0, "SUBSIDY": 0.0},
                    "subsidy_decisions": [],
                    "component_breakdowns": {
                        "heating-Buffer": {"investment_gross_in_euro": 5983.0, "total_npv_in_euro": 7043.0},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    (base_dir / "realized.energy_system.yaml").write_text(
        yaml.safe_dump(
            {
                "components": {
                    "Building": {"class": "hisim.components.building.Building", "config": {"absolute_conditioned_floor_area_in_m2": 121.2}},
                    "HeatDistributionController": {
                        "class": "hisim.components.heat_distribution_system.HeatDistributionController",
                        "config": {"heating_system": "FLOORHEATING", "cooling_enabled": False},
                    },
                    "HeatingCurveController": {
                        "class": "hisim.components.heating_curve.HeatingCurveController",
                        "config": {"emitter_design_supply_temperature_in_celsius": 35.0, "emitter_design_return_temperature_in_celsius": 28.0},
                    },
                    "pv-pv_system-PVSystem": {"class": "hisim.components.generic_pv_system.PVSystem", "config": {"power_in_watt": 22272.28}},
                }
            }
        ),
        encoding="utf-8",
    )
    df = pd.DataFrame(
        {
            "Building - TemperatureIndoorAir [C]": [18.5, 20.0, 21.5, 22.0],
            "heating-HeatPump - COP [-]": [3.2, 3.5, 3.8, 4.0],
        },
        index=pd.date_range("2021-01-01", periods=4, freq="15min"),
    )
    df.to_csv(base_dir / "all_results.csv")
    return base_dir


@pytest.mark.base
def test_png_discovery_globs_and_sidecar_families(tmp_path: Path) -> None:
    """Verify 100% deterministic PNG discovery, glob filtering, and chart-specific sidecar builders."""
    res_dir = _create_mock_results(tmp_path / "results")

    all_pngs = discover_pngs(res_dir)
    rels = [p.relative_to(res_dir).as_posix() for p in all_pngs]
    assert rels == [
        "Building/TemperatureIndoorAir/line.png",
        "energy_sankeys/overall.png",
        "lifecycle_component_costs_greenfield_gross.png",
        "overview_01_synchronized_carpets.png",
    ]

    filtered = discover_pngs(res_dir, include_globs=["energy_sankeys/*", "overview_*"], exclude_globs=["*carpets*"])
    assert [p.relative_to(res_dir).as_posix() for p in filtered] == ["energy_sankeys/overall.png"]

    assert classify_chart_family("energy_sankeys/overall.png") == "sankey_overall"
    assert classify_chart_family("lifecycle_component_costs_greenfield_gross.png") == "lifecycle"
    assert classify_chart_family("overview_01_synchronized_carpets.png") == "system_overview"
    assert classify_chart_family("Building/TemperatureIndoorAir/line.png") == "legacy_per_output"

    ctx = load_ground_truth_context(res_dir)
    sankey_sc = build_sidecar(ctx, res_dir / "energy_sankeys" / "overall.png")
    assert sankey_sc["kpis"]["max_power_from_grid_kw"] == pytest.approx(8.41)
    assert sankey_sc["cooling_enabled"] is False
    assert len(sankey_sc["layout_warnings"]) == 1

    lc_sc = build_sidecar(ctx, res_dir / "lifecycle_component_costs_greenfield_gross.png")
    assert lc_sc["perspective"] == "greenfield_gross"
    assert lc_sc["perspectives"]["greenfield_gross"]["total_npv_eur"] == pytest.approx(79681.0)
    assert "heating-Buffer" in lc_sc["component_npv_table"]

    ov_sc = build_sidecar(ctx, res_dir / "overview_01_synchronized_carpets.png")
    assert ov_sc["realized_system"]["emitter_design_supply_c"] == pytest.approx(35.0)
    assert "Building - TemperatureIndoorAir [C]" in ov_sc["csv_column_stats"]

    legacy_sc = build_sidecar(ctx, res_dir / "Building" / "TemperatureIndoorAir" / "line.png")
    assert legacy_sc["component"] == "Building"
    assert legacy_sc["output"] == "TemperatureIndoorAir"
    assert legacy_sc["csv_column_stats"]["Building - TemperatureIndoorAir [C]"]["min"] == pytest.approx(18.5)


@pytest.mark.base
def test_cache_key_and_json_extraction() -> None:
    """Verify SHA-256 content key sensitivity and fenced/raw JSON extraction."""
    k1 = compute_cache_key(b"img", '{"a":1}', PROMPT_VERSION, "deepseek-v4.1")
    k2 = compute_cache_key(b"img", '{"a":1}', PROMPT_VERSION, "deepseek-v4.1")
    k3 = compute_cache_key(b"img", '{"a":2}', PROMPT_VERSION, "deepseek-v4.1")
    k4 = compute_cache_key(b"img", '{"a":1}', PROMPT_VERSION, "other-model")
    assert k1 == k2
    assert k1 != k3
    assert k1 != k4

    fenced = 'Here is the audit:\n```json\n{"verdict": "pass", "highest_severity": "none", "findings": []}\n```'
    assert extract_json_object(fenced)["verdict"] == "pass"


@pytest.mark.base
def test_local_mock_vllm_server_caching_and_error_handling(tmp_path: Path) -> None:
    """Verify multimodal OpenAI payload format, SHA-256 caching, and graceful error handling."""
    res_dir = _create_mock_results(tmp_path / "results")
    cache_dir = tmp_path / "cache"
    received_requests: List[Dict[str, Any]] = []
    call_counter = {"count": 0}
    lock = threading.Lock()

    class _MockVllmHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002  # pylint: disable=redefined-builtin
            return

        def do_POST(self) -> None:  # pylint: disable=invalid-name
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            with lock:
                received_requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                call_counter["count"] += 1
            user_text = body["messages"][1]["content"][0]["text"]
            if "overall.png" in user_text:
                content = (
                    '```json\n'
                    '{"verdict": "fail", "highest_severity": "P0", "findings": ['
                    '{"severity": "P0", "category": "unit_or_value_mismatch", '
                    '"summary": "Peak grid import shows 0.01 kW instead of 8.41 kW", '
                    '"quoted_text": "Peak grid import: 0.01 kW", '
                    '"expected_vs_observed": "8.41 kW vs 0.01 kW", '
                    '"location": "bottom-left table"}]}\n```'
                )
            elif "overview_01" in user_text:
                # Deliberately return invalid non-JSON to verify clean error handling without crashing batch.
                content = "NOT VALID JSON AT ALL"
            else:
                content = json.dumps({"verdict": "pass", "highest_severity": "none", "findings": []})

            resp_bytes = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)

    server = HTTPServer(("127.0.0.1", 0), _MockVllmHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}/v1"
        report1 = audit_images_directory(
            res_dir,
            base_url=base_url,
            model="deepseek-v4.1",
            api_key="TEST_KEY",
            concurrency=2,
            cache_dir=cache_dir,
            timeout=10.0,
            max_retries=0,
        )
        assert report1["summary"]["total_images"] == 4
        assert report1["summary"]["passed"] == 2
        assert report1["summary"]["failed"] == 1
        assert report1["summary"]["errors"] == 1
        assert report1["summary"]["cache_hits"] == 0

        # Validate multimodal OpenAI payload shape on captured requests.
        sample = received_requests[0]
        assert sample["path"] == "/v1/chat/completions"
        assert sample["auth"] == "Bearer TEST_KEY"
        user_parts = sample["body"]["messages"][1]["content"]
        assert user_parts[0]["type"] == "text"
        assert user_parts[1]["type"] == "image_url"
        assert user_parts[1]["image_url"]["url"].startswith("data:image/png;base64,")

        # Second run hits SHA-256 cache for the 3 valid images (only the uncached error image retries).
        before_second = call_counter["count"]
        report2 = audit_images_directory(
            res_dir,
            base_url=base_url,
            model="deepseek-v4.1",
            api_key="TEST_KEY",
            concurrency=2,
            cache_dir=cache_dir,
            timeout=10.0,
            max_retries=0,
        )
        assert report2["summary"]["cache_hits"] == 3
        assert call_counter["count"] - before_second == 1
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.base
def test_dry_run_cli_writes_payloads_without_network(tmp_path: Path) -> None:
    """Verify --dry-run discovers 100% of PNGs and writes sidecars/prompts without contacting vLLM."""
    res_dir = _create_mock_results(tmp_path / "results")
    out_json = tmp_path / "vlm_dry_run.json"
    rc = main(["--results-dir", str(res_dir), "--dry-run", "--out", str(out_json)])
    assert rc == 0
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["dry_run"] is True
    assert data["summary"]["total_images"] == 4
    assert data["summary"]["dry_run"] == 4
    assert all("sidecar" in img and "user_prompt" in img for img in data["images"])


@pytest.mark.base
def test_the_top_kpis_are_the_buildings_totals_and_not_those_of_one_device(tmp_path: Path) -> None:
    """Catches one array's or battery's KPI, or the ratio named after the PV production, shown as the building's value."""
    entries = {
        "Rooftop PV": {"PV production (East)": 6.0, "PV production (West)": 4.0},
        "Battery": {"Battery charging energy": 5.0, "Battery charging energy (Battery1)": 3.0, "Battery charging energy (Battery2)": 2.0},
        "General": {"PV production": 10.0, "Ratio between PV production and total consumption": 47.0},
    }
    document = {
        tag: {key: {"name": key.partition(" (")[0], "value": value, "unit": "kWh"} for key, value in items.items()}
        for tag, items in entries.items()
    }
    (tmp_path / "all_kpis.json").write_text(json.dumps({"BUI1": document}), encoding="utf-8")

    assert _extract_top_kpis(load_ground_truth_context(tmp_path)) == {"pv_production_kwh": 10.0, "battery_charge_kwh": 5.0}
