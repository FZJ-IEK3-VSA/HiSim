"""Cost audit table.

`cost_audit.csv` audits the inputs: one row per declared cost subject with asset class, size, resolved unit price and
band, lifetime, price origin and sources, gross investment and subsidies with binding caps; it catches mis-sized
components and unit mix-ups. This is verification code on the engine side: it may import the database and evaluator,
never the report modules.
"""

from __future__ import annotations

import csv
import os
from typing import Any, ClassVar, Dict, List, Optional

from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.evaluator import EvaluationInputs, effective_price_basis_year
from hisim.economics.input_audit import InputAuditReport, OriginKind, ResolvedInputRow, price_basis
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ResolvedSource
from hisim.economics.results import LifecycleCostResult
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import Units


class AuditFileNames:
    """Names of the audit files written next to the results."""

    COST_AUDIT_FILE_NAME = "cost_audit.csv"


class AuditThresholds:
    """Size bounds above which the audit flags a declaration as a likely wiring mistake.

    A flag is only a note in the audit row, never an error or a changed number. Bounds are per size unit and set where
    a residential declaration stops being believable: a thousand kW, kWh or m² is an apartment block, a hundred
    thousand litres a tank farm, ten thousand unitless devices a typo.
    """

    #: Size above which a declaration is almost certainly a wiring mistake, per size unit.
    #: Keyed by the units `ComponentCostFacts.SUPPORTED_SIZE_UNITS` allows.
    IMPLAUSIBLE_SIZE_BY_UNIT: ClassVar[Dict[Units, float]] = {
        Units.KILOWATT: 1e3,
        Units.KWH: 1e3,
        Units.SQUARE_METER: 1e3,
        Units.LITER: 1e5,
        Units.ANY: 1e4,
    }

    @classmethod
    def implausible_size(cls, size_unit: Units) -> float:
        """Return the size bound for one unit, falling back to the unitless bound for a unit without its own.

        Args:
            size_unit: The unit the declared size is stated in.

        Returns:
            The size above which the row is flagged.
        """
        return cls.IMPLAUSIBLE_SIZE_BY_UNIT.get(size_unit, cls.IMPLAUSIBLE_SIZE_BY_UNIT[Units.ANY])


def build_input_audit(
    inputs: EvaluationInputs,
    database: CostDatabase,
    parameters: EconomicParameters,
    result: Optional[LifecycleCostResult] = None,
) -> InputAuditReport:
    """Resolve every declared fact against the cost database once, into the typed input audit.

    Per subject it determines which unit price applied and where it came from: a per-field config override (which wins
    whether or not a database entry exists), a database entry with its `valid_from_year` key and source ids, or
    nothing. It adds the gross investment and subsidy outcome from the evaluated result and flags a missing database
    entry, an override without `override_source`, and a size above `AuditThresholds.implausible_size`. The CSV writer
    and the HTML report both render this one report, and it is persisted so a report can be rebuilt without a cost
    database.

    Args:
        inputs: The declared facts, normally from `economic_inputs.json`.
        database: The cost database to resolve against; the price basis year comes from it and
            `inputs.simulation_year`.
        parameters: Economic parameters, for the country and an explicit price basis year.
        result: One evaluated perspective, supplying gross investment and subsidy decisions per subject. Without it the
            audit has origins, prices and flags but no amounts.

    Returns:
        An `InputAuditReport` with the price basis year, one row per declared subject and the source registry
            entries the evaluation cited.
    """
    year = effective_price_basis_year(parameters, database, inputs.simulation_year)
    decisions_by_subject = (
        {decision.measure_subject: decision for decision in result.subsidy_decisions} if result else {}
    )
    rows: List[ResolvedInputRow] = []
    for subject_facts in inputs.cost_facts:
        facts = subject_facts.facts
        flags: List[str] = []
        entry = None
        try:
            entry = database.get_device_entry(facts.asset_class, year, parameters.country)
        except CostDataError:
            flags.append("no database entry")
        # A stated purchase price (a reader's quote) wins over the investment override, as it does
        # in the engine: it is what the year-0 purchase was priced at.
        stated = (
            facts.purchase_cost_override_in_euro
            if facts.purchase_cost_override_in_euro is not None
            else facts.investment_cost_override_in_euro
        )
        if stated is not None:
            origin_kind = OriginKind.ORIGIN_OVERRIDE
            unit_price: Optional[UncertainValue] = stated
            if not facts.override_source:
                flags.append("override without source")
        elif entry is not None:
            origin_kind, unit_price = OriginKind.ORIGIN_DATABASE, entry.specific_investment
        else:
            origin_kind, unit_price = OriginKind.ORIGIN_UNRESOLVED, None
        lifetime = facts.lifetime_override_in_years
        if lifetime is None and entry is not None:
            lifetime = entry.service_life_in_years
        if facts.size > AuditThresholds.implausible_size(facts.size_unit):
            flags.append(f"size {facts.size:,.0f} {facts.size_unit.value} looks implausible")
        breakdown = result.component_breakdowns.get(subject_facts.subject) if result else None
        decision = decisions_by_subject.get(subject_facts.subject)
        caps = {}
        if decision:
            for award in decision.applied:
                bound = (
                    [slot.value for slot, is_bound in award.caps_binding_per_slot.items() if is_bound]
                    if award.caps_binding_per_slot is not None
                    else []
                )
                if bound:
                    caps[award.scheme_id] = bound
        anyway_credit = (
            result.anyway_credits.get(subject_facts.subject) if result else None
        )
        rows.append(
            ResolvedInputRow(
                subject=subject_facts.subject,
                asset_class=facts.asset_class.value,
                size=facts.size,
                size_unit=facts.size_unit.value,
                origin_kind=origin_kind,
                override_source=facts.override_source,
                entry_key=entry.entry_key if entry is not None else None,
                source_ids=list(entry.cited_source_ids()) if entry is not None else [],
                unit_price_in_euro=unit_price,
                lifetime_in_years=lifetime,
                investment_gross_in_euro=breakdown.investment_gross_in_euro if breakdown else None,
                subsidies_nominal_in_euro=breakdown.subsidies_nominal_in_euro if breakdown else None,
                subsidy_scheme_ids=[award.scheme_id for award in decision.applied] if decision else [],
                caps_binding_by_scheme=caps,
                # The anyway (Sowieso) share behind this subject's anyway credit and the cost it
                # was applied to, so the audited credit is a multiplication the reader can check.
                anyway_share=anyway_credit.share if anyway_credit is not None else None,
                anyway_basis_in_euro=(
                    anyway_credit.basis_in_euro if anyway_credit is not None else None
                ),
                flags=flags,
            )
        )
    return InputAuditReport(price_basis_year=year, rows=rows, sources=_referenced_sources(database, result))


