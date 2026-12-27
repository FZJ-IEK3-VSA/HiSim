"""The audit of one result directory: every check of the catalogue, in the order of the specification."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional, Sequence

from scripts.plausibility_audit_lib.catalogue import AuditLog
from scripts.plausibility_audit_lib.checks_comfort import CyclingChecks, EmitterChecks, HotWaterChecks, RoomChecks
from scripts.plausibility_audit_lib.checks_economics import EconomicsChecks
from scripts.plausibility_audit_lib.checks_p0 import BalanceChecks, ConsistencyChecks, IntegrityChecks, KpiNameChecks
from scripts.plausibility_audit_lib.checks_sizing import DeviceSizeChecks, GeneratorChecks, RangeChecks
from scripts.plausibility_audit_lib.models import Finding, ScenarioAuditResult, Severity, flatten_kpis
from scripts.plausibility_audit_lib.run_data import RunData


def _measure_kpis_and_flows(run: RunData, log: AuditLog) -> None:
    """Keep every KPI and every energy of the balance report for the comparison with a baseline."""
    for key, (value, unit, _tag, _name) in flatten_kpis(run.raw_kpis).items():
        if value is not None:
            log.measure(f"kpi:{key}", value, unit)
    balance = run.balance or {}
    for entry in balance.get("components", []):
        for field_name in ("consumption_kwh", "production_kwh", "loss_kwh", "stored_change_kwh"):
            log.measure(f"balance:{entry['component']}.{field_name}", float(entry[field_name]), "kWh")
    for link in balance.get("links", []):
        log.measure(f"flow:{link['sender']} -> {link['receiver']} ({link['carrier']})", float(link["sent_kwh"]), "kWh")


def run_checks(run: RunData, log: AuditLog, lifecycle_skipped_reason: Optional[str] = None) -> None:
    """Run every check of the catalogue on a run and keep its numbers for a comparison; the outcomes go into ``log``.

    Raises:
        RuntimeError: If a check neither judged the run nor said why not.
    """
    for checks in (
        BalanceChecks, IntegrityChecks, ConsistencyChecks, KpiNameChecks,
        RangeChecks, DeviceSizeChecks, GeneratorChecks,
        RoomChecks, EmitterChecks, HotWaterChecks, CyclingChecks,
    ):
        checks.run(run, log)
    EconomicsChecks.run(run, log, lifecycle_skipped_reason)
    _measure_kpis_and_flows(run, log)
    log.require_every_check()


def audit_results_dir(
    results_dir: Path,
    *,
    csv_dir: Optional[Path] = None,
    scenario_id: str = "",
    lifecycle_skipped_reason: Optional[str] = None,
    run_findings: Sequence[Finding] = (),
) -> ScenarioAuditResult:
    """Run every deterministic check on a finished result directory.

    Args:
        results_dir: The result directory of a finished run.
        csv_dir: A directory to look for the two CSV files in first, when they lie elsewhere.
        scenario_id: The name of the run in the report; the directory's name when empty.
        lifecycle_skipped_reason: Why the runner left the lifecycle costs out, when it did.
        run_findings: What the runner found wrong with the run itself, reported before the checks' findings.

    Returns:
        The findings, worst first, with the passed and the skipped checks and the numbers to compare.

    Raises:
        ValueError: If the directory is no result directory, or one of its files is broken.
    """
    started = time.perf_counter()
    results_dir = results_dir.resolve()
    run = RunData.load(results_dir, csv_dir.resolve() if csv_dir is not None else None)
    log = AuditLog(scenario_id or results_dir.name, findings=list(run_findings))
    run_checks(run, log, lifecycle_skipped_reason)
    return ScenarioAuditResult(
        scenario_id=log.scenario_id,
        results_dir=str(results_dir),
        csv_dir=str(run.csv_dir or results_dir),
        findings=sorted(log.findings, key=lambda finding: Severity.ALL.index(finding.severity)),
        passed=log.passed(),
        skipped=log.skipped,
        metrics=log.metrics,
        metric_units=log.metric_units,
        family_status=log.family_status(),
        lifecycle_skipped_reason=lifecycle_skipped_reason,
        elapsed_seconds=time.perf_counter() - started,
    )
