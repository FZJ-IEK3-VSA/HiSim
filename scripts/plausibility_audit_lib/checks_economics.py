"""P1 checks of the lifecycle costs: device prices, the cost report's own range checks, and the facts grants need."""

from __future__ import annotations

import datetime
from dataclasses import replace
from typing import ClassVar, Dict, List, Optional, Sequence, Tuple

from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.catalog_entries import DeviceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import ExportFileNames
from hisim.economics.plausibility import CheckStatus, run_plausibility_checks
from hisim.economics.reporting.summary import render_plausibility_findings
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.serialization import SerializationFileNames, read_inputs, read_results
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType
from scripts.plausibility_audit_lib.catalogue import AuditLog, Check, Checks, Evidence, Family
from scripts.plausibility_audit_lib.run_data import RunData


class EconomicsChecks:
    """Family 5: what the lifecycle cost engine wrote for the run is plausible."""

    #: The facts about the building without which no grant rule can decide.
    CORE_BUILDING_FACTS: ClassVar[Tuple[str, ...]] = ("construction_year", "heated_floor_area_in_m2")

    @classmethod
    def run(cls, run: RunData, log: AuditLog, lifecycle_skipped_reason: Optional[str]) -> None:
        """Judge prices, report checks and grants; all are skipped for a run without lifecycle costs.

        Args:
            run: The files of the run.
            log: Takes the outcomes.
            lifecycle_skipped_reason: Why the runner left the lifecycle costs out, when it did.
        """
        directory = str(run.results_dir)
        matrix = read_results(directory)
        if matrix is None or not matrix.results or not (run.results_dir / SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME).is_file():
            missing = f"the run has no {ExportFileNames.LIFECYCLE_COSTS_FILE_NAME} or no {SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME}"
            for check in Checks.all():
                if check.family == Family.ECONOMICS:
                    log.skip(check, lifecycle_skipped_reason or missing)
            return
        inputs = read_inputs(directory)
        cls._measure_costs(matrix, log)
        DevicePriceChecks.run(run, log, next(iter(matrix.results.values())), inputs.cost_facts)
        cls._judge_report_checks(run, log, matrix, inputs)
        cls._judge_subsidy_context(run, log, matrix, inputs)

    @staticmethod
    def _measure_costs(matrix: EvaluationMatrix, log: AuditLog) -> None:
        """Keep the net present cost of every perspective, in total and by category, for the comparison with a baseline."""
        for perspective, result in matrix.results.items():
            log.measure(f"npv:{perspective}.total", result.total_npv_in_euro.best_estimate, "EUR")
            for category, value in result.npv_by_category.items():
                log.measure(f"npv:{perspective}.{category.value}", value.best_estimate, "EUR")

    @staticmethod
    def _judge_report_checks(run: RunData, log: AuditLog, matrix: EvaluationMatrix, inputs: EvaluationInputs) -> None:
        """Judge the panel of plausibility checks the lifecycle report prints, with the bounds of ``plausibility_checks.json``.

        The panel of a run shorter than a year warns that its costs are extrapolated, which says nothing about HiSim.
        """
        if not run.is_full_year:
            log.skip(Checks.LIFECYCLE_REPORT_CHECKS, "the run is shorter than a year, its yearly costs are extrapolated")
            return
        heat_without_hot_water = inputs.annual_heat_demand() if inputs.heat_cost_omits_hot_water() else None
        panel = run_plausibility_checks(
            matrix, simulated_period_fraction=inputs.simulated_period_fraction, heat_without_hot_water_in_kwh=heat_without_hot_water
        )
        for row in render_plausibility_findings(panel):
            log.judge(
                Checks.LIFECYCLE_REPORT_CHECKS, row.status == CheckStatus.PASS,
                Evidence(
                    f"The lifecycle report flags '{row.name}': {row.value.strip()}, expected {row.expected.strip()}", f"{row.status}. {row.detail}".strip(),
                    run.path(ExportFileNames.LIFECYCLE_COSTS_FILE_NAME),
                ),
                row.name,
            )

    @classmethod
    def _judge_subsidy_context(cls, run: RunData, log: AuditLog, matrix: EvaluationMatrix, inputs: EvaluationInputs) -> None:
        """Judge that a run that applies grants and gets none at least told the grant rules the building's core facts."""
        with_grants = [result for result in matrix.results.values() if result.parameters.apply_subsidies]
        if not with_grants:
            log.skip(Checks.SUBSIDY_CONTEXT, "no perspective applies grants")
            return
        zero = UncertainValue.ZERO
        granted = sum(abs(result.npv_by_category.get(CostCategory.SUBSIDY, zero).best_estimate) for result in with_grants)
        missing = [name for name in cls.CORE_BUILDING_FACTS if getattr(inputs.subsidy_context.building, name) is None]
        log.judge(
            Checks.SUBSIDY_CONTEXT, granted > 0.0 or not missing,
            Evidence(
                f"The run applies grants and gets 0 EUR, and the grant rules do not know the building's {', '.join(missing)}",
                "subsidy_context.building of the file lacks them or holds null.", run.path(SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME),
            ),
        )


