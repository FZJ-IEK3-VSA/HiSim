#!/usr/bin/env python3
"""Stage 2 automated 100%-image local VLM chart auditor for HiSim.

Discovers every PNG under a HiSim simulation results directory, builds a compact
chart-specific ground-truth JSON sidecar from simulation artifacts, queries a local
OpenAI-compatible vLLM endpoint (e.g. DeepSeek V4.1 with vision encoder) using the
7-point adversarial defect rubric from ``roadmap/plausibility_audit_spec.md``, caches
results by SHA-256 content hash, and writes structured ``audit_vlm.json``.
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.plausibility_audit_lib.checks_p0 import is_cooling_enabled  # noqa: E402  # pylint: disable=wrong-import-position
from scripts.plausibility_audit_lib.models import (  # noqa: E402  # pylint: disable=wrong-import-position
    SEVERITY_ORDER,
    find_csv_file,
    flatten_kpis,
    load_csv_optional,
    load_json_optional,
    load_yaml_optional,
    parse_power_to_kw,
)

PROMPT_VERSION: str = "v1"

VALID_CATEGORIES: Tuple[str, ...] = (
    "unit_or_value_mismatch",
    "physical_or_thermodynamic_violation",
    "text_collision_or_clipping",
    "contrast_or_legibility",
    "legend_axis_or_colormap_error",
    "raw_identifiers_or_typos",
    "blank_degenerate_or_duplicate",
)

ADVERSARIAL_SYSTEM_PROMPT: str = """You are an adversarial building-energy physicist and scientific-chart QA reviewer.
Do NOT rubber-stamp charts as "looks good". Compare every visible number, unit, label, legend, and physical pattern in the image
against the provided ground-truth JSON sidecar and physical laws (1st/2nd law of thermodynamics, building comfort, hydronic limits).

Check all 7 defect categories strictly:
1. unit_or_value_mismatch (P0): Displayed numbers/units contradict ground-truth sidecar (e.g. 1,000x W<->kW error, wrong sign, wrong perspective).
2. physical_or_thermodynamic_violation (P0/P1): COP < 1 when running, active cooling curves when cooling_enabled is false,
   indoor air < 17 C, UFH > design limit, Year-0 operating reserve, negative standby loss mismatch.
3. text_collision_or_clipping (P1): Labels overlapping ribbons, curves, bars, other text, or clipped at panel borders.
4. contrast_or_legibility (P1): Dark text on dark cells/bars, unreadable tiny fonts, missing labels on large treemap tiles.
5. legend_axis_or_colormap_error (P1): Unexplained visual marks/ticks, sequential colormap on signed +/- data,
   wrong axis unit (e.g. Timesteps on binary 0/1), misleading axis scale.
6. raw_identifiers_or_typos (P1/P2): Raw Python field names (HeatLossInWatt, battery-battery-Battery) or spelling typos (self-suffiency).
7. blank_degenerate_or_duplicate (P1/P2): >80% empty plot, degenerate [X | X] bands, identical left/right panels, or flat-zero series plotted without reason.

