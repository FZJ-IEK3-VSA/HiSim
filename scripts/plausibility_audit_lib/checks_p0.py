"""P0 deterministic checks: energy balance, numerical integrity, and cross-file consistency."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from scripts.plausibility_audit_lib.models import Finding, extract_sankey_panel_values, find_first_column, parse_power_to_kw

MISSPELLED_KPI_FRAGMENTS: Tuple[Tuple[str, str], ...] = (
    ("suffiency", "sufficiency"),
    ("efficency", "efficiency"),
    ("temperture", "temperature"),
    ("consumpion", "consumption"),
)

NON_NEGATIVE_KPI_KEYWORDS: Tuple[str, ...] = (
    "consumption",
    "production",
    "output energy",
    "input energy",
    "energy from grid",
    "energy to grid",
    "battery losses",
    "standby heat loss",
    "charging energy",
    "discharging energy",
    "unmet dhw",
)

SIGNED_KPI_EXCLUSIONS: Tuple[str, ...] = (
    "net",
    "balance",
    "difference",
    "change",
    "delta",
    "increase",
    "to or from",
    "profit",
    "revenue",
    "npv",
    "cost",
    "saving",
    "autarky",
    "ratio",
)


def is_cooling_enabled(realized_yaml: Optional[Dict[str, Any]]) -> bool:
    """Return whether active cooling is enabled in ``realized.energy_system.yaml``."""
    if not realized_yaml:
        return False
    components = realized_yaml.get("components", {})
    if not isinstance(components, dict):
        return False
    for cdata in components.values():
        if not isinstance(cdata, dict):
            continue
        cls_name = str(cdata.get("class", ""))
        if "AirConditioner" in cls_name:
            return True
        cfg = cdata.get("config", {})
        if isinstance(cfg, dict) and bool(cfg.get("cooling_enabled", False)):
            return True
    return False


def check_balance_and_integrity(
    scenario_id: str,
    results_dir: Path,
    balance: Optional[Dict[str, Any]],
    df: Optional[pd.DataFrame],
    csv_path: Optional[Path],
    realized_yaml: Optional[Dict[str, Any]],
    findings: List[Finding],
    metrics: Dict[str, float],
    metric_units: Dict[str, str],
) -> None:
    """Check Family 1 (P0): energy balance closure, NaN/Inf, dead outputs, cooling leakage."""
    bal_path = str(results_dir / "balance_report.json")
    if balance is not None:
        verdict = str(balance.get("verdict", ""))
        declared_comps = balance.get("components") or []
        if verdict != "closes" and not (verdict == "nothing_declared" and len(declared_comps) == 0):
            findings.append(
                Finding(
                    "P0",
                    "balance_integrity",
                    "balance_verdict",
                    f"Energy balance verdict is '{verdict}' (expected 'closes')",
                    f"balance_report.json verdict={verdict!r}",
                    bal_path,
                    scenario_id,
                )
            )
        for field_name in ("loop_faults", "unlinked", "unmetered", "undeclared"):
            raw_items = balance.get(field_name)
            if isinstance(raw_items, dict):
                items: List[Any] = list(raw_items.get("ports") or raw_items.get("items") or [])
            elif isinstance(raw_items, list):
                items = raw_items
            else:
                items = []
            if len(items) > 0:
                findings.append(
                    Finding(
                        "P0",
                        "balance_integrity",
                        f"balance_{field_name}",
                        f"Energy balance reports {len(items)} {field_name}",
                        f"{field_name}: {items[:5]}",
                        bal_path,
                        scenario_id,
                    )
                )
        worst_res_pct = 0.0
        for comp in balance.get("components") or []:
            if not isinstance(comp, dict):
                continue
            cname = str(comp.get("component", "unknown"))
            cverdict = str(comp.get("verdict", "closes"))
            res_pct = abs(float(comp.get("residual_percent", 0.0) or 0.0))
            worst_res_pct = max(worst_res_pct, res_pct)
            if cverdict != "closes" or res_pct > 1e-4:
                findings.append(
                    Finding(
                        "P0",
                        "balance_integrity",
                        "balance_component_closure",
                        f"Component '{cname}' fails balance closure (verdict={cverdict}, residual={res_pct:.3e}%)",
                        f"residual_kwh={comp.get('residual_kwh')}, failing_steps={comp.get('failing_steps')}",
                        bal_path,
                        scenario_id,
                    )
                )
        metrics["balance_worst_residual_percent"] = worst_res_pct
        metric_units["balance_worst_residual_percent"] = "%"

        for meter in balance.get("meters") or []:
            if not isinstance(meter, dict):
                continue
            mverdict = str(meter.get("verdict", "agrees"))
            mfail = int(meter.get("failing_steps", 0) or 0)
            if mverdict not in {"agrees", "closes", "ok"} or mfail > 0:
                findings.append(
                    Finding(
                        "P0",
                        "balance_integrity",
                        "balance_meter_agreement",
                        f"Meter '{meter.get('meter', 'unknown')}' disagrees (verdict={mverdict}, failing_steps={mfail})",
                        str(meter),
                        bal_path,
                        scenario_id,
                    )
                )

    if df is not None:
        csv_str = str(csv_path) if csv_path is not None else str(results_dir / "all_results.csv")
        nan_cols = [str(c) for c in df.columns if df[c].isna().any()]
        if nan_cols:
            findings.append(
                Finding(
                    "P0",
                    "balance_integrity",
                    "csv_nan_values",
                    f"{len(nan_cols)} column(s) contain NaN in all_results.csv",
                    f"Columns: {nan_cols[:10]}",
                    csv_str,
                    scenario_id,
                )
            )
        numeric_df = df.select_dtypes(include=[np.number])
        inf_cols = [str(c) for c in numeric_df.columns if np.isinf(numeric_df[c].to_numpy(dtype=float)).any()]
        if inf_cols:
            findings.append(
                Finding(
                    "P0",
                    "balance_integrity",
                    "csv_inf_values",
                    f"{len(inf_cols)} column(s) contain Inf in all_results.csv",
                    f"Columns: {inf_cols[:10]}",
                    csv_str,
                    scenario_id,
                )
            )
        if balance and isinstance(balance.get("timesteps"), int):
            expected_rows = int(balance["timesteps"])
            if len(df) != expected_rows:
                findings.append(
                    Finding(
                        "P0",
                        "balance_integrity",
                        "csv_row_count_mismatch",
                        f"all_results.csv has {len(df)} rows vs {expected_rows} expected timesteps",
                        f"Expected {expected_rows} from balance_report.json, observed {len(df)}.",
                        csv_str,
                        scenario_id,
                    )
                )

        defrost_time_col = find_first_column(df.columns, "DefrostTimeInSeconds")
        defrost_heat_col = find_first_column(df.columns, "DefrostHeatFromCircuitInWatt")
        defrost_events_col = find_first_column(df.columns, "DefrostEvents")
        defrost_active = False
        defrost_detail = ""
        if defrost_time_col is not None and float(df[defrost_time_col].sum()) > 0.0:
            defrost_active = True
            defrost_detail = f"{defrost_time_col}.sum()={float(df[defrost_time_col].sum()):.1f} s"
        elif defrost_heat_col is not None and float(df[defrost_heat_col].sum()) > 0.0:
            defrost_active = True
            defrost_detail = f"{defrost_heat_col}.sum()={float(df[defrost_heat_col].sum()):.1f} W-steps"
        if defrost_active and defrost_events_col is not None and float(df[defrost_events_col].sum()) == 0.0:
            findings.append(
                Finding(
                    "P0",
                    "balance_integrity",
                    "dead_defrost_events",
                    f"Silent dead output: '{defrost_events_col}' is identically 0 despite active defrost",
                    f"{defrost_detail}, yet {defrost_events_col}.sum() == 0.0.",
                    csv_str,
                    scenario_id,
                )
            )

    if not is_cooling_enabled(realized_yaml):
        sankey_dir = results_dir / "energy_sankeys"
        spurious_htmls = [p.name for p in (sankey_dir / "cooling.html", sankey_dir / "cooling_subsystem.html") if p.is_file()]
        if spurious_htmls:
            findings.append(
                Finding(
                    "P0",
                    "balance_integrity",
                    "spurious_cooling_sankey",
                    f"Cooling Sankey generated ({', '.join(spurious_htmls)}) while cooling_enabled == false",
                    f"Found {spurious_htmls} in {sankey_dir} even though cooling is disabled.",
                    str(sankey_dir / spurious_htmls[0]),
                    scenario_id,
                )
            )
        if df is not None:
            cool_tgt_col = find_first_column(df.columns, "CoolingTargetTemperatureInCelsius")
            if cool_tgt_col is not None:
                series = pd.to_numeric(df[cool_tgt_col], errors="coerce").dropna()
                if len(series) > 0 and float(series.abs().max()) > 1e-6:
                    findings.append(
                        Finding(
                            "P0",
                            "balance_integrity",
                            "spurious_cooling_target_temp",
                            f"Active '{cool_tgt_col}' ({series.min():.1f}..{series.max():.1f} °C) while cooling_enabled == false",
                            f"Non-zero cooling setpoint series emitted despite cooling_enabled == false (nunique={series.nunique()}).",
                            str(csv_path) if csv_path else str(results_dir / "all_results.csv"),
                            scenario_id,
                        )
                    )


def check_cross_file_consistency(
    scenario_id: str,
    results_dir: Path,
    flat_kpis: Dict[str, Tuple[Optional[float], str, str, str]],
    balance: Optional[Dict[str, Any]],
    df_monthly: Optional[pd.DataFrame],
    monthly_csv_path: Optional[Path],
    findings: List[Finding],
    metrics: Dict[str, float],
    metric_units: Dict[str, str],
) -> None:
    """Check Family 2 (P0): cross-file KPI, balance, Sankey, and monthly CSV consistency."""
    kpi_path = str(results_dir / "all_kpis.json")

    meter_import_kwh: Optional[float] = None
    ems_load_imports: List[Tuple[str, float]] = []
    for _key, (val, unit, _tag, name) in flat_kpis.items():
        if val is None:
            continue
        lower = name.lower()
        if "total energy from grid" in lower and unit.lower() == "kwh":
            meter_import_kwh = val
        elif (
            "electricity" in lower
            and "from grid" in lower
            and "total energy" not in lower
            and "max power" not in lower
            and unit.lower() == "kwh"
        ):
            ems_load_imports.append((name, val))
    if meter_import_kwh is not None and meter_import_kwh > 1.0 and ems_load_imports:
        ems_sum = sum(v for _, v in ems_load_imports)
        rel_err = abs(ems_sum - meter_import_kwh) / meter_import_kwh
        metrics["ems_per_load_grid_import_sum_kwh"] = ems_sum
        metric_units["ems_per_load_grid_import_sum_kwh"] = "kWh"
        if rel_err > 0.02:
            parts = ", ".join(f"{n}={v:.2f}" for n, v in ems_load_imports)
            findings.append(
                Finding(
                    "P0",
                    "cross_file_consistency",
                    "ems_grid_import_mismatch",
                    f"EMS per-load grid imports sum ({ems_sum:.1f} kWh) disagrees with meter import ({meter_import_kwh:.1f} kWh) by {rel_err * 100:.1f}%",
                    f"Components: {parts} vs meter Total energy from grid={meter_import_kwh:.2f} kWh (tolerance <= 2%).",
                    kpi_path,
                    scenario_id,
                )
            )

    bal_by_name: Dict[str, Dict[str, Any]] = {}
    if balance:
        for comp in balance.get("components") or []:
            if isinstance(comp, dict) and comp.get("component"):
                bal_by_name[str(comp["component"])] = comp

    for _key, (val, unit, _tag, name) in flat_kpis.items():
        if val is None or unit.lower() != "kwh":
            continue
        lower = name.lower()
        if "standby heat loss" in lower and ("hot water storage" in lower or "buffer" in lower) and "dhw" not in lower:
            buf_comp = next((c for cname, c in bal_by_name.items() if "buffer" in cname.lower() and "dhw" not in cname.lower()), None)
            if buf_comp is not None and isinstance(buf_comp.get("loss_kwh"), (int, float)):
                bal_loss = float(buf_comp["loss_kwh"])
                rel_err = abs(val - bal_loss) / max(1.0, abs(bal_loss))
                if rel_err > 0.01:
                    findings.append(
                        Finding(
                            "P0",
                            "cross_file_consistency",
                            "buffer_standby_loss_mismatch",
                            f"Buffer standby loss KPI ({val:.2f} kWh) disagrees with balance_report ({bal_loss:.2f} kWh, {rel_err * 100:.2f}%)",
                            f"KPI '{name}' = {val:.3f} kWh vs balance_report loss_kwh = {bal_loss:.3f} kWh (tolerance <= 1%).",
                            kpi_path,
                            scenario_id,
                        )
                    )
        if lower == "battery losses" or lower.startswith("battery losses ("):
            bat_comp = next((c for cname, c in bal_by_name.items() if "battery" in cname.lower()), None)
            if bat_comp is not None and isinstance(bat_comp.get("loss_kwh"), (int, float)):
                bal_loss = float(bat_comp["loss_kwh"])
                rel_err = abs(val - bal_loss) / max(1.0, abs(bal_loss))
                if rel_err > 0.02:
                    findings.append(
                        Finding(
                            "P0",
                            "cross_file_consistency",
                            "battery_loss_mismatch",
                            f"Battery losses KPI ({val:.2f} kWh) disagrees with balance_report ({bal_loss:.2f} kWh, {rel_err * 100:.2f}%)",
                            f"KPI '{name}' = {val:.3f} kWh vs balance_report loss_kwh = {bal_loss:.3f} kWh (tolerance <= 2%).",
                            kpi_path,
                            scenario_id,
                        )
                    )

    panel_values = extract_sankey_panel_values(results_dir)
    kpi_peaks: Dict[str, float] = {}
    for _key, (val, unit, _tag, name) in flat_kpis.items():
        if val is None:
            continue
        lower = name.lower()
        kw_val = parse_power_to_kw(val, unit)
        if kw_val is None:
            continue
        if "max power from grid" in lower:
            kpi_peaks["Peak grid import"] = max(kpi_peaks.get("Peak grid import", 0.0), kw_val)
        elif "max power to grid" in lower:
            kpi_peaks["Peak grid export"] = max(kpi_peaks.get("Peak grid export", 0.0), kw_val)

    for label, kpi_kw in kpi_peaks.items():
        if label in panel_values and kpi_kw > 0.05:
            sankey_val, sankey_unit, src_path = panel_values[label]
            sankey_kw = parse_power_to_kw(sankey_val, sankey_unit)
            if sankey_kw is not None:
                rel_err = abs(sankey_kw - kpi_kw) / kpi_kw
                if rel_err > 0.02:
                    findings.append(
                        Finding(
                            "P0",
                            "cross_file_consistency",
                            f"sankey_{label.lower().replace(' ', '_')}_mismatch",
                            f"Sankey '{label}' ({sankey_val:.2f} {sankey_unit}) contradicts KPI ({kpi_kw:.2f} kW)",
                            f"Relative error {rel_err * 100:.1f}% (tolerance <= 2%; catches 1000x W/kW unit errors).",
                            src_path,
                            scenario_id,
                        )
                    )

    if df_monthly is not None:
        m_path = str(monthly_csv_path) if monthly_csv_path is not None else str(results_dir / "all_results_monthly.csv")
        cop_cols = [c for c in df_monthly.columns if " - COP " in c or c.endswith("COP") or "COP [" in c]
        for cop_col in cop_cols:
            series = pd.to_numeric(df_monthly[cop_col], errors="coerce").dropna()
            bad_months = {str(idx): round(float(val), 3) for idx, val in series.items() if 0.0 < float(val) < 1.0}
            if bad_months:
                findings.append(
                    Finding(
                        "P0",
                        "cross_file_consistency",
                        "monthly_cop_below_one",
                        f"Monthly '{cop_col}' drops below 1.0 in {len(bad_months)} month(s) (min={min(bad_months.values()):.2f})",
                        f"Offending months (unweighted idle-zero averaging): {bad_months}",
                        m_path,
                        scenario_id,
                    )
                )

    for key, (val, unit, _tag, name) in flat_kpis.items():
        lower_key = f"{key} {name}".lower()
        for typo, correct in MISSPELLED_KPI_FRAGMENTS:
            if typo in lower_key:
                findings.append(
                    Finding(
                        "P0",
                        "cross_file_consistency",
                        "kpi_spelling_typo",
                        f"Misspelled KPI key '{key}' ('{typo}' -> '{correct}')",
                        f"Found typo '{typo}' in KPI '{name}'.",
                        kpi_path,
                        scenario_id,
                    )
                )
        if val is not None and val < -1e-6 and unit.lower() in {"kwh", "wh", "mwh"}:
            lower_name = name.lower()
            if any(kw in lower_name for kw in NON_NEGATIVE_KPI_KEYWORDS) and not any(ex in lower_name for ex in SIGNED_KPI_EXCLUSIONS):
                findings.append(
                    Finding(
                        "P0",
                        "cross_file_consistency",
                        "kpi_negative_energy",
                        f"Unexpected negative energy KPI '{name}' = {val:.3f} {unit}",
                        f"Key '{key}' should be non-negative.",
                        kpi_path,
                        scenario_id,
                    )
                )