class DevicePriceChecks:
    """Family 5: unit price and maintenance rate of every priced device, against the newest row of the cost database.

    The audit has no price bands of its own. A run priced from an older row shows where that row lies outside the band
    of the newest one; any run shows a wrong size or unit.
    """

    #: The device whose maintenance rate has a task of its own.
    BATTERY_MAINTENANCE_BEAD: ClassVar[str] = "hisim-audit-battery-maint-cost-u2v3"
    #: Rounding of a sum that was written as text, relative.
    TOLERANCE: ClassVar[float] = 1e-6

    @classmethod
    def run(cls, run: RunData, log: AuditLog, result: LifecycleCostResult, devices: Sequence[SubjectCostFacts]) -> None:
        """Judge every device the first perspective of the run buys."""
        country = result.parameters.country
        rows = cls.newest_rows(country, datetime.date.today().year)
        if not devices:
            for check in (Checks.UNIT_PRICE, Checks.MAINTENANCE_RATE):
                log.skip(check, "the run has no device with cost facts")
        for device in devices:
            breakdown = result.component_breakdowns.get(device.subject)
            investment = 0.0 if breakdown is None else breakdown.investment_gross_in_euro.best_estimate
            row = rows.get(device.facts.asset_class)
            reason = cls._why_not_judged(device, investment, row, country)
            if reason is not None or row is None:
                for check in (Checks.UNIT_PRICE, Checks.MAINTENANCE_RATE):
                    log.skip(check, reason or "", device.subject)
                continue
            cls._judge_unit_price(run, log, device, investment, row)
            if not result.timeline.entries:
                log.skip(Checks.MAINTENANCE_RATE, f"the run has no {ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} with the yearly costs", device.subject)
                continue
            cls._judge_maintenance(run, log, device, cls.first_year_maintenance_in_euro(result, device.subject) / investment, row)

    @staticmethod
    def newest_rows(country: str, year: int) -> Dict[ComponentType, DeviceEntry]:
        """Return the newest row of every device type in ``devices_<country>.json`` that is valid by ``year``.

        A row for a later year is a projection and no measure for today's price.
        """
        rows: Dict[ComponentType, DeviceEntry] = {}
        for entry in CostDatabase().devices.get(country, []):
            known = rows.get(entry.component_type)
            if entry.valid_from_year <= year and (known is None or known.valid_from_year < entry.valid_from_year):
                rows[entry.component_type] = entry
        return rows

    @staticmethod
    def _why_not_judged(device: SubjectCostFacts, investment: float, row: Optional[DeviceEntry], country: str) -> Optional[str]:
        """Return why a device's price cannot be judged, or None when it can."""
        if row is None:
            return f"devices_{country}.json has no row for {device.facts.asset_class.value}"
        if investment <= 0.0:
            return "the run does not buy the device"
        if row.per_unit is not None and row.size_unit != device.facts.size_unit:
            return f"the newest row is priced per {row.per_unit}, the device states its size in {device.facts.size_unit.value}"
        return None

    @classmethod
    def _judge_unit_price(cls, run: RunData, log: AuditLog, device: SubjectCostFacts, investment: float, row: DeviceEntry) -> None:
        """Judge the price per size unit the run paid against the row's band at the installed size, scaling included."""
        band = row.investment_for_size(device.facts.size)
        for part in (row.fixed_installation_cost_in_euro, row.planning_cost_in_euro):
            band = band + part
        units = 1.0 if row.per_unit is None else device.facts.size
        unit_name = "EUR" if row.per_unit is None else f"EUR/{row.per_unit}"
        price = investment / (device.facts.count * units)
        cls._judge_band(run, log, Checks.UNIT_PRICE, device, row, (price, band.scale(1.0 / units), unit_name, 1.0))

    @classmethod
    def _judge_maintenance(cls, run: RunData, log: AuditLog, device: SubjectCostFacts, rate: float, row: DeviceEntry) -> None:
        """Judge the maintenance of the first year as a share of the investment against the row's band."""
        is_battery = device.facts.asset_class is ComponentType.BATTERY
        check = replace(Checks.MAINTENANCE_RATE, bead=cls.BATTERY_MAINTENANCE_BEAD) if is_battery else Checks.MAINTENANCE_RATE
        cls._judge_band(run, log, check, device, row, (rate, row.maintenance_rate_per_year, "%/a", 100.0))

    @classmethod
    def _judge_band(
        cls, run: RunData, log: AuditLog, check: Check, device: SubjectCostFacts, row: DeviceEntry, judged: Tuple[float, UncertainValue, str, float]
    ) -> None:
        """Judge a value against a band of a row; ``judged`` is the value, the band, their unit and the factor to print them in it."""
        value, band, unit, factor = judged
        if band.minimum == band.maximum:
            log.skip(check, f"{row.entry_key} states one value and no band", device.subject)
            return
        low, high = band.minimum * factor, band.maximum * factor
        what = "unit price" if check is Checks.UNIT_PRICE else "maintenance rate"
        log.judge(
            check, band.minimum * (1.0 - cls.TOLERANCE) <= value <= band.maximum * (1.0 + cls.TOLERANCE),
            Evidence(
                f"The {what} of '{device.subject}' is {value * factor:,.4g} {unit}, outside {low:,.4g} to {high:,.4g}",
                f"Band of {row.entry_key} for {device.facts.size:g} {device.facts.size_unit.value}.", run.path(ExportFileNames.LIFECYCLE_COSTS_FILE_NAME),
            ),
            device.subject,
        )

    @staticmethod
    def first_year_maintenance_in_euro(result: LifecycleCostResult, subject: str) -> float:
        """Return the maintenance booked for a subject in the first year after the purchase, in EUR."""
        entries: List[float] = [
            entry.amount_in_euro.best_estimate
            for entry in result.timeline.entries
            if entry.subject == subject and entry.year == 1 and entry.category is CostCategory.MAINTENANCE
        ]
        return sum(entries)