Return ONLY valid JSON matching this exact schema (no prose outside JSON):
{
  "verdict": "pass" | "fail",
  "highest_severity": "none" | "P2" | "P1" | "P0",
  "findings": [
    {
      "severity": "P0" | "P1" | "P2",
      "category": "<one of the 7 categories above>",
      "summary": "<concise defect statement>",
      "quoted_text": "<exact text visible in image if applicable, else empty string>",
      "expected_vs_observed": "<sidecar ground truth vs image observation>",
      "location": "<panel or visual region>"
    }
  ]
}"""


@dataclass
class GroundTruthContext:
    """Pre-loaded simulation artifacts shared across all PNG sidecars in one results dir."""

    results_dir: Path
    csv_dir: Optional[Path]
    flat_kpis: Dict[str, Tuple[Optional[float], str, str, str]] = field(default_factory=dict)
    balance: Optional[Dict[str, Any]] = None
    lifecycle_costs: Optional[Dict[str, Any]] = None
    component_costs: Optional[Dict[str, Any]] = None
    realized_yaml: Optional[Dict[str, Any]] = None
    sankey_layout: Optional[Dict[str, Any]] = None
    csv_stats: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    cooling_enabled: bool = False


def _compute_csv_column_stats(df: Optional[pd.DataFrame]) -> Dict[str, Dict[str, Any]]:
    """Compute compact numeric statistics for each column in ``all_results.csv``."""
    stats: Dict[str, Dict[str, Any]] = {}
    if df is None:
        return stats
    for col in df.columns:
        series = pd.to_numeric(df[col], errors="coerce").dropna()
        if len(series) == 0:
            continue
        stats[str(col)] = {
            "min": round(float(series.min()), 4),
            "mean": round(float(series.mean()), 4),
            "p95": round(float(series.quantile(0.95)), 4),
            "max": round(float(series.max()), 4),
            "sum": round(float(series.sum()), 4),
            "zero_fraction": round(float((series == 0).mean()), 4),
            "nunique": int(series.nunique()),
        }
    return stats


def load_ground_truth_context(results_dir: Path, csv_dir: Optional[Path] = None) -> GroundTruthContext:
    """Load simulation JSON/YAML/CSV artifacts once for sidecar generation."""
    resolved = results_dir.resolve()
    raw_kpis = load_json_optional(resolved / "all_kpis.json")
    realized = load_yaml_optional(resolved / "realized.energy_system.yaml")
    csv_path = find_csv_file(resolved, csv_dir, "all_results.csv")
    df = load_csv_optional(csv_path, parse_dates=False)
    return GroundTruthContext(
        results_dir=resolved,
        csv_dir=csv_dir.resolve() if csv_dir is not None else None,
        flat_kpis=flatten_kpis(raw_kpis),
        balance=load_json_optional(resolved / "balance_report.json"),
        lifecycle_costs=load_json_optional(resolved / "lifecycle_costs.json"),
        component_costs=load_json_optional(resolved / "component_costs.json"),
        realized_yaml=realized,
        sankey_layout=load_json_optional(resolved / "energy_sankeys" / "overall.layout.json"),
        csv_stats=_compute_csv_column_stats(df),
        cooling_enabled=is_cooling_enabled(realized),
    )


def discover_pngs(
    results_dir: Path,
    *,
    include_globs: Sequence[str] = (),
    exclude_globs: Sequence[str] = (),
) -> List[Path]:
    """Recursively discover all PNG files under ``results_dir`` in deterministic sorted order."""
    resolved = results_dir.resolve()
    discovered: List[Path] = []
    for path in sorted(resolved.rglob("*.png"), key=lambda p: p.relative_to(resolved).as_posix()):
        if not path.is_file():
            continue
        rel = path.relative_to(resolved).as_posix()
        if include_globs and not any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(path.name, pat) for pat in include_globs):
            continue
        if exclude_globs and any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(path.name, pat) for pat in exclude_globs):
            continue
        discovered.append(path)
    return discovered


def classify_chart_family(rel_posix: str) -> str:
    """Classify a PNG's relative path into a chart family for tailored sidecar generation."""
    name = Path(rel_posix).name.lower()
    parts = Path(rel_posix).parts
    if name == "overall.png" or (len(parts) >= 2 and parts[0].lower() == "energy_sankeys"):
        return "sankey_overall"
    if name.startswith(("lifecycle_", "cost_audit_")):
        return "lifecycle"
    if name.startswith("overview_"):
        return "system_overview"
    if len(parts) >= 3:
        return "legacy_per_output"
    return "generic"


