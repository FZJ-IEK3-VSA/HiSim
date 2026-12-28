"""Every check of the plausibility audit, and the record of how each one came out."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import ClassVar, Dict, List, Tuple

from scripts.plausibility_audit_lib.models import Finding, Severity, SkippedCheck


class Family:
    """The check families, one column of the scorecard each (``roadmap/plausibility_audit_spec.md`` §3, 1 to 5)."""

    BALANCE: ClassVar[str] = "balance_integrity"
    CONSISTENCY: ClassVar[str] = "cross_file_consistency"
    SIZING: ClassVar[str] = "sizing_plausibility"
    COMFORT: ClassVar[str] = "thermal_comfort"
    ECONOMICS: ClassVar[str] = "lifecycle_economics"
    #: Every family with its column title, in the order of the columns.
    TITLES: ClassVar[Tuple[Tuple[str, str], ...]] = (
        (BALANCE, "Balance & Integrity"),
        (CONSISTENCY, "Cross-File KPI/Sankey"),
        (SIZING, "Sizing"),
        (COMFORT, "Thermal & Comfort"),
        (ECONOMICS, "Economics"),
    )


@dataclass(frozen=True)
class Check:
    """One check of the catalogue.

    Attributes:
        check_id: Its name in the reports.
        family: The :class:`Family` it belongs to.
        severity: The severity of its findings.
        bead: The open task about the fault that makes it fail on today's HiSim; empty when it is expected to pass.
    """

    check_id: str
    family: str
    severity: str
    bead: str = ""


class Checks:
    """The catalogue: each check of the specification's §3 once, in its order."""

    BALANCE_VERDICT: ClassVar[Check] = Check("balance_verdict", Family.BALANCE, Severity.P0)
    LOOP_FAULTS: ClassVar[Check] = Check("balance_loop_faults", Family.BALANCE, Severity.P0)
    UNLINKED: ClassVar[Check] = Check("balance_unlinked", Family.BALANCE, Severity.P0)
    UNMETERED: ClassVar[Check] = Check("balance_unmetered", Family.BALANCE, Severity.P0)
    UNDECLARED: ClassVar[Check] = Check("balance_undeclared", Family.BALANCE, Severity.P0)
    COMPONENT_CLOSURE: ClassVar[Check] = Check("balance_component_closure", Family.BALANCE, Severity.P0)
    METER_AGREEMENT: ClassVar[Check] = Check("balance_meter_agreement", Family.BALANCE, Severity.P0)
    RESULTS_FINITE: ClassVar[Check] = Check("results_not_finite", Family.BALANCE, Severity.P0)
    KPIS_FINITE: ClassVar[Check] = Check("kpis_not_finite", Family.BALANCE, Severity.P0)
    ROW_COUNT: ClassVar[Check] = Check("csv_row_count_mismatch", Family.BALANCE, Severity.P0)
    DEFROST_HEAT: ClassVar[Check] = Check("dead_defrost_heat", Family.BALANCE, Severity.P0)
    DEFROST_EVENTS: ClassVar[Check] = Check("dead_defrost_events", Family.BALANCE, Severity.P0)
    COOLING_SANKEY: ClassVar[Check] = Check(
        "spurious_cooling_sankey", Family.BALANCE, Severity.P0, "hisim-audit-sankey-defrost-net-c3d4"
    )

    EMS_GRID_IMPORT: ClassVar[Check] = Check(
        "ems_grid_import_mismatch", Family.CONSISTENCY, Severity.P0, "hisim-audit-ems-grid-kpis-e5f6"
    )
    BUFFER_LOSS: ClassVar[Check] = Check(
        "buffer_standby_loss_mismatch", Family.CONSISTENCY, Severity.P0, "hisim-audit-buffer-loss-sign-s9t0"
    )
    BATTERY_LOSS: ClassVar[Check] = Check("battery_loss_mismatch", Family.CONSISTENCY, Severity.P0)
    SANKEY_PEAKS: ClassVar[Check] = Check("sankey_peak_mismatch", Family.CONSISTENCY, Severity.P0)
    KPI_PEAKS: ClassVar[Check] = Check("kpi_peak_mismatch", Family.CONSISTENCY, Severity.P0)
    COP_FROM_RESULTS: ClassVar[Check] = Check("monthly_heat_below_electricity", Family.CONSISTENCY, Severity.P0)
    COP_OF_MONTHLY_FILE: ClassVar[Check] = Check(
        "monthly_cop_below_one", Family.CONSISTENCY, Severity.P0, "hisim-audit-monthly-cop-spf-g7h8"
    )
    KPI_SPELLING: ClassVar[Check] = Check(
        "kpi_spelling_typo", Family.CONSISTENCY, Severity.P0, "hisim-audit-kpi-suffiency-typo-u1v2"
    )
    KPI_NEGATIVE: ClassVar[Check] = Check("kpi_negative_energy", Family.CONSISTENCY, Severity.P0)

    PLAUSIBILITY_RANGE: ClassVar[Check] = Check("plausibility_range", Family.SIZING, Severity.P1)
    PV_ROOF_SHARE: ClassVar[Check] = Check(
        "pv_area_exceeds_single_slope", Family.SIZING, Severity.P1, "hisim-pv-sizing-plausible-c620"
    )
    BATTERY_CAPACITY: ClassVar[Check] = Check("battery_larger_than_its_law", Family.SIZING, Severity.P1)
    BUFFER_U_VALUE: ClassVar[Check] = Check(
        "buffer_high_u_value", Family.SIZING, Severity.P1, "hisim-audit-buffer-u-value-a2b3"
    )
    BUFFER_LOSS_SHARE: ClassVar[Check] = Check(
        "buffer_standby_loss_high", Family.SIZING, Severity.P1, "hisim-audit-buffer-u-value-a2b3"
    )
    SPF_SPACE_HEATING: ClassVar[Check] = Check("hp_spf_sh_out_of_band", Family.SIZING, Severity.P1)
    SPF_HOT_WATER: ClassVar[Check] = Check("hp_spf_dhw_out_of_band", Family.SIZING, Severity.P1)
    GAS_BOILER_EFFICIENCY: ClassVar[Check] = Check("gas_boiler_efficiency_out_of_band", Family.SIZING, Severity.P1)

    INDOOR_MINIMUM: ClassVar[Check] = Check("indoor_far_below_set_point", Family.COMFORT, Severity.P1)
    INDOOR_COLD_HOURS: ClassVar[Check] = Check("indoor_hours_below_set_point", Family.COMFORT, Severity.P1)
    INDOOR_HOT_HOURS: ClassVar[Check] = Check("indoor_hours_above_26c", Family.COMFORT, Severity.P1)
    EMITTER_ABOVE_DESIGN: ClassVar[Check] = Check("emitter_above_design_supply", Family.COMFORT, Severity.P1)
    EMITTER_DIFFERENCE: ClassVar[Check] = Check("emitter_max_delta_t_exceeded", Family.COMFORT, Severity.P1)
    HOT_WATER_UNMET: ClassVar[Check] = Check("dhw_unmet_above_1pct", Family.COMFORT, Severity.P1)
    HOT_WATER_SUPPLY_LIMIT: ClassVar[Check] = Check(
        "hp_dhw_supply_exceeds_refrigerant_max", Family.COMFORT, Severity.P1, "hisim-dhw-refrigerant-limit-m3w8"
    )
    HOT_WATER_SUPPLY_HOURS: ClassVar[Check] = Check("hp_dhw_supply_above_65c", Family.COMFORT, Severity.P1)
    RUN_LENGTH: ClassVar[Check] = Check("hp_short_cycling_duration", Family.COMFORT, Severity.P1)
    STARTS: ClassVar[Check] = Check("hp_excessive_starts", Family.COMFORT, Severity.P1)

    UNIT_PRICE: ClassVar[Check] = Check(
        "unit_price_out_of_band", Family.ECONOMICS, Severity.P1, "hisim-audit-hp-pv-tank-capex-y6z7"
    )
    MAINTENANCE_RATE: ClassVar[Check] = Check(
        "maintenance_rate_out_of_band", Family.ECONOMICS, Severity.P1, "hisim-audit-hp-pv-tank-capex-y6z7"
    )
    LIFECYCLE_REPORT_CHECKS: ClassVar[Check] = Check("lifecycle_report_warning", Family.ECONOMICS, Severity.P1)
    SUBSIDY_CONTEXT: ClassVar[Check] = Check(
        "subsidy_context_incomplete", Family.ECONOMICS, Severity.P1, "hisim-audit-subsidy-building-ctx-s0t1"
    )

    @classmethod
    def all(cls) -> Tuple[Check, ...]:
        """Return every check of the catalogue, in its order."""
        return tuple(value for value in vars(cls).values() if isinstance(value, Check))


