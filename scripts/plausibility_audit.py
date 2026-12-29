#!/usr/bin/env python3
"""Audits finished HiSim runs for results that cannot be right, by the checks of ``roadmap/plausibility_audit_spec.md``.

Three ways to call it::

    python scripts/plausibility_audit.py --results-dir results/house [results/other --out-dir audit]
    python scripts/plausibility_audit.py --run --scenarios S2 S4 S5
    python scripts/plausibility_audit.py --all-shipped --workers 2 --compare-to results/earlier_audit

The first audits result directories, the second runs the stress scenarios first, the third every shipped energy system.
Each writes ``audit_deterministic.json`` and ``AUDIT_REPORT.md``. The exit code is 1 with a P0 finding, 2 for arguments
that do not fit, 0 otherwise.
"""

from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# pylint: disable=wrong-import-position
from scripts.plausibility_audit_lib.checks import audit_results_dir  # noqa: E402
from scripts.plausibility_audit_lib.models import ScenarioAuditResult, Severity, load_json_optional  # noqa: E402
from scripts.plausibility_audit_lib.report import BaselineComparison, BeadStatus, ImageFindings, MarkdownReport, write_audit_json  # noqa: E402
from scripts.plausibility_audit_lib.runner import RunOptions, ScenarioRunner, StressScenarios, discover_shipped_scenarios, select_scenarios  # noqa: E402


def build_arg_parser() -> argparse.ArgumentParser:
    """Return the parser of the command line."""
    parser = argparse.ArgumentParser(description="Audit HiSim results for faults in balance, KPIs, sizes, comfort and costs.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--results-dir", type=Path, nargs="+", help="finished result directories to audit")
    mode.add_argument("--run", action="store_true", help="run the stress scenarios S1 to S5 and audit them")
    mode.add_argument("--all-shipped", action="store_true", help="run every energy_systems/*.energy_system.yaml and audit it")
    parser.add_argument("--csv-dir", type=Path, help="where all_results.csv and all_results_monthly.csv lie, for one --results-dir without them")
    parser.add_argument("--scenario-id", help="name of the run in the report, for one --results-dir (default: the directory's name)")
    parser.add_argument("--scenarios", nargs="+", default=list(StressScenarios.all()), help="scenarios of --run (default: all)")
    parser.add_argument("--days", type=int, help="simulated days from 1 January (default: the whole year; checks with a bound per year need it)")
    parser.add_argument("--workers", type=int, default=1, help="runs at the same time (default: 1)")
    parser.add_argument("--output-root", type=Path, help="where the runs go (default: results/plausibility_audit/<date and time>)")
    parser.add_argument("--out-dir", type=Path, help="where the two reports go (default: the output root, or the one --results-dir)")
    parser.add_argument("--include-legacy-plots", action="store_true", help="also draw the line, carpet, single-day and monthly bar plots")
    parser.add_argument("--compare-to", type=Path, help="baseline: a result directory, or the output root of an earlier --run or --all-shipped")
    parser.add_argument("--compare-csv-dir", type=Path, help="like --csv-dir, for a baseline that is one result directory")
    parser.add_argument("--vlm-report", type=Path, help="audit_vlm.json for the one audited run (default: the one in its result directory)")
    return parser


def scenario_name(results_dir: Path) -> str:
    """Return the name of a run in the report: its directory's, or the parent's for a directory called ``results``."""
    resolved = results_dir.resolve()
    return resolved.parent.name if resolved.name == "results" else resolved.name


def audit_or_run(args: argparse.Namespace, output_root: Path) -> List[ScenarioAuditResult]:
    """Audit the given result directories, or run the chosen scenarios and audit those."""
    if args.results_dir is not None:
        return [audit_results_dir(path, csv_dir=args.csv_dir, scenario_id=args.scenario_id or scenario_name(path)) for path in args.results_dir]
    specs = discover_shipped_scenarios() if args.all_shipped else select_scenarios(args.scenarios)
    options = RunOptions(output_root, args.days, args.include_legacy_plots, args.workers)
    return ScenarioRunner.run_all(specs, options)