def _extract_top_kpis(ctx: GroundTruthContext) -> Dict[str, Any]:
    """Extract compact top-level physical KPIs for sidecar grounding."""
    selected: Dict[str, Any] = {}
    for key, (val, unit, _tag, name) in ctx.flat_kpis.items():
        if val is None:
            continue
        lower = name.lower()
        # A building's total is keyed by its bare name; an array or battery of the same KPI by "name (component)".
        building_total = key.lower()
        if "max power from grid" in lower:
            kw = parse_power_to_kw(val, unit)
            if kw is not None:
                selected["max_power_from_grid_kw"] = round(kw, 3)
        elif "max power to grid" in lower:
            kw = parse_power_to_kw(val, unit)
            if kw is not None:
                selected["max_power_to_grid_kw"] = round(kw, 3)
        elif "total energy from grid" in lower:
            selected["grid_import_kwh"] = round(val, 2)
        elif "total energy to grid" in lower:
            selected["grid_export_kwh"] = round(val, 2)
        elif building_total == "pv production":
            selected["pv_production_kwh"] = round(val, 2)
        elif "seasonal performance factor of sh heat pump" in lower:
            selected["hp_spf_sh"] = round(val, 3)
        elif "self-sufficiency rate according to solar htw" in lower or "total energy self-suff" in lower:
            selected["self_sufficiency_percent"] = round(val, 2)
        elif building_total == "battery charging energy":
            selected["battery_charge_kwh"] = round(val, 2)
        elif building_total == "battery discharging energy":
            selected["battery_discharge_kwh"] = round(val, 2)
    if selected.get("battery_charge_kwh") and selected.get("battery_discharge_kwh"):
        ch = float(selected["battery_charge_kwh"])
        if ch > 0:
            selected["battery_rte_percent"] = round(float(selected["battery_discharge_kwh"]) / ch * 100.0, 1)
    return selected


def _extract_realized_summary(ctx: GroundTruthContext) -> Dict[str, Any]:
    """Extract compact realized system sizing parameters from ``realized.energy_system.yaml``."""
    summary: Dict[str, Any] = {"cooling_enabled": ctx.cooling_enabled}
    comps = (ctx.realized_yaml or {}).get("components", {}) if isinstance(ctx.realized_yaml, dict) else {}
    for cname, cdata in comps.items():
        if not isinstance(cdata, dict):
            continue
        cfg = cdata.get("config", {})
        if not isinstance(cfg, dict):
            continue
        cls_name = str(cdata.get("class", ""))
        if "PVSystem" in cls_name and cfg.get("power_in_watt") is not None:
            summary["pv_peak_kwp"] = round(float(cfg["power_in_watt"]) / 1000.0, 2)
        elif "Battery" in cls_name and "Controller" not in cls_name:
            cap = cfg.get("custom_battery_capacity_generic_in_kilowatt_hour") or cfg.get("capacity_in_kwh")
            if cap is not None:
                summary["battery_capacity_kwh"] = round(float(cap), 2)
        elif "HeatPump" in cls_name and "Controller" not in cls_name:
            if cfg.get("set_thermal_output_power_in_watt") is not None:
                summary["hp_rated_thermal_kw"] = round(float(cfg["set_thermal_output_power_in_watt"]) / 1000.0, 2)
            if cfg.get("refrigerant") is not None:
                summary["hp_refrigerant"] = str(cfg["refrigerant"])
        elif "buffer" in cname.lower() and "dhw" not in cname.lower():
            if cfg.get("heat_transfer_coefficient_in_watt_per_m2_per_kelvin") is not None:
                summary["buffer_u_value_w_per_m2k"] = float(cfg["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"])
            if cfg.get("volume_heating_water_storage_in_liter") is not None:
                summary["buffer_volume_l"] = round(float(cfg["volume_heating_water_storage_in_liter"]), 1)
        elif cname == "HeatingCurveController":
            if cfg.get("emitter_design_supply_temperature_in_celsius") is not None:
                summary["emitter_design_supply_c"] = float(cfg["emitter_design_supply_temperature_in_celsius"])
            if cfg.get("emitter_design_return_temperature_in_celsius") is not None:
                summary["emitter_design_return_c"] = float(cfg["emitter_design_return_temperature_in_celsius"])
        elif cname == "HeatDistributionController" and cfg.get("heating_system") is not None:
            summary["heating_system"] = str(cfg["heating_system"])
    return summary


