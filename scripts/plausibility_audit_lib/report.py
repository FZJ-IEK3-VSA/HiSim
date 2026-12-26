"""Delta comparison, VLM report merging, and JSON/Markdown report rendering."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from scripts.plausibility_audit_lib.models import (
    SEVERITY_ORDER,
    DeltaEntry,
    Finding,
    ScenarioAuditResult,
    load_json_optional,
)

RELATIVE_DELTA_THRESHOLD_PERCENT: float = 5.0
TEMPERATURE_DELTA_THRESHOLD_KELVIN: float = 1.0


def _is_temperature_metric(metric_name: str, unit: str) -> bool:
    """Return True if a metric represents a temperature in °C or K."""
    u = unit.strip().lower()
    if u in {"°c", "c", "celsius", "k", "kelvin"}:
        return True
    lower = metric_name.lower()
    return "temp" in lower and ("min" in lower or "max" in lower or "celsius" in lower)


def compare_audit_results(
    baseline: ScenarioAuditResult,
    current: ScenarioAuditResult,
) -> List[DeltaEntry]:
    """Compute scalar KPI, balance, NPV, and temperature deltas between baseline and current runs."""
    deltas: List[DeltaEntry] = []
    common_keys = sorted(set(baseline.metrics) & set(current.metrics))
    for key in common_keys:
        base_val = baseline.metrics[key]
        curr_val = current.metrics[key]
        abs_delta = curr_val - base_val
        unit = current.metric_units.get(key) or baseline.metric_units.get(key) or ""
        rel_pct: Optional[float]
        if abs(base_val) > 1e-9:
            rel_pct = (abs_delta / abs(base_val)) * 100.0
        elif abs(abs_delta) < 1e-9:
            rel_pct = 0.0
        else:
            rel_pct = None

        flagged = False
        reason = ""
        if _is_temperature_metric(key, unit):
            if abs(abs_delta) > TEMPERATURE_DELTA_THRESHOLD_KELVIN:
                flagged = True
                reason = f"|ΔT| = {abs(abs_delta):.2f} K > {TEMPERATURE_DELTA_THRESHOLD_KELVIN:.1f} K"
        else:
            if rel_pct is not None and abs(rel_pct) > RELATIVE_DELTA_THRESHOLD_PERCENT:
                flagged = True
                reason = f"|Δ| = {abs(rel_pct):.1f}% > {RELATIVE_DELTA_THRESHOLD_PERCENT:.0f}%"
            elif rel_pct is None and abs(abs_delta) > 1e-6:
                flagged = True
                reason = "Moved from 0 to non-zero"

        deltas.append(
            DeltaEntry(
                metric=key,
                baseline_value=base_val,
                current_value=curr_val,
                abs_delta=abs_delta,
                rel_delta_percent=rel_pct,
                unit=unit,
                flagged=flagged,
                reason=reason,
            )
        )
    return deltas


def load_vlm_report(vlm_report_path: Path) -> Optional[Dict[str, Any]]:
    """Load a Stage 2 ``audit_vlm.json`` report if present."""
    return load_json_optional(vlm_report_path)


def extract_vlm_findings(vlm_report: Dict[str, Any], scenario_id: str) -> List[Finding]:
    """Convert Stage 2 VLM JSON findings into unified ``Finding`` objects."""
    extracted: List[Finding] = []
    for image_entry in vlm_report.get("images") or []:
        if not isinstance(image_entry, dict):
            continue
        img_path = str(image_entry.get("image_path") or "")
        for item in image_entry.get("findings") or []:
            if not isinstance(item, dict):
                continue
            sev = str(item.get("severity") or "P2").upper()
            cat = str(item.get("category") or "vlm_defect")
            summary = str(item.get("summary") or "Visual defect detected")
            detail_parts = []
            if item.get("quoted_text"):
                detail_parts.append(f"Quoted: {item['quoted_text']!r}")
            if item.get("expected_vs_observed"):
                detail_parts.append(f"Expected vs observed: {item['expected_vs_observed']}")
            if item.get("location"):
                detail_parts.append(f"Location: {item['location']}")
            extracted.append(
                Finding(
                    severity=sev,
                    family=f"vlm:{cat}",
                    check_id=f"vlm_{cat}",
                    summary=summary,
                    detail="; ".join(detail_parts) or summary,
                    evidence_path=img_path,
                    scenario_id=scenario_id,
                )
            )
    return extracted


def _vlm_pass_rate_label(vlm_report: Optional[Dict[str, Any]]) -> str:
    """Format the VLM pass rate summary cell."""
    if not vlm_report:
        return "N/A"
    images = vlm_report.get("images") or []
    if not images:
        return "0/0"
    passed = sum(1 for img in images if isinstance(img, dict) and str(img.get("verdict", "")).lower() == "pass")
    return f"{passed}/{len(images)} ({passed / len(images) * 100:.0f}%)"


def write_audit_json(results: Sequence[ScenarioAuditResult], out_path: Path) -> Path:
    """Write consolidated deterministic audit JSON to ``out_path``."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "summary": {
            "scenarios": len(results),
            "total_p0": sum(r.p0_count for r in results),
            "total_p1": sum(r.p1_count for r in results),
            "total_p2": sum(r.p2_count for r in results),
        },
        "scenarios": [r.to_dict() for r in results],
    }
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=False), encoding="utf-8")
    return out_path


