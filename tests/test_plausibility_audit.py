"""Unit tests for Stage 1 deterministic plausibility audit runner (scripts/plausibility_audit.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from scripts.plausibility_audit import (
    SCENARIOS,
    ScenarioSpec,
    audit_results_dir,
    build_arg_parser,
    check_lifecycle_cost_eligibility,
    compare_audit_results,
    discover_shipped_scenarios,
    main,
    prepare_scenario_yaml,
    render_markdown_report,
    write_audit_json,
)
from scripts.plausibility_audit_lib.checks_p0 import check_cross_file_consistency
from scripts.plausibility_audit_lib.models import Finding


def _write_clean_fixture(base_dir: Path, *, csv_dir: Optional[Path] = None) -> Path:
    """Create a synthetic HiSim results directory that passes every P0 and P1 check."""
    base_dir.mkdir(parents=True, exist_ok=True)
    target_csv_dir = csv_dir if csv_dir is not None else base_dir
    target_csv_dir.mkdir(parents=True, exist_ok=True)
    (base_dir / "energy_sankeys").mkdir(exist_ok=True)

    n_steps = 96
    index = pd.date_range("2021-01-01 00:00:00", periods=n_steps, freq="15min")

    # 3 clean SH runs of 8 steps (120 min each) -> median 120 min >= 30 min.
    sh_flow = np.zeros(n_steps)
    sh_flow[8:16] = 0.25
    sh_flow[32:40] = 0.25
    sh_flow[64:72] = 0.25

    dhw_flow = np.zeros(n_steps)
    dhw_flow[20:24] = 0.15

    df = pd.DataFrame(
        {
            "Building - TemperatureIndoorAir [C]": np.full(n_steps, 20.5),
            "HeatDistributionSystem - EffectiveSupplyTemperatureInCelsius [C]": np.full(n_steps, 33.0),
            "HeatDistributionSystem - HeatDeliveredInWatt [W]": np.where(sh_flow > 0, 4000.0, 0.0),
            "HeatDistributionSystem - WaterTemperatureDifference [C]": np.where(sh_flow > 0, 6.5, 0.0),
            "dhw-DHWStorage - WaterTemperatureAtEndOfStepInCelsius [C]": np.full(n_steps, 52.0),
            "heating-HeatPump - TemperatureOutputDHW [C]": np.where(dhw_flow > 0, 58.0, 20.0),
            "heating-HeatPump - MassFlowOutputDHW [kg/s]": dhw_flow,
            "heating-HeatPump - MassFlowOutputSH [kg/s]": sh_flow,
            "heating-HeatPump - DefrostTimeInSeconds [s]": np.zeros(n_steps),
            "heating-HeatPump - DefrostEvents [-]": np.zeros(n_steps),
        },
        index=index,
    )
    df.to_csv(target_csv_dir / "all_results.csv")

    df_m = pd.DataFrame(
        {
            "heating-HeatPump - COP [-]": [3.2, 3.4, 3.8, 4.1, 4.3, 4.0, 0.0, 0.0, 4.2, 3.9, 3.5, 3.1],
        },
        index=[f"2021-{m:02d}" for m in range(1, 13)],
    )
    df_m.to_csv(target_csv_dir / "all_results_monthly.csv")

    balance: Dict[str, Any] = {
        "schema": 1,
        "seconds_per_timestep": 900,
        "timesteps": n_steps,
        "verdict": "closes",
        "loop_faults": [],
        "unlinked": [],
        "unmetered": [],
        "undeclared": [],
        "meters": [{"meter": "grid-ElectricityMeter", "verdict": "agrees", "failing_steps": 0}],
        "components": [
            {
                "component": "heating-HeatPump",
                "class": "MoreAdvancedHeatPumpHPLib",
                "verdict": "closes",
                "consumption_kwh": 3000.0,
                "production_kwh": 11400.0,
                "loss_kwh": 100.0,
                "residual_percent": 1e-7,
            },
            {
                "component": "heating-Buffer",
                "class": "SimpleHotWaterStorage",
                "verdict": "closes",
                "consumption_kwh": 11400.0,
                "production_kwh": 11050.0,
                "loss_kwh": 350.0,
                "residual_percent": 1e-8,
            },
            {
                "component": "HeatDistributionSystem",
                "class": "HeatDistribution",
                "verdict": "closes",
                "consumption_kwh": 11050.0,
                "production_kwh": 11050.0,
                "loss_kwh": 0.0,
                "residual_percent": 0.0,
            },
            {
                "component": "battery-battery-Battery",
                "class": "Battery",
                "verdict": "closes",
                "consumption_kwh": 2200.0,
                "production_kwh": 1950.0,
                "loss_kwh": 250.0,
                "residual_percent": 1e-8,
            },
        ],
    }
    (base_dir / "balance_report.json").write_text(json.dumps(balance, indent=2), encoding="utf-8")

    kpis: Dict[str, Any] = {
        "BUI1": {
            "GENERAL": {
                "Total energy from grid (grid-ElectricityMeter)": {"name": "Total energy from grid (grid-ElectricityMeter)", "value": 2000.0, "unit": "kWh"},
                "Max power from grid (grid-ElectricityMeter)": {"name": "Max power from grid (grid-ElectricityMeter)", "value": 8.40, "unit": "kW"},
                "Max power to grid (grid-ElectricityMeter)": {"name": "Max power to grid (grid-ElectricityMeter)", "value": 9.20, "unit": "kW"},
                "Residents' electricity consumption from grid (Household)": {
                    "name": "Residents' electricity consumption from grid (Household)",
                    "value": 800.0,
                    "unit": "kWh",
                },
                "Space heating heat pump electricity from grid (heating-HeatPump)": {
                    "name": "Space heating heat pump electricity from grid (heating-HeatPump)",
                    "value": 900.0,
                    "unit": "kWh",
                },
                "Domestic hot water heat pump electricity from grid (heating-HeatPump)": {
                    "name": "Domestic hot water heat pump electricity from grid (heating-HeatPump)",
                    "value": 300.0,
                    "unit": "kWh",
                },
                "Standby heat loss of Hot water storage (heating-Buffer)": {
                    "name": "Standby heat loss of Hot water storage (heating-Buffer)",
                    "value": 351.0,
                    "unit": "kWh",
                },
                "Battery losses": {"name": "Battery losses", "value": 252.0, "unit": "kWh"},
                "Battery discharging energy": {"name": "Battery discharging energy", "value": 1950.0, "unit": "kWh"},
                "Residents' total electricity consumption (Household)": {"name": "Residents' total electricity consumption (Household)", "value": 3650.0, "unit": "kWh"},
                "Heating output energy of SH heat pump (heating-HeatPump)": {
                    "name": "Heating output energy of SH heat pump (heating-HeatPump)",
                    "value": 11400.0,
                    "unit": "kWh",
                },
                "Electrical input energy for heating of SH heat pump (heating-HeatPump)": {
                    "name": "Electrical input energy for heating of SH heat pump (heating-HeatPump)",
                    "value": 3000.0,
                    "unit": "kWh",
                },
                "Seasonal performance factor of SH heat pump (heating-HeatPump)": {
                    "name": "Seasonal performance factor of SH heat pump (heating-HeatPump)",
                    "value": 3.80,
                    "unit": "-",
                },
                "Heating output energy of DHW heat pump (heating-HeatPump)": {
                    "name": "Heating output energy of DHW heat pump (heating-HeatPump)",
                    "value": 2400.0,
                    "unit": "kWh",
                },
                "DHW heat pump total electricity consumption (heating-HeatPump)": {
                    "name": "DHW heat pump total electricity consumption (heating-HeatPump)",
                    "value": 800.0,
                    "unit": "kWh",
                },
                "Residents' total warm water energy consumption (Household)": {
                    "name": "Residents' total warm water energy consumption (Household)",
                    "value": 2200.0,
                    "unit": "kWh",
                },
                "Unmet DHW heat demand (dhw-DHWStorage)": {"name": "Unmet DHW heat demand (dhw-DHWStorage)", "value": 5.0, "unit": "kWh"},
                "Number of cycles of heat pump (heating-HeatPump)": {"name": "Number of cycles of heat pump (heating-HeatPump)", "value": 600.0, "unit": "-"},
                "Total energy self-sufficiency rate": {"name": "Total energy self-sufficiency rate", "value": 65.0, "unit": "%"},
                "Total gas demand from grid": {"name": "Total gas demand from grid", "value": 15000.0, "unit": "kWh"},
            }
        }
    }
    (base_dir / "all_kpis.json").write_text(json.dumps(kpis, indent=2), encoding="utf-8")

    svg = """<svg xmlns="http://www.w3.org/2000/svg">
    <g><text>Peak grid import</text></g><g><text>8.40 kW</text></g>
    <g><text>Peak grid export</text></g><g><text>9.20 kW</text></g>
    </svg>"""
    (base_dir / "energy_sankeys" / "overall.svg").write_text(svg, encoding="utf-8")
    (base_dir / "energy_sankeys" / "overall.layout.json").write_text(json.dumps({"schema": 1, "warnings": []}), encoding="utf-8")

    realized = {
        "components": {
            "Building": {"class": "hisim.components.building.Building", "config": {"roof_area_in_m2": 160.0}},
            "pv-pv_system-PVSystem": {"class": "hisim.components.generic_pv_system.PVSystem", "config": {"power_in_watt": 10000.0, "azimuth": 180.0, "tilt": 30.0}},
            "battery-battery-Battery": {"class": "hisim.components.advanced_battery_bslib.Battery", "config": {"custom_battery_capacity_generic_in_kilowatt_hour": 8.0}},
            "heating-Buffer": {
                "class": "hisim.components.simple_water_storage.SimpleHotWaterStorage",
                "config": {"heat_transfer_coefficient_in_watt_per_m2_per_kelvin": 0.6},
            },
            "heating-HeatPump": {
                "class": "hisim.components.more_advanced_heat_pump.MoreAdvancedHeatPumpHPLib",
                "config": {"refrigerant": "R290", "maximal_dhw_supply_temperature_in_celsius": 75.0},
            },
            "HeatDistributionController": {
                "class": "hisim.components.heat_distribution_system.HeatDistributionController",
                "config": {"heating_system": "FLOORHEATING", "cooling_enabled": False},
            },
            "HeatingCurveController": {
                "class": "hisim.components.heating_curve.HeatingCurveController",
                "config": {"emitter_design_supply_temperature_in_celsius": 35.0},
            },
        }
    }
    (base_dir / "realized.energy_system.yaml").write_text(yaml.safe_dump(realized, sort_keys=False), encoding="utf-8")

    econ = {
        "simulated_period_fraction": 1.0,
        "cost_facts": [
            {"subject": "heating-Buffer", "facts": {"size": 300.0, "size_unit": "liter"}},
            {"subject": "dhw-DHWStorage", "facts": {"size": 250.0, "size_unit": "liter"}},
            {"subject": "control-EMS", "facts": {"size": 1.0, "size_unit": "unit"}},
            {"subject": "battery-battery-Battery", "facts": {"size": 8.0, "size_unit": "kWh"}},
            {"subject": "heating-HeatPump", "facts": {"size": 8.0, "size_unit": "kW"}},
            {"subject": "pv-pv_system-PVSystem", "facts": {"size": 10.0, "size_unit": "kWp"}},
        ],
        "subsidy_context": {
            "building": {"construction_year": 1978, "heated_floor_area_in_m2": 121.2},
        },
    }
    (base_dir / "economic_inputs.json").write_text(json.dumps(econ, indent=2), encoding="utf-8")

    lc = {
        "greenfield_gross": {
            "total_npv_in_euro": 55000.0,
            "npv_by_category": {"INVESTMENT": 45000.0, "ENERGY": 10000.0},
            "component_breakdowns": {
                "heating-Buffer": {"subject_kind": "COMPONENT", "investment_gross_in_euro": 1800.0, "annual_cost_series_nominal_in_euro": [1800.0, 18.0]},
                "dhw-DHWStorage": {"subject_kind": "COMPONENT", "investment_gross_in_euro": 1600.0, "annual_cost_series_nominal_in_euro": [1600.0, 16.0]},
                "control-EMS": {"subject_kind": "COMPONENT", "investment_gross_in_euro": 800.0, "annual_cost_series_nominal_in_euro": [800.0, 8.0]},
                "battery-battery-Battery": {"subject_kind": "COMPONENT", "investment_gross_in_euro": 4500.0, "annual_cost_series_nominal_in_euro": [4500.0, 45.0]},
                "heating-HeatPump": {"subject_kind": "COMPONENT", "investment_gross_in_euro": 24000.0, "annual_cost_series_nominal_in_euro": [24000.0, 240.0]},
                "pv-pv_system-PVSystem": {"subject_kind": "COMPONENT", "investment_gross_in_euro": 13000.0, "annual_cost_series_nominal_in_euro": [13000.0, 130.0]},
            },
        },
        "greenfield_net": {
            "parameters": {"apply_subsidies": True},
            "total_npv_in_euro": 45000.0,
            "npv_by_category": {"SUBSIDY": -10000.0},
            "subsidy_decisions": [{"program": "BEG", "amount": 10000.0}],
        },
    }
    (base_dir / "lifecycle_costs.json").write_text(json.dumps(lc, indent=2), encoding="utf-8")
    return base_dir


@pytest.mark.base
def test_clean_fixture_passes_all_checks(tmp_path: Path) -> None:
    """A well-formed passing fixture produces zero P0 and zero P1 findings."""
    res_dir = _write_clean_fixture(tmp_path / "results", csv_dir=tmp_path / "results_csv")
    result = audit_results_dir(res_dir, csv_dir=tmp_path / "results_csv", scenario_id="S1")
    assert result.p0_count == 0, [f.summary for f in result.findings]
    assert result.p1_count == 0, [f.summary for f in result.findings]
    assert all(status == "PASS" for status in result.family_status.values())


@pytest.mark.base
def test_p0_balance_integrity_and_dead_outputs(tmp_path: Path) -> None:
    """Detect balance failure, NaN/Inf, dead DefrostEvents, and cooling leakage."""
    res_dir = _write_clean_fixture(tmp_path / "results")

    bal = json.loads((res_dir / "balance_report.json").read_text(encoding="utf-8"))
    bal["verdict"] = "fails"
    bal["loop_faults"] = [{"loop": "bad"}]
    bal["unmetered"] = {"enforced": True, "ports": [{"component": "Orphan"}]}
    bal["components"][0]["residual_percent"] = 0.5
    bal["meters"][0]["failing_steps"] = 3
    (res_dir / "balance_report.json").write_text(json.dumps(bal), encoding="utf-8")

    df = pd.read_csv(res_dir / "all_results.csv", index_col=0)
    df.iloc[0, 0] = np.nan
    df.iloc[1, 1] = np.inf
    df["heating-HeatPump - DefrostTimeInSeconds [s]"] = 60.0
    df.to_csv(res_dir / "all_results.csv")
    (res_dir / "energy_sankeys" / "cooling.html").write_text("<html></html>", encoding="utf-8")

    result = audit_results_dir(res_dir)
    ids = {f.check_id for f in result.findings if f.severity == "P0"}
    assert "balance_verdict" in ids
    assert "balance_loop_faults" in ids
    assert "balance_unmetered" in ids
    assert "balance_component_closure" in ids
    assert "balance_meter_agreement" in ids
    assert "csv_nan_values" in ids
    assert "csv_inf_values" in ids
    assert "dead_defrost_events" in ids
    assert "spurious_cooling_sankey" in ids


@pytest.mark.base
def test_p0_cross_file_kpi_sankey_and_monthly_cop(tmp_path: Path) -> None:
    """Detect EMS import sum bug, buffer/battery mismatches, 1000x Sankey bug, monthly COP<1, and KPI typo."""
    res_dir = _write_clean_fixture(tmp_path / "results")

    kpis = json.loads((res_dir / "all_kpis.json").read_text(encoding="utf-8"))
    grp = kpis["BUI1"]["GENERAL"]
    grp["Residents' electricity consumption from grid (Household)"]["value"] = 2500.0
    grp["Standby heat loss of Hot water storage (heating-Buffer)"]["value"] = 410.0
    grp["Battery losses"]["value"] = 200.0
    grp["Total energy self-suffiency rate"] = {"name": "Total energy self-suffiency rate", "value": 65.0, "unit": "%"}
    grp["PV production"] = {"name": "PV production", "value": -5.0, "unit": "kWh"}
    (res_dir / "all_kpis.json").write_text(json.dumps(kpis), encoding="utf-8")

    # 1000x Sankey peak error in SVG.
    svg = """<svg xmlns="http://www.w3.org/2000/svg">
    <g><text>Peak grid import</text></g><g><text>0.01 kW</text></g>
    <g><text>Peak grid export</text></g><g><text>0.01 kW</text></g>
    </svg>"""
    (res_dir / "energy_sankeys" / "overall.svg").write_text(svg, encoding="utf-8")

    df_m = pd.read_csv(res_dir / "all_results_monthly.csv", index_col=0)
    df_m.iloc[6, 0] = 0.19
    df_m.to_csv(res_dir / "all_results_monthly.csv")

    result = audit_results_dir(res_dir)
    ids = {f.check_id for f in result.findings if f.severity == "P0"}
    assert "ems_grid_import_mismatch" in ids
    assert "buffer_standby_loss_mismatch" in ids
    assert "battery_loss_mismatch" in ids
    assert "sankey_peak_grid_import_mismatch" in ids
    assert "sankey_peak_grid_export_mismatch" in ids
    assert "monthly_cop_below_one" in ids
    assert "kpi_spelling_typo" in ids
    assert "kpi_negative_energy" in ids


@pytest.mark.base
def test_p1_sizing_comfort_and_economics_detectors(tmp_path: Path) -> None:
    """Detect all P1 sizing, thermal comfort, hydronics, DHW, cycling, economics, and subsidy defects."""
    res_dir = _write_clean_fixture(tmp_path / "results")

    # Sizing defects: huge PV (>55% roof), oversized battery (low EFC), poor buffer U-value, bad SPF.
    ry = yaml.safe_load((res_dir / "realized.energy_system.yaml").read_text(encoding="utf-8"))
    ry["components"]["pv-pv_system-PVSystem"]["config"]["power_in_watt"] = 25000.0
    ry["components"]["battery-battery-Battery"]["config"]["custom_battery_capacity_generic_in_kilowatt_hour"] = 20.0
    ry["components"]["heating-Buffer"]["config"]["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"] = 2.0
    (res_dir / "realized.energy_system.yaml").write_text(yaml.safe_dump(ry), encoding="utf-8")

    bal = json.loads((res_dir / "balance_report.json").read_text(encoding="utf-8"))
    bal["components"][1]["loss_kwh"] = 900.0  # >5% of 11050 kWh SH
    bal["components"].append(
        {
            "component": "GasBoiler",
            "class": "GenericBoiler",
            "verdict": "closes",
            "residual_percent": 0.0,
            "carriers": {"gas": {"consumption_kwh": 1000.0}, "space_heating_heat": {"production_kwh": 500.0}},
        }
    )
    (res_dir / "balance_report.json").write_text(json.dumps(bal), encoding="utf-8")

    kpis = json.loads((res_dir / "all_kpis.json").read_text(encoding="utf-8"))
    grp = kpis["BUI1"]["GENERAL"]
    grp["Standby heat loss of Hot water storage (heating-Buffer)"]["value"] = 900.0
    grp["Seasonal performance factor of SH heat pump (heating-HeatPump)"]["value"] = 1.5
    grp["Heating output energy of DHW heat pump (heating-HeatPump)"]["value"] = 1200.0  # SPF_dhw = 1.5
    grp["Unmet DHW heat demand (dhw-DHWStorage)"]["value"] = 100.0  # >1%
    grp["Number of cycles of heat pump (heating-HeatPump)"]["value"] = 3500.0
    (res_dir / "all_kpis.json").write_text(json.dumps(kpis), encoding="utf-8")

    # Comfort & cycling defects: 300 steps -> 75h cold indoor, >50h above design supply, >12K UFH dT, >50h cold DHW, >50h HP DHW >65C, 15min runs.
    n_steps = 300
    index = pd.date_range("2021-01-01 00:00:00", periods=n_steps, freq="15min")
    bal["timesteps"] = n_steps
    (res_dir / "balance_report.json").write_text(json.dumps(bal), encoding="utf-8")
    sh_short = np.zeros(n_steps)
    sh_short[::4] = 0.25  # 1-step (15 min) runs
    df = pd.DataFrame(
        {
            "Building - TemperatureIndoorAir [C]": np.full(n_steps, 16.0),
            "HeatDistributionSystem - EffectiveSupplyTemperatureInCelsius [C]": np.full(n_steps, 41.0),
            "HeatDistributionSystem - HeatDeliveredInWatt [W]": np.full(n_steps, 4000.0),
            "HeatDistributionSystem - WaterTemperatureDifference [C]": np.full(n_steps, 18.0),
            "dhw-DHWStorage - WaterTemperatureAtEndOfStepInCelsius [C]": np.full(n_steps, 35.0),
            "heating-HeatPump - TemperatureOutputDHW [C]": np.full(n_steps, 70.0),
            "heating-HeatPump - MassFlowOutputDHW [kg/s]": np.full(n_steps, 0.15),
            "heating-HeatPump - MassFlowOutputSH [kg/s]": sh_short,
        },
        index=index,
    )
    df.to_csv(res_dir / "all_results.csv")

    # Economics & subsidy defects.
    econ = json.loads((res_dir / "economic_inputs.json").read_text(encoding="utf-8"))
    econ["subsidy_context"]["building"]["construction_year"] = None
    (res_dir / "economic_inputs.json").write_text(json.dumps(econ), encoding="utf-8")
    lc = json.loads((res_dir / "lifecycle_costs.json").read_text(encoding="utf-8"))
    bd = lc["greenfield_gross"]["component_breakdowns"]
    bd["heating-Buffer"]["investment_gross_in_euro"] = 5500.0
    bd["control-EMS"]["investment_gross_in_euro"] = 3500.0
    bd["control-EMS"]["annual_cost_series_nominal_in_euro"] = [3500.0, 100.0]
    bd["battery-battery-Battery"]["annual_cost_series_nominal_in_euro"] = [4500.0, 200.0]
    bd["heating-HeatPump"]["investment_gross_in_euro"] = 10000.0
    bd["pv-pv_system-PVSystem"]["investment_gross_in_euro"] = 7000.0
    lc["greenfield_net"]["npv_by_category"] = {"SUBSIDY": 0.0}
    lc["greenfield_net"]["subsidy_decisions"] = []
    (res_dir / "lifecycle_costs.json").write_text(json.dumps(lc), encoding="utf-8")

    result = audit_results_dir(res_dir)
    ids = {f.check_id for f in result.findings if f.severity == "P1"}
    expected_p1 = {
        "pv_area_exceeds_single_slope",
        "battery_efc_out_of_band",
        "battery_oversized_vs_load",
        "buffer_high_u_value",
        "buffer_standby_loss_high",
        "hp_spf_sh_out_of_band",
        "hp_spf_dhw_out_of_band",
        "boiler_efficiency_out_of_band",
        "indoor_temp_below_17_5c",
        "indoor_hours_below_18c",
        "emitter_above_design_supply",
        "emitter_max_delta_t_exceeded",
        "dhw_hours_below_40c",
        "hp_dhw_supply_above_65c",
        "dhw_unmet_above_1pct",
        "hp_short_cycling_duration",
        "hp_excessive_starts",
        "tank_unit_capex_high",
        "hems_capex_high",
        "hems_maintenance_high",
        "battery_maintenance_high",
        "hp_unit_capex_out_of_band",
        "pv_unit_capex_out_of_band",
        "subsidy_context_null_building_fields",
    }
    missing = expected_p1 - ids
    assert not missing, f"Missing expected P1 detectors: {missing}"


@pytest.mark.base
def test_delta_mode_vlm_merge_and_cli_exit_code(tmp_path: Path) -> None:
    """Verify --compare-to delta flags (>5% / >1K), --vlm-report merge, and --fail-on-p0 exit code."""
    base_dir = _write_clean_fixture(tmp_path / "base")
    curr_dir = _write_clean_fixture(tmp_path / "curr")

    # Introduce >5% NPV shift and >1 K indoor temp shift in curr_dir.
    lc = json.loads((curr_dir / "lifecycle_costs.json").read_text(encoding="utf-8"))
    lc["greenfield_gross"]["total_npv_in_euro"] = 62000.0
    (curr_dir / "lifecycle_costs.json").write_text(json.dumps(lc), encoding="utf-8")

    df = pd.read_csv(curr_dir / "all_results.csv", index_col=0)
    df["Building - TemperatureIndoorAir [C]"] = 19.0
    df.to_csv(curr_dir / "all_results.csv")

    base_res = audit_results_dir(base_dir, scenario_id="baseline")
    curr_res = audit_results_dir(curr_dir, scenario_id="S1")
    deltas = compare_audit_results(base_res, curr_res)
    flagged = {d.metric: d for d in deltas if d.flagged}
    assert "npv:greenfield_gross.total" in flagged
    assert "indoor_temp_min_c" in flagged

    # VLM merge + CLI check.
    vlm_path = tmp_path / "audit_vlm.json"
    vlm_payload = {
        "images": [
            {
                "image_path": "energy_sankeys/overall.png",
                "verdict": "fail",
                "highest_severity": "P0",
                "findings": [
                    {
                        "severity": "P0",
                        "category": "unit_or_value_mismatch",
                        "summary": "Peak grid import shows 0.01 kW instead of 8.40 kW",
                        "quoted_text": "Peak grid import: 0.01 kW",
                        "expected_vs_observed": "8.40 kW vs 0.01 kW",
                        "location": "bottom-left table",
                    }
                ],
            }
        ]
    }
    vlm_path.write_text(json.dumps(vlm_payload), encoding="utf-8")

    out_dir = tmp_path / "out"
    rc = main(["--results-dir", str(curr_dir), "--compare-to", str(base_dir), "--vlm-report", str(vlm_path), "--out-dir", str(out_dir), "--fail-on-p0"])
    assert rc == 0  # Deterministic P0 == 0
    report_md = (out_dir / "AUDIT_REPORT.md").read_text(encoding="utf-8")
    assert "Base-vs-Tip Deltas" in report_md
    assert "Peak grid import shows 0.01 kW" in report_md
    assert (out_dir / "audit_deterministic.json").is_file()

    # Inject a deterministic P0 and verify --fail-on-p0 returns 1.
    bal = json.loads((curr_dir / "balance_report.json").read_text(encoding="utf-8"))
    bal["verdict"] = "fails"
    (curr_dir / "balance_report.json").write_text(json.dumps(bal), encoding="utf-8")
    rc_fail = main(["--results-dir", str(curr_dir), "--out-dir", str(out_dir), "--fail-on-p0"])
    assert rc_fail == 1


@pytest.mark.base
def test_prepare_scenario_yaml_all_five_scenarios(tmp_path: Path) -> None:
    """Every curated scenario S1-S5 resolves to a real composed YAML and applies expected overrides."""
    assert set(SCENARIOS.keys()) == {"S1", "S2", "S3", "S4", "S5"}
    for sid, spec in SCENARIOS.items():
        out = prepare_scenario_yaml(spec, tmp_path / f"{sid}.composed.energy_system.yaml", use_predefined_profile=True)
        doc = yaml.safe_load(out.read_text(encoding="utf-8"))
        assert doc["components"]["Household"]["config"]["data_acquisition_mode"] == "USE_PREDEFINED_PROFILE"
        if sid == "S2":
            assert doc["imports"]["heating"]["parameters"]["refrigerant"] == "R32"
            assert doc["components"]["HeatDistributionController"]["config"]["heating_system"] == "RADIATOR"
        if sid == "S5":
            assert doc["components"]["HeatDistributionController"]["config"]["cooling_enabled"] is True

    # Smoke-check markdown rendering with empty findings list.
    res = audit_results_dir(_write_clean_fixture(tmp_path / "clean"))
    md = render_markdown_report([res])
    assert "Executive Scorecard" in md


@pytest.mark.base
def test_discover_shipped_and_lifecycle_eligibility(tmp_path: Path) -> None:
    """Verify --all-shipped discovery, offline LPG patching, and lifecycle skip reporting."""
    shipped = discover_shipped_scenarios()
    assert len(shipped) >= 24
    slugs = {s.slug for s in shipped}
    assert "household_heatpump_building_sizer" in slugs
    assert "simple_system_setup_one" in slugs
    assert "household_heatpump_car_building_sizer" in slugs

    # Verify offline patching catches UtspLpgConnector / arbitrary component keys.
    synthetic_yaml = tmp_path / "energy_systems" / "toy_lpg.energy_system.yaml"
    synthetic_yaml.parent.mkdir(parents=True, exist_ok=True)
    synthetic_yaml.write_text(
        yaml.safe_dump(
            {
                "components": {
                    "Occupancy": {
                        "class": "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector",
                        "config": {"data_acquisition_mode": "USE_COMPUTED_PROFILE"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    spec = ScenarioSpec("toy_lpg", "toy_lpg", "Toy LPG", "energy_systems/toy_lpg.energy_system.yaml")
    patched = prepare_scenario_yaml(spec, tmp_path / "patched.yaml", root=tmp_path, use_predefined_profile=True)
    patched_doc = yaml.safe_load(patched.read_text(encoding="utf-8"))
    assert patched_doc["components"]["Occupancy"]["config"]["data_acquisition_mode"] == "USE_PREDEFINED_PROFILE"

    # Eligibility check: priced HP house passes, toy setup skips with reason.
    hp_spec = next(s for s in shipped if s.slug == "household_heatpump_building_sizer")
    hp_yaml = prepare_scenario_yaml(hp_spec, tmp_path / "hp.composed.energy_system.yaml", use_predefined_profile=True)
    assert check_lifecycle_cost_eligibility(hp_yaml) is None

    toy_spec = next(s for s in shipped if s.slug == "simple_system_setup_one")
    toy_yaml = prepare_scenario_yaml(toy_spec, tmp_path / "toy.energy_system.yaml", use_predefined_profile=True)
    toy_reason = check_lifecycle_cost_eligibility(toy_yaml)
    assert toy_reason is not None

    # CLI flags and lifecycle_skipped_reason rendering.
    parsed = build_arg_parser().parse_args(["--all-shipped", "--days", "2", "--workers", "4"])
    assert parsed.all_shipped is True
    assert parsed.days == 2
    assert parsed.workers == 4

    res = audit_results_dir(_write_clean_fixture(tmp_path / "clean_skip"), scenario_id="simple_system_setup_one")
    res.lifecycle_skipped_reason = toy_reason
    res.family_status["lifecycle_economics"] = "SKIP"
    json_path = write_audit_json([res], tmp_path / "out.json")
    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["scenarios"][0]["lifecycle_skipped_reason"] == toy_reason
    md = render_markdown_report([res])
    assert "Lifecycle Cost Skips" in md
    assert toy_reason in md


@pytest.mark.base
def test_the_losses_of_two_batteries_are_each_compared_with_their_own_balance(tmp_path: Path) -> None:
    """Catches every battery compared with the first one, and the standby draw, a loss only in the balance, seen as a fault."""
    balance: Dict[str, Any] = {"components": [{"component": f"Battery{number}", "class": "Battery", "loss_kwh": loss} for number, loss in ((1, 110.0), (2, 220.0))]}
    flat_kpis: Dict[str, Tuple[Optional[float], str, str, str]] = {
        "Battery losses": (300.0, "kWh", "Battery", "Battery losses"),
        "Battery losses (Battery1)": (100.0, "kWh", "Battery", "Battery losses"),
        "Battery losses (Battery2)": (200.0, "kWh", "Battery", "Battery losses"),
        "Battery standby energy (Battery1)": (10.0, "kWh", "Battery", "Battery standby energy"),
        "Battery standby energy (Battery2)": (20.0, "kWh", "Battery", "Battery standby energy"),
    }

    def mismatches() -> List[str]:
        findings: List[Finding] = []
        check_cross_file_consistency("two_batteries", tmp_path, flat_kpis, balance, None, None, findings, {}, {})
        return [finding.detail for finding in findings if finding.check_id == "battery_loss_mismatch"]

    assert not mismatches()
    flat_kpis["Battery losses (Battery2)"] = (100.0, "kWh", "Battery", "Battery losses")
    assert len(mismatches()) == 1 and "Battery2" in mismatches()[0]
