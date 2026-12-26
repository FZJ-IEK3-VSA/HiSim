"""P1 deterministic checks: lifecycle economics CAPEX/OPEX bands and subsidy context."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from scripts.plausibility_audit_lib.models import Finding


def check_lifecycle_economics(
    scenario_id: str,
    results_dir: Path,
    econ_inputs: Optional[Dict[str, Any]],
    lifecycle_costs: Optional[Dict[str, Any]],
    findings: List[Finding],
    metrics: Dict[str, float],
    metric_units: Dict[str, str],
) -> None:
    """Check Family 5 (P1): unit CAPEX/OPEX asset bands and subsidy context completeness."""
    lc_path = str(results_dir / "lifecycle_costs.json")
    econ_path = str(results_dir / "economic_inputs.json")
    if not lifecycle_costs:
        return

    gg = lifecycle_costs.get("greenfield_gross")
    if isinstance(gg, dict):
        if isinstance(gg.get("total_npv_in_euro"), (int, float)):
            metrics["npv_greenfield_gross_eur"] = float(gg["total_npv_in_euro"])
            metric_units["npv_greenfield_gross_eur"] = "EUR"
        facts_by_subj: Dict[str, Dict[str, Any]] = {}
        if econ_inputs:
            for item in econ_inputs.get("cost_facts") or []:
                if isinstance(item, dict) and item.get("subject") and isinstance(item.get("facts"), dict):
                    facts_by_subj[str(item["subject"])] = item["facts"]

        breakdowns = gg.get("component_breakdowns") or {}
        for subj, bd in breakdowns.items():
            if not isinstance(bd, dict) or bd.get("subject_kind") != "COMPONENT":
                continue
            capex = float(bd.get("investment_gross_in_euro", 0.0) or 0.0)
            series = bd.get("annual_cost_series_nominal_in_euro") or []
            yr1_opex = float(series[1]) if len(series) > 1 and isinstance(series[1], (int, float)) else 0.0
            maint_pct = (yr1_opex / capex * 100.0) if capex > 0 else 0.0
            facts = facts_by_subj.get(subj, {})
            size = float(facts.get("size", 0.0) or 0.0)
            size_unit = str(facts.get("size_unit") or "").lower()
            s_low = subj.lower()

            if any(k in s_low for k in ("buffer", "dhwstorage", "hotwaterstorage")):
                if size > 0 and ("liter" in size_unit or size_unit == "l"):
                    eur_per_l = capex / size
                    if eur_per_l > 8.0 or (size <= 500.0 and capex >= 4000.0):
                        findings.append(
                            Finding(
                                "P1",
                                "lifecycle_economics",
                                "tank_unit_capex_high",
                                f"Storage '{subj}' CAPEX ({capex:,.0f} EUR, {eur_per_l:.2f} EUR/L for {size:.0f} L) "
                                "exceeds band (<= 8 EUR/L or < 4,000 EUR for <= 500 L)",
                                f"size={size:.1f} {size_unit}, capex={capex:.2f} EUR.",
                                lc_path,
                                scenario_id,
                            )
                        )
            elif "ems" in s_low or "energymanagement" in s_low:
                if capex > 1500.0:
                    findings.append(
                        Finding(
                            "P1",
                            "lifecycle_economics",
                            "hems_capex_high",
                            f"Residential HEMS '{subj}' CAPEX ({capex:,.0f} EUR) exceeds 1,500 EUR band",
                            f"capex={capex:.2f} EUR, yr1_opex={yr1_opex:.2f} EUR ({maint_pct:.2f}%/yr).",
                            lc_path,
                            scenario_id,
                        )
                    )
                if maint_pct > 1.5:
                    findings.append(
                        Finding(
                            "P1",
                            "lifecycle_economics",
                            "hems_maintenance_high",
                            f"Residential HEMS '{subj}' maintenance ({maint_pct:.2f}%/yr) exceeds 1.5%/yr band",
                            f"yr1_opex={yr1_opex:.2f} EUR vs capex={capex:.2f} EUR.",
                            lc_path,
                            scenario_id,
                        )
                    )
            elif "battery" in s_low and "controller" not in s_low:
                if maint_pct > 1.5:
                    findings.append(
                        Finding(
                            "P1",
                            "lifecycle_economics",
                            "battery_maintenance_high",
                            f"Battery '{subj}' maintenance ({maint_pct:.2f}%/yr, {yr1_opex:.0f} EUR/yr) exceeds 1.5%/yr band",
                            f"yr1_opex={yr1_opex:.2f} EUR vs capex={capex:.2f} EUR.",
                            lc_path,
                            scenario_id,
                        )
                    )
            elif "heatpump" in s_low and "controller" not in s_low:
                if size > 0:
                    size_kw = size / 1000.0 if size_unit in {"w", "watt"} else size
                    if size_kw > 0:
                        eur_per_kw = capex / size_kw
                        if eur_per_kw < 1800.0 or eur_per_kw > 5500.0:
                            findings.append(
                                Finding(
                                    "P1",
                                    "lifecycle_economics",
                                    "hp_unit_capex_out_of_band",
                                    f"Heat pump '{subj}' CAPEX ({eur_per_kw:,.0f} EUR/kW) outside [1,800, 5,500] EUR/kW band",
                                    f"size={size_kw:.2f} kW, capex={capex:.2f} EUR.",
                                    lc_path,
                                    scenario_id,
                                )
                            )
            elif "pvsystem" in s_low or ("pv" in s_low and "battery" not in s_low):
                if size > 0:
                    size_kwp = size / 1000.0 if size_unit in {"w", "watt"} else size
                    if size_kwp > 0:
                        eur_per_kwp = capex / size_kwp
                        if eur_per_kwp < 900.0 or eur_per_kwp > 2200.0:
                            findings.append(
                                Finding(
                                    "P1",
                                    "lifecycle_economics",
                                    "pv_unit_capex_out_of_band",
                                    f"PV '{subj}' CAPEX ({eur_per_kwp:,.0f} EUR/kWp) outside [900, 2,200] EUR/kWp band",
                                    f"size={size_kwp:.2f} kWp, capex={capex:.2f} EUR.",
                                    lc_path,
                                    scenario_id,
                                )
                            )

    gn = lifecycle_costs.get("greenfield_net")
    if isinstance(gn, dict):
        params = gn.get("parameters") or {}
        apply_sub = bool(params.get("apply_subsidies", False)) if isinstance(params, dict) else False
        sub_decisions = gn.get("subsidy_decisions") or []
        sub_npv = abs(float((gn.get("npv_by_category") or {}).get("SUBSIDY", 0.0) or 0.0))
        if apply_sub and sub_npv == 0.0 and len(sub_decisions) == 0:
            bldg_ctx = ((econ_inputs or {}).get("subsidy_context") or {}).get("building") or {}
            null_core = [k for k in ("construction_year", "heated_floor_area_in_m2") if bldg_ctx.get(k) is None]
            if null_core:
                findings.append(
                    Finding(
                        "P1",
                        "lifecycle_economics",
                        "subsidy_context_null_building_fields",
                        f"apply_subsidies == true yielded 0 EUR subsidies with null subsidy_context.building fields: {', '.join(null_core)}",
                        f"subsidy_decisions=[], building context={bldg_ctx}.",
                        econ_path,
                        scenario_id,
                    )
                )