def render_markdown_report(results: Sequence[ScenarioAuditResult]) -> str:
    """Render consolidated ``AUDIT_REPORT.md`` across one or more audited scenarios."""
    lines: List[str] = [
        "# HiSim Physical & Visual Plausibility Audit Report",
        "",
        "## Executive Scorecard",
        "",
        "| Scenario | Balance & Integrity | Cross-File KPI/Sankey | Sizing | Thermal & Comfort | Economics | VLM Pass Rate | Findings (P0 / P1 / P2) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for res in results:
        fs = res.family_status
        lines.append(
            f"| `{res.scenario_id}` | {fs.get('balance_integrity', 'N/A')} | {fs.get('cross_file_consistency', 'N/A')} "
            f"| {fs.get('sizing_plausibility', 'N/A')} | {fs.get('thermal_comfort', 'N/A')} "
            f"| {fs.get('lifecycle_economics', 'N/A')} | {_vlm_pass_rate_label(res.vlm_report)} "
            f"| **{res.p0_count}** / {res.p1_count} / {res.p2_count} |"
        )

    all_findings: List[Finding] = []
    for res in results:
        all_findings.extend(res.findings)
        if res.vlm_report:
            all_findings.extend(extract_vlm_findings(res.vlm_report, res.scenario_id))

    all_findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 99), f.scenario_id, f.family, f.check_id))

    for sev, title in (("P0", "P0 — Plain Wrong / Broken Invariants"), ("P1", "P1 — Physically Implausible or Misleading"), ("P2", "P2 — Polish & Minor Findings")):
        sev_findings = [f for f in all_findings if f.severity == sev]
        lines.extend(["", f"## {title} ({len(sev_findings)})", ""])
        if not sev_findings:
            lines.append("_None._")
            continue
        for idx, finding in enumerate(sev_findings, start=1):
            ev = f" (`{finding.evidence_path}`)" if finding.evidence_path else ""
            lines.append(f"{idx}. **`[{finding.scenario_id}]` `{finding.check_id}`** — {finding.summary}{ev}")
            if finding.detail and finding.detail != finding.summary:
                lines.append(f"   - {finding.detail}")

    # Optional Base-vs-Tip Delta section.
    any_deltas = any(r.deltas for r in results)
    if any_deltas:
        lines.extend(["", "## Base-vs-Tip Deltas (> 5% or > 1 K)", ""])
        for res in results:
            flagged = [d for d in res.deltas if d.flagged]
            lines.append(f"### Scenario `{res.scenario_id}` ({len(flagged)} flagged / {len(res.deltas)} compared)")
            lines.append("")
            if not flagged:
                lines.append("_All compared metrics are within tolerance._")
                lines.append("")
                continue
            lines.append("| Metric | Baseline | Current | Abs Delta | Rel Delta | Reason |")
            lines.append("|---|---:|---:|---:|---:|---|")
            for delta in flagged:
                rel_str = f"{delta.rel_delta_percent:+.2f}%" if delta.rel_delta_percent is not None else "n/a"
                unit_suffix = f" {delta.unit}" if delta.unit else ""
                lines.append(
                    f"| `{delta.metric}` | {delta.baseline_value:.3f}{unit_suffix} | {delta.current_value:.3f}{unit_suffix} "
                    f"| {delta.abs_delta:+.3f}{unit_suffix} | {rel_str} | {delta.reason} |"
                )
            lines.append("")

    skipped_lc = [r for r in results if r.lifecycle_skipped_reason]
    if skipped_lc:
        lines.extend(["", "## Lifecycle Cost Skips", ""])
        for res in skipped_lc:
            lines.append(f"- **`{res.scenario_id}`**: {res.lifecycle_skipped_reason}")

    lines.append("")
    return "\n".join(lines)
