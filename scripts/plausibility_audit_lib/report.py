"""The comparison with a baseline, the merge of the image auditor's findings, and the two report files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence

from scripts.plausibility_audit_lib.catalogue import Family
from scripts.plausibility_audit_lib.models import DeltaEntry, Finding, ScenarioAuditResult, Severity, SkippedCheck


class BaselineComparison:
    """Compares the numbers and findings of a run with those of the same run of an earlier HiSim."""

    LARGEST_CHANGE_IN_PERCENT: ClassVar[float] = 5.0
    LARGEST_TEMPERATURE_CHANGE_IN_KELVIN: ClassVar[float] = 1.0
    #: Changes smaller than this are rounding, in the metric's unit.
    ZERO: ClassVar[float] = 1e-6
    TEMPERATURE_UNITS: ClassVar[frozenset[str]] = frozenset({"°C", "K"})

    @classmethod
    def deltas(cls, baseline: ScenarioAuditResult, current: ScenarioAuditResult) -> List[DeltaEntry]:
        """Return how far every metric moved that both runs have, those above the threshold flagged.

        A temperature is flagged by its change in K, anything else by its change in percent. From a baseline of 0 there
        is no percentage, so any change is flagged.
        """
        return [
            cls._delta(name, current.metric_units.get(name, ""), baseline.metrics[name], current.metrics[name])
            for name in sorted(set(baseline.metrics) & set(current.metrics))
        ]

    @classmethod
    def _delta(cls, metric: str, unit: str, before: float, after: float) -> DeltaEntry:
        """Return the change of one metric, with the reason when it is flagged."""
        change = after - before
        percent = None if before == 0.0 else 100.0 * change / abs(before)
        reason = ""
        if abs(change) > cls.ZERO:
            if unit in cls.TEMPERATURE_UNITS:
                reason = f"more than {cls.LARGEST_TEMPERATURE_CHANGE_IN_KELVIN:g} K" if abs(change) > cls.LARGEST_TEMPERATURE_CHANGE_IN_KELVIN else ""
            elif percent is None:
                reason = "was 0"
            elif abs(percent) > cls.LARGEST_CHANGE_IN_PERCENT:
                reason = f"more than {cls.LARGEST_CHANGE_IN_PERCENT:g} %"
        return DeltaEntry(metric, before, after, change, percent, unit, bool(reason), reason)

    @classmethod
    def attach(cls, results: Sequence[ScenarioAuditResult], baselines: Mapping[str, ScenarioAuditResult]) -> None:
        """Compare every scenario with the baseline of the same id, and say so where there is none.

        The metrics that only one of the two runs has are named too: a KPI that disappeared is a change.
        """
        for result in results:
            baseline = baselines.get(result.scenario_id)
            if baseline is None:
                result.comparison_note = "The baseline has no such scenario."
                continue
            result.deltas = cls.deltas(baseline, result)
            result.baseline_findings = [(finding.check_id, finding.subject) for finding in baseline.findings]
            notes = []
            for label, only in (
                ("Only in the baseline", set(baseline.metrics) - set(result.metrics)),
                ("Only in this run", set(result.metrics) - set(baseline.metrics)),
            ):
                if only:
                    notes.append(f"{label} ({len(only)}): " + ", ".join(f"`{name}`" for name in sorted(only)))
            result.comparison_note = "\n\n".join(notes)


class ImageFindings:
    """Turns ``audit_vlm.json``, the report of ``scripts/audit_images_vlm.py``, into findings."""

    FILE_NAME: ClassVar[str] = "audit_vlm.json"
    #: The verdict of an image that was listed and not shown to a model.
    DRY_RUN: ClassVar[str] = "dry_run"

    @classmethod
    def attach(cls, result: ScenarioAuditResult, vlm_report: Dict[str, Any]) -> None:
        """Add an image report to a scenario: every defect it names, and a P1 finding for each image it could not judge.

        Raises:
            KeyError: If the report has no ``images``: it is no report of the image auditor.
            ValueError: If a defect has a severity other than P0, P1 and P2, which no section of the report would show.
        """
        findings = []
        for image in vlm_report["images"]:
            path = str(image["image_path"])
            verdict = str(image["verdict"]).lower()
            if verdict == cls.DRY_RUN:
                result.skipped.append(SkippedCheck("vlm_image", "vlm", "the image auditor ran with --dry-run", path))
                continue
            defects = [cls._finding(result.scenario_id, path, defect) for defect in image.get("findings") or []]
            if verdict != "pass" and not defects:
                detail = str(image.get("error") or "The image auditor gives no defect for it.")
                defects = [Finding(Severity.P1, "vlm", "vlm_image_not_judged", f"The image auditor says '{verdict}'", detail, path, result.scenario_id)]
            findings.extend(defects)
        result.attach_vlm_report(vlm_report, findings)

    @staticmethod
    def _finding(scenario_id: str, path: str, defect: Mapping[str, Any]) -> Finding:
        """Return one defect of an image as a finding, with the text the model quoted from it."""
        severity = str(defect["severity"]).upper()
        if severity not in Severity.ALL:
            raise ValueError(f"The image auditor's finding for {path} has the severity {severity!r}, not one of {', '.join(Severity.ALL)}.")
        category = str(defect.get("category") or "defect")
        parts = [("Quoted", defect.get("quoted_text")), ("Expected and seen", defect.get("expected_vs_observed")), ("Where", defect.get("location"))]
        detail = "; ".join(f"{label}: {text}" for label, text in parts if text)
        return Finding(severity, "vlm", f"vlm_{category}", str(defect["summary"]), detail, path, scenario_id)

    @staticmethod
    def pass_rate(vlm_report: Optional[Mapping[str, Any]]) -> str:
        """Return the scorecard cell of the images, ``38/40 (95%)`` passed, or ``N/A`` without an image report."""
        if vlm_report is None:
            return "N/A"
        images = vlm_report["images"]
        passed = sum(1 for image in images if str(image["verdict"]).lower() == "pass")
        return f"{passed}/{len(images)} ({100 * passed / len(images):.0f}%)" if images else "0/0"


class BeadStatus:
    """Whether the fault a finding names is still an open task, from ``.beads/issues.jsonl``."""

    @staticmethod
    def read(path: Path) -> Optional[Dict[str, str]]:
        """Return the status of every task by its id, or None where the list is missing, as in a copy of the scripts alone."""
        if not path.is_file():
            return None
        beads = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return {bead["id"]: bead["status"] for bead in beads}

    @staticmethod
    def note(bead: str, statuses: Optional[Mapping[str, str]]) -> str:
        """Return what the report says about the task a failed check names.

        A closed task beside a failed check means that its fault is back, or that the check names the wrong one.
        """
        if statuses is None:
            return f"Names the task `{bead}`; whether it is open is unknown, because the list of the tasks is missing"
        status = statuses.get(bead)
        if status is None:
            return f"Names the task `{bead}`, which does not exist"
        if status == "closed":
            return f"The task `{bead}` is closed: its fault is back, or this is another one"
        return f"Known fault, task `{bead}`"


def write_audit_json(results: Sequence[ScenarioAuditResult], out_path: Path) -> Path:
    """Write every result to ``audit_deterministic.json`` and return its path."""
    payload = {
        "schema_version": 1,
        "summary": {"scenarios": len(results), **{f"total_{severity.lower()}": sum(result.count(severity) for result in results) for severity in Severity.ALL}},
        "scenarios": [result.to_dict() for result in results],
    }
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path


class MarkdownReport:
    """``AUDIT_REPORT.md``: scorecard, findings by severity, changes against a baseline, skipped checks."""

    TITLES: ClassVar[Mapping[str, str]] = {
        Severity.P0: "P0 — Plain Wrong / Broken Invariants",
        Severity.P1: "P1 — Physically Implausible or Misleading",
        Severity.P2: "P2 — Polish & Minor Findings",
    }

    @classmethod
    def render(cls, results: Sequence[ScenarioAuditResult], bead_statuses: Optional[Mapping[str, str]]) -> str:
        """Return the report over one or more scenarios as Markdown."""
        lines = ["# HiSim Plausibility Audit", "", *cls._scorecard(results)]
        for severity, title in cls.TITLES.items():
            entries = [(result, finding) for result in results for finding in result.findings if finding.severity == severity]
            lines += ["", f"## {title} ({len(entries)})", ""]
            if not entries:
                lines.append("_None._")
            for number, (result, finding) in enumerate(entries, start=1):
                lines += cls._finding(number, result, finding, bead_statuses)
        if any(result.deltas or result.comparison_note for result in results):
            lines += cls._deltas(results)
        return "\n".join([*lines, *cls._skipped(results), ""])

    @staticmethod
    def _cell(text: str) -> str:
        """Return a text on one line that cannot end a table cell."""
        return " ".join(text.split()).replace("|", "\\|")

    @classmethod
    def _scorecard(cls, results: Sequence[ScenarioAuditResult]) -> List[str]:
        """Return the table with one row per scenario and one column per check family."""
        titles = [title for _, title in Family.TITLES]
        lines = [
            "## Scorecard", "",
            f"| Scenario | {' | '.join(titles)} | Images passed | Findings (P0 / P1 / P2) |",
            "|" + "---|" * (len(titles) + 3),
        ]
        for result in results:
            families = " | ".join(result.family_status[family] for family, _ in Family.TITLES)
            counts = " / ".join(str(result.count(severity)) for severity in Severity.ALL)
            lines.append(f"| `{result.scenario_id}` | {families} | {ImageFindings.pass_rate(result.vlm_report)} | {counts} |")
        return lines

    @classmethod
    def _finding(cls, number: int, result: ScenarioAuditResult, finding: Finding, bead_statuses: Optional[Mapping[str, str]]) -> List[str]:
        """Return the lines of one finding: summary and file, then detail, known fault, and whether the baseline has it."""
        lines = [f"{number}. **`[{finding.scenario_id}]` `{finding.check_id}`** — {cls._cell(finding.summary)} (`{finding.evidence_path}`)"]
        if finding.detail:
            lines.append(f"   - {cls._cell(finding.detail)}")
        if finding.bead:
            lines.append(f"   - {BeadStatus.note(finding.bead, bead_statuses)}")
        if result.baseline_findings is not None:
            is_old = (finding.check_id, finding.subject) in result.baseline_findings
            lines.append("   - The baseline has it too" if is_old else "   - **New**: the baseline does not have it")
        return lines

    @classmethod
    def _deltas(cls, results: Sequence[ScenarioAuditResult]) -> List[str]:
        """Return the metrics of every scenario that moved past the threshold against the baseline."""
        limits = f"> {BaselineComparison.LARGEST_CHANGE_IN_PERCENT:g} % or > {BaselineComparison.LARGEST_TEMPERATURE_CHANGE_IN_KELVIN:g} K"
        lines = ["", f"## Changes against the baseline ({limits})", ""]
        for result in results:
            flagged = [delta for delta in result.deltas if delta.flagged]
            lines += [f"### `{result.scenario_id}`: {len(flagged)} of {len(result.deltas)} metrics", ""]
            if flagged:
                lines += ["| Metric | Baseline | This run | Change | Change in % | Why |", "|---|---:|---:|---:|---:|---|"]
            for delta in flagged:
                percent = "" if delta.rel_delta_percent is None else f"{delta.rel_delta_percent:+.1f}"
                numbers = f"{delta.baseline_value:.4g} | {delta.current_value:.4g} | {delta.abs_delta:+.4g} {delta.unit} | {percent}"
                lines.append(f"| `{cls._cell(delta.metric)}` | {numbers} | {delta.reason} |")
            lines += [*([""] if flagged else []), *([result.comparison_note, ""] if result.comparison_note else [])]
        return lines

    @classmethod
    def _skipped(cls, results: Sequence[ScenarioAuditResult]) -> List[str]:
        """Return every check that was not judged, with its reason."""
        lines = ["", f"## Skipped checks ({sum(len(result.skipped) for result in results)})", ""]
        for result in results:
            for entry in result.skipped:
                subject = f" ({cls._cell(entry.subject)})" if entry.subject else ""
                lines.append(f"- `[{result.scenario_id}]` `{entry.check_id}`{subject}: {cls._cell(entry.reason)}")
        return lines
