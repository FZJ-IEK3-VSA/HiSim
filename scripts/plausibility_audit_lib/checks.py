"""Orchestrator for deterministic physical, accounting, sizing, comfort, and economic checks."""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from scripts.plausibility_audit_lib.checks_economics import check_lifecycle_economics
from scripts.plausibility_audit_lib.checks_p0 import check_balance_and_integrity, check_cross_file_consistency
from scripts.plausibility_audit_lib.checks_physics import check_sizing_plausibility, check_thermal_hydronic_comfort
from scripts.plausibility_audit_lib.models import (
    SEVERITY_ORDER,
    Finding,
    ScenarioAuditResult,
    find_csv_file,
    flatten_kpis,
    load_csv_optional,
    load_json_optional,
    load_yaml_optional,
)


def _simulated_period_fraction(
    balance: Optional[Dict[str, Any]],
    econ_inputs: Optional[Dict[str, Any]],
    df: Optional[pd.DataFrame],
) -> float:
    """Return fraction of a full 8760 h year covered by the simulation."""
    if econ_inputs and isinstance(econ_inputs.get("simulated_period_fraction"), (int, float)):
        frac = float(econ_inputs["simulated_period_fraction"])
        if frac > 0:
            return frac
    if balance and isinstance(balance.get("timesteps"), (int, float)) and isinstance(balance.get("seconds_per_timestep"), (int, float)):
        seconds = float(balance["timesteps"]) * float(balance["seconds_per_timestep"])
        if seconds > 0:
            return seconds / (8760.0 * 3600.0)
    if df is not None and len(df) > 1:
        return len(df) / 35040.0
    return 1.0


def _step_hours(balance: Optional[Dict[str, Any]], df: Optional[pd.DataFrame]) -> float:
    """Return timestep duration in hours."""
    if balance and isinstance(balance.get("seconds_per_timestep"), (int, float)):
        sec = float(balance["seconds_per_timestep"])
        if sec > 0:
            return sec / 3600.0
    if df is not None and len(df) >= 2 and isinstance(df.index, pd.DatetimeIndex):
        delta = float((df.index[1] - df.index[0]).total_seconds())
        if delta > 0:
            return delta / 3600.0
    return 0.25


def _collect_scalar_metrics(
    flat_kpis: Dict[str, Tuple[Optional[float], str, str, str]],
    balance: Optional[Dict[str, Any]],
    lifecycle_costs: Optional[Dict[str, Any]],
    metrics: Dict[str, float],
    metric_units: Dict[str, str],
) -> None:
    """Populate scalar metrics from KPIs, balance flows, and NPV categories for delta comparison."""
    for key, (val, unit, _tag, _name) in flat_kpis.items():
        if val is not None and math.isfinite(val):
            metrics[f"kpi:{key}"] = val
            metric_units[f"kpi:{key}"] = unit
    if balance:
        for comp in balance.get("components") or []:
            if not isinstance(comp, dict) or not comp.get("component"):
                continue
            cname = str(comp["component"])
            for fld in ("consumption_kwh", "production_kwh", "loss_kwh"):
                raw = comp.get(fld)
                if isinstance(raw, (int, float)) and math.isfinite(float(raw)):
                    metrics[f"balance:{cname}.{fld}"] = float(raw)
                    metric_units[f"balance:{cname}.{fld}"] = "kWh"
    if lifecycle_costs:
        for persp in ("greenfield_gross", "greenfield_net", "operating"):
            pdata = lifecycle_costs.get(persp)
            if not isinstance(pdata, dict):
                continue
            if isinstance(pdata.get("total_npv_in_euro"), (int, float)):
                metrics[f"npv:{persp}.total"] = float(pdata["total_npv_in_euro"])
                metric_units[f"npv:{persp}.total"] = "EUR"
            for cat, cval in (pdata.get("npv_by_category") or {}).items():
                if isinstance(cval, (int, float)) and math.isfinite(float(cval)):
                    metrics[f"npv:{persp}.{cat}"] = float(cval)
                    metric_units[f"npv:{persp}.{cat}"] = "EUR"


def audit_results_dir(
    results_dir: Path,
    *,
    csv_dir: Optional[Path] = None,
    scenario_id: str = "S1",
) -> ScenarioAuditResult:
    """Run all deterministic plausibility checks against a completed HiSim results directory."""
    t0 = time.perf_counter()
    results_dir = results_dir.resolve()
    resolved_csv_dir = csv_dir.resolve() if csv_dir is not None else results_dir

    balance = load_json_optional(results_dir / "balance_report.json")
    raw_kpis = load_json_optional(results_dir / "all_kpis.json")
    flat_kpis = flatten_kpis(raw_kpis)
    econ_inputs = load_json_optional(results_dir / "economic_inputs.json")
    lifecycle_costs = load_json_optional(results_dir / "lifecycle_costs.json")
    realized_yaml = load_yaml_optional(results_dir / "realized.energy_system.yaml")
    realized_audit = load_yaml_optional(results_dir / "realized.audit.yaml")

    csv_path = find_csv_file(results_dir, csv_dir, "all_results.csv")
    monthly_path = find_csv_file(results_dir, csv_dir, "all_results_monthly.csv")
    df = load_csv_optional(csv_path, parse_dates=True)
    df_monthly = load_csv_optional(monthly_path, parse_dates=False)

    findings: List[Finding] = []
    metrics: Dict[str, float] = {}
    metric_units: Dict[str, str] = {}

    period_frac = _simulated_period_fraction(balance, econ_inputs, df)
    step_h = _step_hours(balance, df)

    check_balance_and_integrity(scenario_id, results_dir, balance, df, csv_path, realized_yaml, findings, metrics, metric_units)
    check_cross_file_consistency(scenario_id, results_dir, flat_kpis, balance, df_monthly, monthly_path, findings, metrics, metric_units)
    check_sizing_plausibility(scenario_id, results_dir, flat_kpis, balance, realized_yaml, realized_audit, period_frac, findings, metrics, metric_units)
    check_thermal_hydronic_comfort(scenario_id, results_dir, flat_kpis, df, csv_path, realized_yaml, step_h, period_frac, findings, metrics, metric_units)
    check_lifecycle_economics(scenario_id, results_dir, econ_inputs, lifecycle_costs, findings, metrics, metric_units)
    _collect_scalar_metrics(flat_kpis, balance, lifecycle_costs, metrics, metric_units)

    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 99), f.family, f.check_id, f.summary))

    families = ("balance_integrity", "cross_file_consistency", "sizing_plausibility", "thermal_comfort", "lifecycle_economics")
    family_status: Dict[str, str] = {}
    for fam in families:
        fam_findings = [f for f in findings if f.family == fam]
        if any(f.severity == "P0" for f in fam_findings):
            family_status[fam] = f"FAIL ({sum(1 for f in fam_findings if f.severity == 'P0')} P0)"
        elif any(f.severity == "P1" for f in fam_findings):
            family_status[fam] = f"WARN ({sum(1 for f in fam_findings if f.severity == 'P1')} P1)"
        else:
            family_status[fam] = "PASS"

    return ScenarioAuditResult(
        scenario_id=scenario_id,
        results_dir=str(results_dir),
        csv_dir=str(resolved_csv_dir),
        findings=findings,
        metrics=metrics,
        metric_units=metric_units,
        family_status=family_status,
        elapsed_seconds=time.perf_counter() - t0,
    )