@dataclass(frozen=True)
class Evidence:
    """What a check says when it fails.

    Attributes:
        summary: One sentence with the number that is wrong.
        detail: The numbers and names behind it.
        path: The file that shows it.
    """

    summary: str
    detail: str
    path: str


@dataclass
class AuditLog:
    """Collects how each check of one scenario came out: failed, passed or skipped.

    Example: ``log.judge(Checks.ROW_COUNT, rows == steps, Evidence(...))`` records a finding or a pass, and
    ``log.skip(Checks.ROW_COUNT, "the run has no all_results.csv")`` the reason why there is neither.
    """

    scenario_id: str
    findings: List[Finding] = field(default_factory=list)
    skipped: List[SkippedCheck] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)
    metric_units: Dict[str, str] = field(default_factory=dict)
    _judged: Dict[str, bool] = field(default_factory=dict)

    def judge(self, check: Check, is_plausible: bool, evidence: Evidence, subject: str = "") -> None:
        """Record one judgement of a check: a pass, or a finding that names the check's known fault.

        Args:
            check: The check.
            is_plausible: Whether the run passes it.
            evidence: What the finding says; unused for a pass.
            subject: What the check judged, a component for instance; empty for a check of the whole run.
        """
        self._judged[check.check_id] = self._judged.get(check.check_id, True) and is_plausible
        if not is_plausible:
            self.findings.append(
                Finding(
                    check.severity, check.family, check.check_id, evidence.summary, evidence.detail, evidence.path,
                    self.scenario_id, subject, check.bead,
                )
            )

    def skip(self, check: Check, reason: str, subject: str = "") -> None:
        """Record that a check, or one subject of it, was not judged, and why."""
        self.skipped.append(SkippedCheck(check.check_id, check.family, reason, subject))

    def measure(self, name: str, value: float, unit: str) -> None:
        """Keep a number of the run for the comparison with a baseline; a number that is not finite is left out."""
        if math.isfinite(value):
            self.metrics[name] = value
            self.metric_units[name] = unit

    def passed(self) -> List[str]:
        """Return the checks that were judged and found nothing."""
        return [check_id for check_id, is_plausible in self._judged.items() if is_plausible]

    def require_every_check(self) -> None:
        """Refuse a log in which a check of the catalogue is neither judged nor skipped.

        Raises:
            RuntimeError: If one is missing: a check that disappears without a word would look like a pass.
        """
        seen = set(self._judged) | {skipped.check_id for skipped in self.skipped}
        missing = [check.check_id for check in Checks.all() if check.check_id not in seen]
        if missing:
            raise RuntimeError(f"The audit of {self.scenario_id} says nothing about: {', '.join(missing)}.")

    def family_status(self) -> Dict[str, str]:
        """Return the scorecard cell of every family.

        ``FAIL (2 P0, 1 P1)`` with a P0 finding, ``WARN (1 P1)`` with others only, ``PASS (7)`` with the number of checks
        judged, ``SKIP`` when none could run; the number of skipped checks follows where there are some.
        """
        status: Dict[str, str] = {}
        for family, _ in Family.TITLES:
            family_ids = {check.check_id for check in Checks.all() if check.family == family}
            counts = {
                severity: sum(1 for finding in self.findings if finding.family == family and finding.severity == severity)
                for severity in Severity.ALL
            }
            judged = family_ids & set(self._judged)
            found = ", ".join(f"{count} {severity}" for severity, count in counts.items() if count)
            if found:
                cell = f"{'FAIL' if counts[Severity.P0] else 'WARN'} ({found})"
            else:
                cell = f"PASS ({len(judged)})" if judged else "SKIP"
            skipped = {entry.check_id for entry in self.skipped if entry.family == family} - judged
            status[family] = f"{cell}, {len(skipped)} skipped" if skipped and judged else cell
        return status