def _extract_lifecycle_sidecar(ctx: GroundTruthContext, rel_posix: str) -> Dict[str, Any]:
    """Build compact ground-truth sidecar for lifecycle cost and cost-audit PNGs."""
    name_low = Path(rel_posix).name.lower()
    perspective = "all"
    for candidate in ("greenfield_gross", "greenfield_net", "operating"):
        if candidate in name_low:
            perspective = candidate
            break

    sidecar: Dict[str, Any] = {"chart_family": "lifecycle", "image": rel_posix, "perspective": perspective}
    lc = ctx.lifecycle_costs or {}
    perspectives_summary: Dict[str, Any] = {}
    for pname in ("greenfield_gross", "greenfield_net", "operating"):
        pdata = lc.get(pname)
        if not isinstance(pdata, dict):
            continue
        sub_npv = abs(float((pdata.get("npv_by_category") or {}).get("SUBSIDY", 0.0) or 0.0))
        perspectives_summary[pname] = {
            "total_npv_eur": round(float(pdata.get("total_npv_in_euro", 0.0) or 0.0), 2),
            "eac_eur": round(float(pdata.get("equivalent_annual_cost_in_euro", 0.0) or 0.0), 2),
            "monthly_year1_eur": round(float(pdata.get("monthly_cost_year1_in_euro", 0.0) or 0.0), 2),
            "subsidies_eur": round(sub_npv, 2),
            "subsidy_decisions_count": len(pdata.get("subsidy_decisions") or []),
            "npv_by_category": {k: round(float(v), 2) for k, v in (pdata.get("npv_by_category") or {}).items() if isinstance(v, (int, float))},
        }
    sidecar["perspectives"] = perspectives_summary

    target_persp = perspective if perspective in lc else "greenfield_gross"
    if isinstance(lc.get(target_persp), dict):
        comp_table: Dict[str, Dict[str, float]] = {}
        for subj, bd in (lc[target_persp].get("component_breakdowns") or {}).items():
            if not isinstance(bd, dict):
                continue
            comp_table[str(subj)] = {
                "capex_eur": round(float(bd.get("investment_gross_in_euro", 0.0) or 0.0), 2),
                "total_npv_eur": round(float(bd.get("total_npv_in_euro", 0.0) or 0.0), 2),
            }
        sidecar["component_npv_table"] = comp_table

    if isinstance(ctx.component_costs, dict) and target_persp in ctx.component_costs:
        cc_entry = ctx.component_costs[target_persp]
        if isinstance(cc_entry, list):
            degenerate = sum(
                1 for row in cc_entry if isinstance(row, dict) and row.get("min_npv") is not None and row.get("max_npv") == row.get("min_npv")
            )
            sidecar["uncertainty_degenerate_rows"] = degenerate
    return sidecar


def build_sidecar(ctx: GroundTruthContext, image_path: Path) -> Dict[str, Any]:
    """Assemble a compact chart-specific ground-truth JSON sidecar for ``image_path``."""
    rel_posix = image_path.resolve().relative_to(ctx.results_dir).as_posix()
    family = classify_chart_family(rel_posix)

    if family == "sankey_overall":
        return {
            "chart_family": family,
            "image": rel_posix,
            "cooling_enabled": ctx.cooling_enabled,
            "balance_verdict": (ctx.balance or {}).get("verdict"),
            "kpis": _extract_top_kpis(ctx),
            "layout_warnings": (ctx.sankey_layout or {}).get("warnings") or [],
        }

    if family == "lifecycle":
        return _extract_lifecycle_sidecar(ctx, rel_posix)

    if family == "system_overview":
        key_cols: Dict[str, Any] = {}
        keywords = (
            "TemperatureIndoorAir",
            "TemperatureOutside",
            "COP",
            "EffectiveSupplyTemperature",
            "WaterTemperatureDifference",
            "StateOfCharge",
            "TotalElectricityToOrFromGrid",
            "DHWStorage",
        )
        for col, st in ctx.csv_stats.items():
            if any(kw in col for kw in keywords) and len(key_cols) < 12:
                key_cols[col] = st
        return {
            "chart_family": family,
            "image": rel_posix,
            "realized_system": _extract_realized_summary(ctx),
            "kpis": _extract_top_kpis(ctx),
            "csv_column_stats": key_cols,
        }

    if family == "legacy_per_output":
        parts = Path(rel_posix).parts
        comp_name = parts[0]
        output_name = parts[1]
        plot_type = Path(parts[-1]).stem
        matched_stats: Dict[str, Any] = {}
        for col, st in ctx.csv_stats.items():
            if col.startswith(f"{comp_name} ") and f" {output_name} " in col:
                matched_stats[col] = st
        if not matched_stats:
            for col, st in ctx.csv_stats.items():
                if comp_name in col and output_name in col and len(matched_stats) < 3:
                    matched_stats[col] = st
        comp_cfg = ((ctx.realized_yaml or {}).get("components") or {}).get(comp_name, {}).get("config", {})
        compact_cfg = {k: v for k, v in (comp_cfg.items() if isinstance(comp_cfg, dict) else []) if isinstance(v, (int, float, bool, str))}
        return {
            "chart_family": family,
            "image": rel_posix,
            "component": comp_name,
            "output": output_name,
            "plot_type": plot_type,
            "cooling_enabled": ctx.cooling_enabled,
            "component_config": dict(list(compact_cfg.items())[:12]),
            "csv_column_stats": matched_stats,
        }

    return {
        "chart_family": family,
        "image": rel_posix,
        "realized_system": _extract_realized_summary(ctx),
        "kpis": _extract_top_kpis(ctx),
    }


