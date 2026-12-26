"""P1 deterministic checks: sizing plausibility and thermal/hydronic comfort limits."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from scripts.plausibility_audit_lib.models import DEFAULT_PV_POWER_DENSITY_IN_WATT_PER_M2, REFRIGERANT_MAX_SUPPLY_IN_CELSIUS, Finding, find_first_column


def _extract_roof_area_in_m2(
    realized_yaml: Optional[Dict[str, Any]],
    realized_audit: Optional[Dict[str, Any]],
) -> Optional[float]:
    """Extract building total roof area in m^2 from realized YAML or audit provenance."""
    if realized_yaml:
        bldg = realized_yaml.get("components", {}).get("Building", {})
        cfg = bldg.get("config", {}) if isinstance(bldg, dict) else {}
        if isinstance(cfg, dict) and isinstance(cfg.get("roof_area_in_m2"), (int, float)):
            return float(cfg["roof_area_in_m2"])
    if realized_audit:
        comps = realized_audit.get("components", {})
        if isinstance(comps, dict):
            for cdata in comps.values():
                if not isinstance(cdata, dict):
                    continue
                for sf in cdata.get("sized_fields", []) or []:
                    if not isinstance(sf, dict):
                        continue
                    for inp in sf.get("inputs", []) or []:
                        if isinstance(inp, (list, tuple)) and len(inp) >= 2 and inp[0] == "Building.roof_area_in_m2":
                            if isinstance(inp[1], (int, float)):
                                return float(inp[1])
    return None


def check_sizing_plausibility(
    scenario_id: str,
    results_dir: Path,
    flat_kpis: Dict[str, Tuple[Optional[float], str, str, str]],
    balance: Optional[Dict[str, Any]],
    realized_yaml: Optional[Dict[str, Any]],
    realized_audit: Optional[Dict[str, Any]],
    period_fraction: float,
    findings: List[Finding],
    metrics: Dict[str, float],
    metric_units: Dict[str, str],
) -> None:
    """Check Family 3 (P1): PV, battery, buffer, heat pump SPF, and boiler efficiency bounds."""
    ry_path = str(results_dir / "realized.energy_system.yaml")
    components = (realized_yaml or {}).get("components", {}) if isinstance(realized_yaml, dict) else {}

    pv_orientations: Dict[Tuple[float, float], float] = {}
    for cname, cdata in components.items():
        if not isinstance(cdata, dict):
            continue
        cls_name = str(cdata.get("class", ""))
        if "PVSystem" not in cls_name and "pv" not in cname.lower():
            continue
        cfg = cdata.get("config", {})
        if not isinstance(cfg, dict):
            continue
        power_w = cfg.get("power_in_watt")
        if isinstance(power_w, (int, float)) and power_w > 0:
            az = float(cfg.get("azimuth", 180.0) or 180.0)
            tilt = float(cfg.get("tilt", 30.0) or 30.0)
            area_m2 = (
                float(cfg["module_area_in_m2"]) if isinstance(cfg.get("module_area_in_m2"), (int, float)) else float(power_w) / DEFAULT_PV_POWER_DENSITY_IN_WATT_PER_M2
            )
            pv_orientations[(az, tilt)] = pv_orientations.get((az, tilt), 0.0) + area_m2

    roof_area_m2 = _extract_roof_area_in_m2(realized_yaml, realized_audit)
    if len(pv_orientations) == 1 and roof_area_m2 is not None and roof_area_m2 > 0:
        pv_area_m2 = next(iter(pv_orientations.values()))
        coverage_ratio = pv_area_m2 / roof_area_m2
        metrics["pv_single_slope_roof_ratio"] = coverage_ratio
        metric_units["pv_single_slope_roof_ratio"] = "fraction"
        if coverage_ratio > 0.55:
            findings.append(
                Finding(
                    "P1",
                    "sizing_plausibility",
                    "pv_area_exceeds_single_slope",
                    f"Single-orientation PV area ({pv_area_m2:.1f} m²) exceeds 55% of total roof ({roof_area_m2:.1f} m², ratio={coverage_ratio:.2f})",
                    f"Estimated PV array area {pv_area_m2:.1f} m² vs 0.55 × {roof_area_m2:.1f} m² = {0.55 * roof_area_m2:.1f} m².",
                    ry_path,
                    scenario_id,
                )
            )

    bat_cap_kwh: Optional[float] = None
    for _cname, cdata in components.items():
        if not isinstance(cdata, dict):
            continue
        if "Battery" in str(cdata.get("class", "")) and "Controller" not in str(cdata.get("class", "")):
            cfg = cdata.get("config", {})
            if isinstance(cfg, dict):
                cap = cfg.get("custom_battery_capacity_generic_in_kilowatt_hour") or cfg.get("capacity_in_kwh")
                if isinstance(cap, (int, float)) and cap > 0:
                    bat_cap_kwh = float(cap)
                    break

    bat_dis_kwh = next((v for _, (v, u, _, n) in flat_kpis.items() if v is not None and u.lower() == "kwh" and "battery discharging energy" in n.lower()), None)
    hh_el_kwh = next(
        (v for _, (v, u, _, n) in flat_kpis.items() if v is not None and u.lower() == "kwh" and "residents' total electricity consumption" in n.lower()), None
    )

    if bat_cap_kwh is not None and bat_cap_kwh > 0:
        if bat_dis_kwh is not None and period_fraction > 0:
            efc_per_yr = (bat_dis_kwh / bat_cap_kwh) / period_fraction
            metrics["battery_efc_per_year"] = efc_per_yr
            metric_units["battery_efc_per_year"] = "1/yr"
            if efc_per_yr < 150.0 or efc_per_yr > 400.0:
                findings.append(
                    Finding(
                        "P1",
                        "sizing_plausibility",
                        "battery_efc_out_of_band",
                        f"Battery cycling ({efc_per_yr:.1f} EFC/yr) outside plausible [150, 400] EFC/yr band",
                        f"Discharge={bat_dis_kwh:.1f} kWh over period_fraction={period_fraction:.3f}, capacity={bat_cap_kwh:.1f} kWh.",
                        ry_path,
                        scenario_id,
                    )
                )
        if hh_el_kwh is not None and hh_el_kwh > 0 and period_fraction > 0:
            daily_hh_kwh = (hh_el_kwh / period_fraction) / 365.0
            if bat_cap_kwh > 1.5 * daily_hh_kwh:
                findings.append(
                    Finding(
                        "P1",
                        "sizing_plausibility",
                        "battery_oversized_vs_load",
                        f"Battery capacity ({bat_cap_kwh:.1f} kWh) exceeds 1.5× daily household load ({daily_hh_kwh:.2f} kWh/day)",
                        f"Ratio = {bat_cap_kwh / daily_hh_kwh:.2f} days of household demand (limit <= 1.5).",
                        ry_path,
                        scenario_id,
                    )
                )

    for cname, cdata in components.items():
        if not isinstance(cdata, dict):
            continue
        if "buffer" in cname.lower() and "dhw" not in cname.lower():
            cfg = cdata.get("config", {})
            if isinstance(cfg, dict):
                u_val = cfg.get("heat_transfer_coefficient_in_watt_per_m2_per_kelvin")
                if isinstance(u_val, (int, float)) and float(u_val) > 1.2:
                    metrics["buffer_u_value_w_per_m2k"] = float(u_val)
                    metric_units["buffer_u_value_w_per_m2k"] = "W/(m²·K)"
                    findings.append(
                        Finding(
                            "P1",
                            "sizing_plausibility",
                            "buffer_high_u_value",
                            f"Space-heating buffer '{cname}' U-value ({float(u_val):.2f} W/(m²·K)) exceeds 1.2 W/(m²·K)",
                            f"heat_transfer_coefficient_in_watt_per_m2_per_kelvin={float(u_val):.2f} (plausible <= 1.2).",
                            ry_path,
                            scenario_id,
                        )
                    )

    if balance:
        buf_comp = next(
            (
                c
                for c in balance.get("components") or []
                if isinstance(c, dict) and "buffer" in str(c.get("component", "")).lower() and "dhw" not in str(c.get("component", "")).lower()
            ),
            None,
        )
        hds_comp = next((c for c in balance.get("components") or [] if isinstance(c, dict) and "heatdistributionsystem" in str(c.get("component", "")).lower()), None)
        if buf_comp and hds_comp:
            buf_loss = float(buf_comp.get("loss_kwh", 0.0) or 0.0)
            sh_demand = float(hds_comp.get("production_kwh", 0.0) or hds_comp.get("consumption_kwh", 0.0) or 0.0)
            if sh_demand > 1.0:
                loss_share = buf_loss / sh_demand
                metrics["buffer_standby_loss_share_percent"] = loss_share * 100.0
                metric_units["buffer_standby_loss_share_percent"] = "%"
                if loss_share > 0.05:
                    findings.append(
                        Finding(
                            "P1",
                            "sizing_plausibility",
                            "buffer_standby_loss_high",
                            f"Buffer standby loss ({buf_loss:.1f} kWh) is {loss_share * 100:.1f}% of SH demand (> 5% limit)",
                            f"Buffer loss={buf_loss:.2f} kWh vs SH delivered={sh_demand:.2f} kWh.",
                            str(results_dir / "balance_report.json"),
                            scenario_id,
                        )
                    )

    q_sh = next((v for _, (v, _, _, n) in flat_kpis.items() if v is not None and "heating output energy of sh heat pump" in n.lower()), None)
    e_sh = next((v for _, (v, _, _, n) in flat_kpis.items() if v is not None and "electrical input energy for heating of sh heat pump" in n.lower()), None)
    spf_sh_kpi = next((v for _, (v, _, _, n) in flat_kpis.items() if v is not None and "seasonal performance factor of sh heat pump" in n.lower()), None)
    spf_sh = spf_sh_kpi if spf_sh_kpi is not None else (q_sh / e_sh if q_sh is not None and e_sh is not None and e_sh > 1.0 else None)
    if spf_sh is not None and (e_sh is None or e_sh > 1.0):
        metrics["hp_spf_sh"] = spf_sh
        metric_units["hp_spf_sh"] = "-"
        if not 2.0 <= spf_sh <= 6.5:
            findings.append(
                Finding(
                    "P1",
                    "sizing_plausibility",
                    "hp_spf_sh_out_of_band",
                    f"Heat pump SPF_sh ({spf_sh:.2f}) outside plausible [2.0, 6.5] band",
                    f"Q_sh={q_sh}, E_sh={e_sh}, SPF_sh={spf_sh:.3f}.",
                    str(results_dir / "all_kpis.json"),
                    scenario_id,
                )
            )

    q_dhw = next((v for _, (v, _, _, n) in flat_kpis.items() if v is not None and "heating output energy of dhw heat pump" in n.lower()), None)
    e_dhw = next((v for _, (v, _, _, n) in flat_kpis.items() if v is not None and "dhw heat pump total electricity consumption" in n.lower()), None)
    if q_dhw is not None and e_dhw is not None and e_dhw > 1.0:
        spf_dhw = q_dhw / e_dhw
        metrics["hp_spf_dhw"] = spf_dhw
        metric_units["hp_spf_dhw"] = "-"
        if not 1.8 <= spf_dhw <= 4.5:
            findings.append(
                Finding(
                    "P1",
                    "sizing_plausibility",
                    "hp_spf_dhw_out_of_band",
                    f"Heat pump SPF_dhw ({spf_dhw:.2f}) outside plausible [1.8, 4.5] band",
                    f"Q_dhw={q_dhw:.2f} kWh, E_dhw={e_dhw:.2f} kWh.",
                    str(results_dir / "all_kpis.json"),
                    scenario_id,
                )
            )

    if balance:
        for comp in balance.get("components") or []:
            if not isinstance(comp, dict):
                continue
            cls_name = str(comp.get("class", "")).lower()
            cname = str(comp.get("component", "")).lower()
            if "boiler" in cls_name or "boiler" in cname:
                carriers = comp.get("carriers", {}) if isinstance(comp.get("carriers"), dict) else {}
                fuel_in = sum(
                    float(c.get("consumption_kwh", 0.0) or 0.0)
                    for k, c in carriers.items()
                    if isinstance(c, dict) and any(f in k.lower() for f in ("gas", "oil", "pellet", "fuel", "hydrogen", "wood"))
                )
                heat_out = sum(float(c.get("production_kwh", 0.0) or 0.0) for k, c in carriers.items() if isinstance(c, dict) and "heat" in k.lower())
                if fuel_in > 1.0:
                    eta = heat_out / fuel_in
                    metrics["boiler_efficiency"] = eta
                    metric_units["boiler_efficiency"] = "-"
                    if not 0.70 <= eta <= 1.08:
                        findings.append(
                            Finding(
                                "P1",
                                "sizing_plausibility",
                                "boiler_efficiency_out_of_band",
                                f"Boiler '{comp.get('component')}' efficiency ({eta:.3f}) outside [0.70, 1.08]",
                                f"heat_out={heat_out:.2f} kWh, fuel_in={fuel_in:.2f} kWh.",
                                str(results_dir / "balance_report.json"),
                                scenario_id,
                            )
                        )


def check_thermal_hydronic_comfort(
    scenario_id: str,
    results_dir: Path,
    flat_kpis: Dict[str, Tuple[Optional[float], str, str, str]],
    df: Optional[pd.DataFrame],
    csv_path: Optional[Path],
    realized_yaml: Optional[Dict[str, Any]],
    step_h: float,
    period_fraction: float,
    findings: List[Finding],
    metrics: Dict[str, float],
    metric_units: Dict[str, str],
) -> None:
    """Check Family 4 (P1): indoor comfort, emitter limits, DHW limits, HP short-cycling."""
    csv_str = str(csv_path) if csv_path is not None else str(results_dir / "all_results.csv")
    components = (realized_yaml or {}).get("components", {}) if isinstance(realized_yaml, dict) else {}

    if df is not None:
        t_in_col = find_first_column(df.columns, "Building", "TemperatureIndoorAir ") or find_first_column(df.columns, "TemperatureIndoorAir")
        if t_in_col is not None:
            t_in = pd.to_numeric(df[t_in_col], errors="coerce").dropna()
            if len(t_in) > 0:
                t_min = float(t_in.min())
                t_max = float(t_in.max())
                h_below_18 = float((t_in < 18.0).sum()) * step_h
                h_above_26 = float((t_in > 26.0).sum()) * step_h
                metrics["indoor_temp_min_c"] = t_min
                metric_units["indoor_temp_min_c"] = "°C"
                metrics["indoor_temp_max_c"] = t_max
                metric_units["indoor_temp_max_c"] = "°C"
                metrics["indoor_hours_below_18c"] = h_below_18
                metric_units["indoor_hours_below_18c"] = "h"
                metrics["indoor_hours_above_26c"] = h_above_26
                metric_units["indoor_hours_above_26c"] = "h"
                if t_min < 17.5:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "indoor_temp_below_17_5c",
                            f"Indoor air minimum temperature drops to {t_min:.2f} °C (< 17.5 °C limit)",
                            f"Minimum occurred at {t_in.idxmin()}; hours < 18 °C = {h_below_18:.1f} h.",
                            csv_str,
                            scenario_id,
                        )
                    )
                if h_below_18 >= 50.0:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "indoor_hours_below_18c",
                            f"Indoor air stays below 18 °C for {h_below_18:.1f} h (limit < 50 h/yr)",
                            f"Min indoor temp = {t_min:.2f} °C.",
                            csv_str,
                            scenario_id,
                        )
                    )
                if h_above_26 >= 200.0:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "indoor_hours_above_26c",
                            f"Indoor air exceeds 26 °C for {h_above_26:.1f} h (limit < 200 h/yr)",
                            f"Max indoor temp = {t_max:.2f} °C.",
                            csv_str,
                            scenario_id,
                        )
                    )

        design_supply_c: Optional[float] = None
        heating_system = ""
        for cname in ("HeatingCurveController", "HeatDistributionController", "HeatDistributionSystem"):
            cfg = (components.get(cname) or {}).get("config", {}) if isinstance(components.get(cname), dict) else {}
            if isinstance(cfg, dict):
                if design_supply_c is None and isinstance(cfg.get("emitter_design_supply_temperature_in_celsius"), (int, float)):
                    design_supply_c = float(cfg["emitter_design_supply_temperature_in_celsius"])
                if not heating_system and cfg.get("heating_system"):
                    heating_system = str(cfg["heating_system"]).upper()

        sup_col = (
            find_first_column(df.columns, "HeatDistributionSystem", "EffectiveSupplyTemperatureInCelsius")
            or find_first_column(df.columns, "HeatDistributionSystem", "WaterTemperatureInput")
        )
        if sup_col is not None and design_supply_c is not None:
            t_sup = pd.to_numeric(df[sup_col], errors="coerce").dropna()
            q_hds_col = find_first_column(df.columns, "HeatDistributionSystem", "HeatDeliveredInWatt")
            if q_hds_col is not None:
                active = pd.to_numeric(df[q_hds_col], errors="coerce").fillna(0.0) > 10.0
                h_above_design = float((active & (t_sup > design_supply_c + 0.1)).sum()) * step_h
            else:
                h_above_design = float((t_sup > design_supply_c + 0.1).sum()) * step_h
            metrics["emitter_hours_above_design_supply"] = h_above_design
            metric_units["emitter_hours_above_design_supply"] = "h"
            if h_above_design >= 50.0:
                findings.append(
                    Finding(
                        "P1",
                        "thermal_comfort",
                        "emitter_above_design_supply",
                        f"Emitter supply exceeds design {design_supply_c:.1f} °C for {h_above_design:.1f} h (limit < 50 h)",
                        f"Column '{sup_col}', max={float(t_sup.max()):.2f} °C, heating_system={heating_system or 'unknown'}.",
                        csv_str,
                        scenario_id,
                    )
                )

        dt_col = find_first_column(df.columns, "HeatDistributionSystem", "WaterTemperatureDifference")
        if dt_col is not None:
            dt_series = pd.to_numeric(df[dt_col], errors="coerce").dropna().abs()
            if len(dt_series) > 0:
                max_dt = float(dt_series.max())
                dt_limit = 25.0 if "RADIATOR" in heating_system else 12.0
                metrics["emitter_max_delta_t_k"] = max_dt
                metric_units["emitter_max_delta_t_k"] = "K"
                if max_dt > dt_limit:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "emitter_max_delta_t_exceeded",
                            f"Emitter max ΔT ({max_dt:.1f} K) exceeds {dt_limit:.0f} K limit ({heating_system or 'UFH'})",
                            f"Column '{dt_col}' peaked at {max_dt:.2f} K.",
                            csv_str,
                            scenario_id,
                        )
                    )

        dhw_t_col = (
            find_first_column(df.columns, "DHWStorage", "WaterTemperatureAtEndOfStepInCelsius")
            or find_first_column(df.columns, "DHWStorage", "WaterMeanTemperatureInStorage")
            or find_first_column(df.columns, "DHWStorage", "WaterTemperatureToTap")
        )
        if dhw_t_col is not None:
            t_dhw = pd.to_numeric(df[dhw_t_col], errors="coerce").dropna()
            if len(t_dhw) > 0:
                h_dhw_cold = float((t_dhw < 40.0).sum()) * step_h
                metrics["dhw_temp_min_c"] = float(t_dhw.min())
                metric_units["dhw_temp_min_c"] = "°C"
                metrics["dhw_hours_below_40c"] = h_dhw_cold
                metric_units["dhw_hours_below_40c"] = "h"
                if h_dhw_cold > 50.0:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "dhw_hours_below_40c",
                            f"DHW cylinder below 40 °C for {h_dhw_cold:.1f} h (limit <= 50 h, min={float(t_dhw.min()):.1f} °C)",
                            f"Column '{dhw_t_col}' dropped to {float(t_dhw.min()):.2f} °C.",
                            csv_str,
                            scenario_id,
                        )
                    )

        hp_dhw_t_col = find_first_column(df.columns, "HeatPump", "TemperatureOutputDHW")
        hp_dhw_m_col = find_first_column(df.columns, "HeatPump", "MassFlowOutputDHW")
        if hp_dhw_t_col is not None and hp_dhw_m_col is not None:
            dhw_on = pd.to_numeric(df[hp_dhw_m_col], errors="coerce").fillna(0.0) > 0.0
            t_hp_dhw = pd.to_numeric(df[hp_dhw_t_col], errors="coerce")[dhw_on].dropna()
            if len(t_hp_dhw) > 0:
                ref_max = 75.0
                for cdata in components.values():
                    if isinstance(cdata, dict) and "HeatPump" in str(cdata.get("class", "")):
                        cfg = cdata.get("config", {})
                        if isinstance(cfg, dict):
                            refrig = str(cfg.get("refrigerant") or "").upper()
                            if refrig in REFRIGERANT_MAX_SUPPLY_IN_CELSIUS:
                                ref_max = REFRIGERANT_MAX_SUPPLY_IN_CELSIUS[refrig]
                            elif isinstance(cfg.get("maximal_dhw_supply_temperature_in_celsius"), (int, float)):
                                ref_max = float(cfg["maximal_dhw_supply_temperature_in_celsius"])
                max_dhw_sup = float(t_hp_dhw.max())
                h_above_65 = float((t_hp_dhw > 65.0).sum()) * step_h
                if max_dhw_sup > ref_max + 0.5:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "hp_dhw_supply_exceeds_refrigerant_max",
                            f"HP DHW supply ({max_dhw_sup:.1f} °C) exceeds refrigerant max ({ref_max:.1f} °C)",
                            f"Column '{hp_dhw_t_col}' when active.",
                            csv_str,
                            scenario_id,
                        )
                    )
                if h_above_65 > 50.0:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "hp_dhw_supply_above_65c",
                            f"HP DHW supply exceeds 65 °C for {h_above_65:.1f} h (limit <= 50 h, max={max_dhw_sup:.1f} °C)",
                            f"Sustained high-temperature DHW operation in '{hp_dhw_t_col}'.",
                            csv_str,
                            scenario_id,
                        )
                    )

        hp_sh_m_col = find_first_column(df.columns, "HeatPump", "MassFlowOutputSH") or find_first_column(df.columns, "HeatPump", "ThermalOutputPowerSH")
        if hp_sh_m_col is not None:
            active_sh = (pd.to_numeric(df[hp_sh_m_col], errors="coerce").fillna(0.0) > 1e-6).to_numpy(dtype=bool)
            run_lengths_steps: List[int] = []
            current = 0
            for flag in active_sh:
                if flag:
                    current += 1
                elif current > 0:
                    run_lengths_steps.append(current)
                    current = 0
            if current > 0:
                run_lengths_steps.append(current)
            if run_lengths_steps:
                median_min = float(np.median(run_lengths_steps)) * step_h * 60.0
                metrics["hp_sh_median_run_minutes"] = median_min
                metric_units["hp_sh_median_run_minutes"] = "min"
                if median_min < 30.0:
                    findings.append(
                        Finding(
                            "P1",
                            "thermal_comfort",
                            "hp_short_cycling_duration",
                            f"HP median SH run duration ({median_min:.1f} min) is below 30 min",
                            f"Detected {len(run_lengths_steps)} SH runs in '{hp_sh_m_col}'.",
                            csv_str,
                            scenario_id,
                        )
                    )

    dhw_unmet = next((v for _, (v, _, _, n) in flat_kpis.items() if v is not None and "unmet dhw heat demand" in n.lower()), None)
    dhw_demand = next((v for _, (v, _, _, n) in flat_kpis.items() if v is not None and "residents' total warm water energy consumption" in n.lower()), None)
    if dhw_unmet is not None and dhw_demand is not None and dhw_demand > 1.0:
        unmet_pct = (dhw_unmet / dhw_demand) * 100.0
        metrics["dhw_unmet_percent"] = unmet_pct
        metric_units["dhw_unmet_percent"] = "%"
        if unmet_pct > 1.0:
            findings.append(
                Finding(
                    "P1",
                    "thermal_comfort",
                    "dhw_unmet_above_1pct",
                    f"Unmet DHW heat demand ({dhw_unmet:.1f} kWh) is {unmet_pct:.2f}% of demand (> 1% limit)",
                    f"Unmet={dhw_unmet:.2f} kWh vs demand={dhw_demand:.2f} kWh.",
                    str(results_dir / "all_kpis.json"),
                    scenario_id,
                )
            )

    hp_starts = next(
        (
            v
            for _, (v, _, _, n) in flat_kpis.items()
            if v is not None
            and "heat pump" in n.lower()
            and ("number of cycles" in n.lower() or "starts" in n.lower())
            and "sh" not in n.lower()
            and "dhw" not in n.lower()
        ),
        None,
    )
    if hp_starts is not None and period_fraction > 0:
        starts_per_yr = hp_starts / period_fraction
        metrics["hp_starts_per_year"] = starts_per_yr
        metric_units["hp_starts_per_year"] = "1/yr"
        if starts_per_yr >= 3000.0:
            findings.append(
                Finding(
                    "P1",
                    "thermal_comfort",
                    "hp_excessive_starts",
                    f"Annualized HP starts ({starts_per_yr:.0f}/yr) exceed 3,000/yr limit",
                    f"Observed {hp_starts:.0f} starts over period_fraction={period_fraction:.3f}.",
                    str(results_dir / "all_kpis.json"),
                    scenario_id,
                )
            )