def _referenced_sources(
    database: CostDatabase, result: Optional[LifecycleCostResult]
) -> List[ResolvedSource]:
    """Return the source entries this evaluation cited, resolved and sorted by id.

    Combines the cost database's referenced ids (`SourceRegistry.referenced_ids`) and the subsidy catalog's, found
    through the result's ledger and `source_resolver`.
    """
    referenced = set(database.sources.referenced_ids())
    resolver = dict(result.source_resolver or {}) if result is not None else {}
    if result is not None and result.ledger is not None:
        for record in result.ledger.records:
            referenced.update(source_id for source_id in record.source_ids if source_id in resolver)
    sources: List[ResolvedSource] = []
    for source_id in sorted(referenced):
        entry = database.sources.entries.get(source_id)
        resolved = entry.to_resolved() if entry is not None else resolver.get(source_id)
        if resolved is not None:
            sources.append(resolved)
    return sources


def _csv_origin(row: ResolvedInputRow) -> str:
    """Return the CSV's wording for a row's `origin_kind`.

    The wording is kept stable because `cost_audit.csv` is diffed on golden scenarios. UNRESOLVED says so
    instead of claiming a database price.
    """
    if row.origin_kind == OriginKind.ORIGIN_OVERRIDE:
        return f"config override ({row.override_source or 'no source given'})"
    if row.origin_kind == OriginKind.ORIGIN_DATABASE:
        return f"database entry {row.entry_key}"
    return "unresolved - not priced"


def write_cost_audit(audit: InputAuditReport, result_directory: str) -> str:
    """Write `cost_audit.csv`: one semicolon-separated row per declared subject.

    Each row carries the declaration, the price origin and sources, unit price and gross investment as
    min/best_estimate/max, the lifetime, the applied subsidy schemes and which caps bound in which slot. "Price basis"
    precedes the unit-price columns because a database price is euro per size unit while an override is an absolute
    amount. The column set and wording are kept stable so data changes show up as a reviewable diff on golden
    scenarios.

    Args:
        audit: The resolved report from `build_input_audit`.
        result_directory: Where to write it, next to the run's other results.

    Returns:
        The path written.
    """
    path = os.path.join(result_directory, AuditFileNames.COST_AUDIT_FILE_NAME)
    rows: List[List[Any]] = []
    header = [
        "Subject",
        "Asset class",
        "Size",
        "Unit",
        "Investment origin",
        "Sources",
        "Price basis",
        "Unit price min",
        "Unit price best_estimate",
        "Unit price max",
        "Lifetime [a]",
        "Gross investment min [EUR]",
        "Gross investment best_estimate [EUR]",
        "Gross investment max [EUR]",
        "Subsidy schemes",
        "Subsidy min [EUR]",
        "Subsidy best_estimate [EUR]",
        "Subsidy max [EUR]",
        "Caps binding (slots)",
        "Anyway share",
        # The credit is share x basis; the basis is the second number a reader needs to check it.
        "Anyway basis [EUR]",
    ]
    for row in audit.rows:
        unit_price, gross, subsidy = (
            row.unit_price_in_euro, row.investment_gross_in_euro, row.subsidies_nominal_in_euro
        )
        rows.append(
            [
                row.subject,
                row.asset_class,
                row.size,
                row.size_unit,
                _csv_origin(row),
                " ".join(row.source_ids),
                price_basis(row),
                unit_price.minimum if unit_price else "",
                unit_price.best_estimate if unit_price else "",
                unit_price.maximum if unit_price else "",
                row.lifetime_in_years if row.lifetime_in_years is not None else "",
                gross.minimum if gross else "",
                gross.best_estimate if gross else "",
                gross.maximum if gross else "",
                " ".join(row.subsidy_scheme_ids),
                subsidy.minimum if subsidy else "",
                subsidy.best_estimate if subsidy else "",
                subsidy.maximum if subsidy else "",
                "; ".join(f"{scheme}:{','.join(slots)}" for scheme, slots in row.caps_binding_by_scheme.items()),
                row.anyway_share if row.anyway_share is not None else "",
                row.anyway_basis_in_euro if row.anyway_basis_in_euro is not None else "",
            ]
        )
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, delimiter=";")
        writer.writerow(header)
        writer.writerows(rows)
    return path