def compute_cache_key(image_bytes: bytes, sidecar_json: str, prompt_version: str, model_name: str) -> str:
    """Compute SHA-256 content key over ``(image_bytes + sidecar_json + prompt_version + model_name)``."""
    hasher = hashlib.sha256()
    hasher.update(image_bytes)
    hasher.update(b"\x00")
    hasher.update(sidecar_json.encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update(prompt_version.encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update(model_name.encode("utf-8"))
    return hasher.hexdigest()


def build_user_prompt(rel_posix: str, sidecar_json: str) -> str:
    """Create the user prompt pairing chart identity and compact ground-truth sidecar JSON."""
    return (
        f"Audit the scientific simulation chart `{rel_posix}`.\n"
        f"Ground-truth sidecar JSON (authoritative simulation data):\n```json\n{sidecar_json}\n```\n"
        "Inspect every label, number, unit, colorbar, axis, legend, and physical behavior in the image. "
        "Return ONLY the strict JSON verdict object."
    )


def build_chat_payload(
    *,
    model: str,
    rel_posix: str,
    sidecar_json: str,
    image_bytes: bytes,
) -> Dict[str, Any]:
    """Build an OpenAI-compatible multimodal chat-completions request payload."""
    b64_png = base64.b64encode(image_bytes).decode("ascii")
    return {
        "model": model,
        "temperature": 0.0,
        "messages": [
            {"role": "system", "content": ADVERSARIAL_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": build_user_prompt(rel_posix, sidecar_json)},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_png}"}},
                ],
            },
        ],
    }


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Extract and parse a JSON object from raw VLM text (stripping markdown fences if present)."""
    text = raw_text.strip()
    fence = _FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Model response did not contain a valid JSON object")


def normalize_vlm_response(parsed: Dict[str, Any], rel_posix: str, sha256_hex: str) -> Dict[str, Any]:
    """Validate and normalize a parsed VLM JSON verdict into the spec's strict schema."""
    raw_findings = parsed.get("findings")
    if not isinstance(raw_findings, list):
        raise ValueError("VLM JSON missing list field 'findings'")

    normalized_findings: List[Dict[str, str]] = []
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "P2").upper()
        if sev not in {"P0", "P1", "P2"}:
            sev = "P2"
        cat = str(item.get("category") or "unit_or_value_mismatch")
        normalized_findings.append(
            {
                "severity": sev,
                "category": cat,
                "summary": str(item.get("summary") or ""),
                "quoted_text": str(item.get("quoted_text") or ""),
                "expected_vs_observed": str(item.get("expected_vs_observed") or ""),
                "location": str(item.get("location") or ""),
            }
        )

    if normalized_findings:
        highest = min((f["severity"] for f in normalized_findings), key=lambda s: SEVERITY_ORDER.get(s, 99))
        verdict = "fail"
    else:
        raw_verdict = str(parsed.get("verdict") or "pass").lower()
        verdict = "fail" if raw_verdict == "fail" else "pass"
        highest = str(parsed.get("highest_severity") or "none") if verdict == "fail" else "none"

    return {
        "image_path": rel_posix,
        "sha256": sha256_hex,
        "verdict": verdict,
        "highest_severity": highest,
        "findings": normalized_findings,
    }


