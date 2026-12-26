"""Internal package for HiSim deterministic plausibility auditing."""

from scripts.plausibility_audit_lib.checks import audit_results_dir
from scripts.plausibility_audit_lib.models import DeltaEntry, Finding, ScenarioAuditResult, ScenarioSpec
from scripts.plausibility_audit_lib.report import compare_audit_results, load_vlm_report, render_markdown_report, write_audit_json
from scripts.plausibility_audit_lib.runner import (
    SCENARIOS,
    check_lifecycle_cost_eligibility,
    discover_shipped_scenarios,
    prepare_scenario_yaml,
    run_scenario,
    run_scenario_specs,
    run_scenarios,
)

__all__ = [
    "DeltaEntry",
    "Finding",
    "SCENARIOS",
    "ScenarioAuditResult",
    "ScenarioSpec",
    "audit_results_dir",
    "check_lifecycle_cost_eligibility",
    "compare_audit_results",
    "discover_shipped_scenarios",
    "load_vlm_report",
    "prepare_scenario_yaml",
    "render_markdown_report",
    "run_scenario",
    "run_scenario_specs",
    "run_scenarios",
    "write_audit_json",
]