def load_baselines(results: Sequence[ScenarioAuditResult], baseline: Path, csv_dir: Optional[Path]) -> Dict[str, ScenarioAuditResult]:
    """Audit the baseline of every scenario and return the results by scenario id.

    An output root of an earlier audit holds ``<directory of the scenario>/results``, with the same directory names as
    this one. Any other directory is one result directory, the baseline of the one audited run.

    Raises:
        ValueError: If it is one result directory and several runs were audited.
    """
    directories = {result.scenario_id: baseline / Path(result.results_dir).parent.name / "results" for result in results}
    found = {scenario: directory for scenario, directory in directories.items() if directory.is_dir()}
    if found:
        return {scenario: audit_results_dir(directory, scenario_id=scenario) for scenario, directory in found.items()}
    if len(results) != 1:
        raise ValueError(f"{baseline} holds a baseline of none of the {len(results)} audited runs.")
    return {results[0].scenario_id: audit_results_dir(baseline, csv_dir=csv_dir, scenario_id=results[0].scenario_id)}


def attach_image_reports(results: Sequence[ScenarioAuditResult], given: Optional[Path]) -> None:
    """Add the image auditor's report to each run: the given file, or the one in the run's result directory.

    Raises:
        FileNotFoundError: If the given file does not exist.
    """
    for result in results:
        path = given or Path(result.results_dir) / ImageFindings.FILE_NAME
        report = load_json_optional(path)
        if report is not None:
            ImageFindings.attach(result, report)
        elif given is not None:
            raise FileNotFoundError(f"There is no image report {given}.")


def check_arguments(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Stop with exit code 2 when options do not fit together, before anything runs."""
    directories = args.results_dir or []
    if len(directories) > 1 and args.out_dir is None:
        parser.error("several --results-dir need --out-dir")
    if len(directories) != 1 and (args.csv_dir or args.scenario_id):
        parser.error("--csv-dir and --scenario-id belong to one --results-dir")
    if directories and (args.days or args.output_root or args.include_legacy_plots or args.workers != 1):
        parser.error("--days, --workers, --output-root and --include-legacy-plots belong to --run and --all-shipped")
    number_of_runs = len(directories) or (len(discover_shipped_scenarios()) if args.all_shipped else len(args.scenarios))
    if args.vlm_report and number_of_runs != 1:
        parser.error("--vlm-report belongs to one run; the report of each run is read from its own result directory")
    if args.days is not None and args.days < 1:
        parser.error("--days must be at least 1")
    for path in (args.compare_to, args.vlm_report):
        if path is not None and not path.exists():
            parser.error(f"{path} does not exist")


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Audit, write both reports and return the exit code, 1 when there is a P0 finding."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    check_arguments(parser, args)
    output_root = args.output_root or Path("results/plausibility_audit") / datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    results = audit_or_run(args, output_root)
    if args.compare_to is not None:
        BaselineComparison.attach(results, load_baselines(results, args.compare_to, args.compare_csv_dir))
    attach_image_reports(results, args.vlm_report)

    out_dir = args.out_dir or (args.results_dir[0] if args.results_dir else output_root)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = write_audit_json(results, out_dir / "audit_deterministic.json")
    report_path = out_dir / "AUDIT_REPORT.md"
    report_path.write_text(MarkdownReport.render(results, BeadStatus.read(_REPO_ROOT / ".beads" / "issues.jsonl")), encoding="utf-8")

    totals = {severity: sum(result.count(severity) for result in results) for severity in Severity.ALL}
    print(f"{len(results)} run(s) audited: " + ", ".join(f"{count} {severity}" for severity, count in totals.items()))
    print(f"  {report_path}\n  {json_path}")
    return 1 if totals[Severity.P0] else 0


if __name__ == "__main__":
    raise SystemExit(main())