def _post_chat_completion(
    *,
    base_url: str,
    api_key: str,
    payload: Dict[str, Any],
    timeout: float,
) -> str:
    """POST multimodal chat completion request to OpenAI-compatible vLLM endpoint via stdlib urllib."""
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
        raw_resp = resp.read().decode("utf-8")
    data = json.loads(raw_resp)
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise ValueError(f"Malformed OpenAI chat response (missing choices): {raw_resp[:200]}")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    if isinstance(content, str):
        return content
    raise ValueError("Malformed OpenAI chat response (missing message.content)")


def audit_single_image(
    ctx: GroundTruthContext,
    image_path: Path,
    *,
    base_url: str,
    model: str,
    api_key: str,
    cache_dir: Optional[Path],
    dry_run: bool,
    timeout: float,
    max_retries: int,
) -> Dict[str, Any]:
    """Audit a single PNG via SHA-256 cache lookup, dry-run payload capture, or vLLM API call."""
    rel_posix = image_path.resolve().relative_to(ctx.results_dir).as_posix()
    image_bytes = image_path.read_bytes()
    sidecar = build_sidecar(ctx, image_path)
    sidecar_json = json.dumps(sidecar, sort_keys=True, ensure_ascii=False)
    sha256_hex = compute_cache_key(image_bytes, sidecar_json, PROMPT_VERSION, model)

    if dry_run:
        return {
            "image_path": rel_posix,
            "sha256": sha256_hex,
            "verdict": "dry_run",
            "highest_severity": "none",
            "findings": [],
            "cache_hit": False,
            "chart_family": sidecar.get("chart_family", "generic"),
            "image_bytes": len(image_bytes),
            "sidecar": sidecar,
            "user_prompt": build_user_prompt(rel_posix, sidecar_json),
        }

    cache_file = (cache_dir / f"{sha256_hex}.json") if cache_dir is not None else None
    if cache_file is not None and cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(cached, dict):
            cached["image_path"] = rel_posix
            cached["cache_hit"] = True
            return cached

    payload = build_chat_payload(
        model=model,
        rel_posix=rel_posix,
        sidecar_json=sidecar_json,
        image_bytes=image_bytes,
    )

    last_error = ""
    for attempt in range(max_retries + 1):
        try:
            raw_content = _post_chat_completion(base_url=base_url, api_key=api_key, payload=payload, timeout=timeout)
            parsed = extract_json_object(raw_content)
            normalized = normalize_vlm_response(parsed, rel_posix, sha256_hex)
            normalized["cache_hit"] = False
            if cache_file is not None:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(normalized, indent=2, ensure_ascii=False), encoding="utf-8")
            return normalized
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < max_retries:
                time.sleep(0.2 * (attempt + 1))

    return {
        "image_path": rel_posix,
        "sha256": sha256_hex,
        "verdict": "error",
        "highest_severity": "none",
        "findings": [],
        "cache_hit": False,
        "error": last_error,
    }


