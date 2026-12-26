#!/usr/bin/env python3
"""Deterministic physical & accounting plausibility audit CLI for HiSim.

Supports auditing an existing simulation results directory (``--results-dir``), running
the curated 5-scenario matrix (``--run``), or auditing every shipped setup under
``energy_systems/*.energy_system.yaml`` (``--all-shipped``), with parallel execution
(``--workers``), optional base-vs-tip KPI/balance/NPV delta comparison (``--compare-to``),
optional Stage 2 VLM JSON merging (``--vlm-report``), and CI gating (``--fail-on-p0``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.plausibility_audit_lib import (  # noqa: E402  # pylint: disable=wrong-import-position
    SCENARIOS,
    DeltaEntry,
    Finding,
    ScenarioAuditResult,
    ScenarioSpec,
    audit_results_dir,
    check_lifecycle_cost_eligibility,
    compare_audit_results,
    discover_shipped_scenarios,
    load_vlm_report,
    prepare_scenario_yaml,
    render_markdown_report,
    run_scenario,
    run_scenario_specs,
    run_scenarios,
    write_audit_json,
)

__all__ = [
    "DeltaEntry",
    "Finding",
    "SCENARIOS",
    "ScenarioAuditResult",
    "ScenarioSpec",
    "audit_results_dir",
    "build_arg_parser",
    "check_lifecycle_cost_eligibility",
    "compare_audit_results",
    "discover_shipped_scenarios",
    "main",
    "prepare_scenario_yaml",
    "render_markdown_report",
    "run_scenario",
    "run_scenario_specs",
    "run_scenarios",
    "write_audit_json",
]


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for ``plausibility_audit.py``."""
    parser = argparse.ArgumentParser(
        description="Run HiSim Stage 1 deterministic physical, balance, comfort, sizing, and economics plausibility audits."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--results-dir", type=Path, help="Existing HiSim simulation results directory to audit.")
    mode.add_argument("--run", action="store_true", help="Run scenarios from the curated S1-S5 matrix and audit them.")
    mode.add_argument("--all-shipped", action="store_true", help="Auto-discover and audit all shipped energy_systems/*.energy_system.yaml setups.")

    parser.add_argument("--csv-dir", type=Path, default=None, help="Optional companion directory containing all_results.csv / all_results_monthly.csv.")
    parser.add_argument("--scenario-id", type=str, default="S1", help="Scenario label used when auditing --results-dir (default: S1).")
    parser.add_argument("--scenarios", nargs="+", default=["S1", "S2", "S3", "S4", "S5"], help="Scenario IDs to run with --run (default: S1 S2 S3 S4 S5).")
    parser.add_argument("--days", type=int, default=None, help="Simulation length in days for --run / --all-shipped (default: full calendar year).")
    parser.add_argument("--workers", type=int, default=1, help="Parallel worker processes for --run / --all-shipped (default: 1).")
    parser.add_argument("--output-root", type=Path, default=Path("results/plausibility_audit"), help="Output root directory for --run / --all-shipped.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Directory where audit_deterministic.json and AUDIT_REPORT.md are written.")
    parser.add_argument("--include-legacy-plots", action="store_true", help="Also enable PLOT_LINE/CARPET/SINGLE_DAYS/MONTHLY_BAR_CHARTS in run modes.")
    parser.add_argument("--compare-to", type=Path, default=None, help="Baseline results directory for base-vs-tip KPI/balance/NPV delta comparison.")
    parser.add_argument("--compare-csv-dir", type=Path, default=None, help="Optional CSV directory for --compare-to baseline.")
    parser.add_argument("--vlm-report", type=Path, default=None, help="Optional Stage 2 audit_vlm.json to merge into AUDIT_REPORT.md.")
    parser.add_argument("--fail-on-p0", action="store_true", help="Exit with code 1 if any P0 finding is detected.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for deterministic HiSim plausibility auditing."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    results: List[ScenarioAuditResult]
    out_dir: Path
    if args.results_dir is not None:
        audit_res = audit_results_dir(args.results_dir, csv_dir=args.csv_dir, scenario_id=args.scenario_id)
        results = [audit_res]
        out_dir = args.out_dir if args.out_dir is not None else args.results_dir
    elif args.all_shipped:
        specs = discover_shipped_scenarios()
        results = run_scenario_specs(
            specs,
            args.output_root,
            days=args.days,
            include_legacy_plots=args.include_legacy_plots,
            workers=args.workers,
        )
        out_dir = args.out_dir if args.out_dir is not None else args.output_root
    else:
        results = run_scenarios(
            args.scenarios,
            args.output_root,
            days=args.days,
            include_legacy_plots=args.include_legacy_plots,
            workers=args.workers,
        )
        out_dir = args.out_dir if args.out_dir is not None else args.output_root

    if args.compare_to is not None:
        baseline = audit_results_dir(args.compare_to, csv_dir=args.compare_csv_dir, scenario_id="baseline")
        for res in results:
            res.deltas = compare_audit_results(baseline, res)

    if args.vlm_report is not None:
        vlm_data = load_vlm_report(args.vlm_report)
        if vlm_data is not None and results:
            results[0].vlm_report = vlm_data

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = write_audit_json(results, out_dir / "audit_deterministic.json")
    report_path = out_dir / "AUDIT_REPORT.md"
    report_path.write_text(render_markdown_report(results), encoding="utf-8")

    total_p0 = sum(r.p0_count for r in results)
    total_p1 = sum(r.p1_count for r in results)
    total_p2 = sum(r.p2_count for r in results)
    print(f"Plausibility audit complete ({len(results)} scenario(s)): P0={total_p0}, P1={total_p1}, P2={total_p2}")
    print(f"  JSON:   {json_path}")
    print(f"  Report: {report_path}")

    if args.fail_on_p0 and total_p0 > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