def audit_images_directory(
    results_dir: Path,
    *,
    csv_dir: Optional[Path] = None,
    base_url: str = "http://localhost:8000/v1",
    model: str = "deepseek-v4.1",
    api_key: str = "EMPTY",
    concurrency: int = 4,
    cache_dir: Optional[Path] = None,
    dry_run: bool = False,
    include_globs: Sequence[str] = (),
    exclude_globs: Sequence[str] = (),
    timeout: float = 120.0,
    max_retries: int = 2,
) -> Dict[str, Any]:
    """Audit all discovered PNGs under ``results_dir`` and return the consolidated VLM JSON report."""
    t0 = time.perf_counter()
    ctx = load_ground_truth_context(results_dir, csv_dir=csv_dir)
    png_paths = discover_pngs(ctx.results_dir, include_globs=include_globs, exclude_globs=exclude_globs)

    results_by_idx: Dict[int, Dict[str, Any]] = {}
    worker_count = max(1, min(concurrency, len(png_paths) or 1))
    if dry_run or worker_count == 1:
        for idx, path in enumerate(png_paths):
            results_by_idx[idx] = audit_single_image(
                ctx,
                path,
                base_url=base_url,
                model=model,
                api_key=api_key,
                cache_dir=cache_dir,
                dry_run=dry_run,
                timeout=timeout,
                max_retries=max_retries,
            )
    else:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            fut_map = {
                pool.submit(
                    audit_single_image,
                    ctx,
                    path,
                    base_url=base_url,
                    model=model,
                    api_key=api_key,
                    cache_dir=cache_dir,
                    dry_run=dry_run,
                    timeout=timeout,
                    max_retries=max_retries,
                ): idx
                for idx, path in enumerate(png_paths)
            }
            for fut in as_completed(fut_map):
                results_by_idx[fut_map[fut]] = fut.result()

    ordered_images = [results_by_idx[i] for i in range(len(png_paths))]
    family_counts: Dict[str, int] = {}
    for path in png_paths:
        fam = classify_chart_family(path.resolve().relative_to(ctx.results_dir).as_posix())
        family_counts[fam] = family_counts.get(fam, 0) + 1

    return {
        "schema_version": 1,
        "prompt_version": PROMPT_VERSION,
        "model": model,
        "base_url": base_url,
        "results_dir": str(ctx.results_dir),
        "dry_run": dry_run,
        "elapsed_seconds": round(time.perf_counter() - t0, 4),
        "summary": {
            "total_images": len(ordered_images),
            "passed": sum(1 for r in ordered_images if r.get("verdict") == "pass"),
            "failed": sum(1 for r in ordered_images if r.get("verdict") == "fail"),
            "errors": sum(1 for r in ordered_images if r.get("verdict") == "error"),
            "dry_run": sum(1 for r in ordered_images if r.get("verdict") == "dry_run"),
            "cache_hits": sum(1 for r in ordered_images if r.get("cache_hit")),
            "family_counts": family_counts,
        },
        "images": ordered_images,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for ``audit_images_vlm.py``."""
    parser = argparse.ArgumentParser(
        description="Audit 100% of PNG figures in a HiSim results directory using a local OpenAI-compatible VLM (e.g. DeepSeek V4.1 on vLLM)."
    )
    parser.add_argument("--results-dir", type=Path, required=True, help="HiSim simulation results directory containing PNG figures.")
    parser.add_argument("--csv-dir", type=Path, default=None, help="Optional companion directory containing all_results.csv.")
    parser.add_argument("--base-url", type=str, default="http://localhost:8000/v1", help="OpenAI-compatible vLLM base URL (default: http://localhost:8000/v1).")
    parser.add_argument("--model", type=str, default="deepseek-v4.1", help="Vision model name served by vLLM (default: deepseek-v4.1).")
    parser.add_argument("--api-key", type=str, default="EMPTY", help="API key for the vLLM endpoint (default: EMPTY).")
    parser.add_argument("--concurrency", type=int, default=4, help="Number of concurrent VLM requests (default: 4).")
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/vlm_audit"), help="SHA-256 cache directory (default: .cache/vlm_audit).")
    parser.add_argument("--out", type=Path, default=Path("audit_vlm.json"), help="Output JSON report path (default: audit_vlm.json).")
    parser.add_argument("--dry-run", action="store_true", help="Discover PNGs and emit sidecars/prompts without calling vLLM.")
    parser.add_argument("--include-glob", action="append", default=[], help="Optional glob pattern(s) of relative PNG paths to include.")
    parser.add_argument("--exclude-glob", action="append", default=[], help="Optional glob pattern(s) of relative PNG paths to exclude.")
    parser.add_argument("--timeout", type=float, default=120.0, help="HTTP request timeout in seconds (default: 120).")
    parser.add_argument("--max-retries", type=int, default=2, help="Retries on HTTP or JSON parse errors (default: 2).")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for Stage 2 VLM chart auditing."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    report = audit_images_directory(
        args.results_dir,
        csv_dir=args.csv_dir,
        base_url=args.base_url,
        model=args.model,
        api_key=args.api_key,
        concurrency=args.concurrency,
        cache_dir=args.cache_dir,
        dry_run=args.dry_run,
        include_globs=args.include_glob,
        exclude_globs=args.exclude_glob,
        timeout=args.timeout,
        max_retries=args.max_retries,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    summary = report["summary"]
    print(
        f"VLM image audit complete: total={summary['total_images']}, "
        f"pass={summary['passed']}, fail={summary['failed']}, error={summary['errors']}, "
        f"dry_run={summary['dry_run']}, cache_hits={summary['cache_hits']}"
    )
    print(f"  Output: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
