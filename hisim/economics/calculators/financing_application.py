"""Lay the loan flows of a perspective's financing plan onto the timeline.

The loan mathematics is in `financing.loan_flows`. This module computes what is financed (the year-0 investment net of
upfront grants), applies a soft-loan scheme's terms to the plan, records each term of the loan in the provenance ledger,
and emits a LOAN_DISBURSEMENT offsetting the year-0 outflow, the optional repayment grant, and the interest and
principal schedule truncated at the horizon. Every loan flow cites the records of the terms it was computed from and
the records of the year-0 entries its principal is a share of.

A repayment grant (Tilgungszuschuss) is a share of the loan principal, not of the measure's gross cost. The subsidy
solver values each measure's repayment grant with `financing.loan_principal_in_euro`, the same per-slot clamping rule
this module uses to size the plan-wide loan (the financed share of the year-0 investment net of upfront grants).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.categories import EngineCategoryRules
from hisim.economics.engine_defaults import EngineDefaults
from hisim.economics.financing import FinancingPlan, LoanType, loan_flows, loan_principal_in_euro
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import PayoutKind, SubsidyAward, SubsidyCatalog, SubsidyDecision
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory


class FinancingConstants:
    """Labels of the financing flows.

    A loan finances the investment as a whole, so its flows are booked under one synthetic subject. The name appears in
    `cash_flow_timeline.csv`, the per-subject breakdowns and the report's amortization chart.
    """

    #: Timeline subject the loan flows are booked under (they belong to no single component).
    FINANCING_SUBJECT = "financing"


@dataclass(frozen=True)
class Year0NetInvestment:
    """The year-0 investment net of upfront support: what a loan share is taken of, with the records behind it.

    A cost-positive euro band in year-0 money, undiscounted. Only upfront subsidies are netted, because only they
    reduce what the borrower has to raise on the day. `provenance_ids` are the records of the entries summed, which
    every loan flow cites because its amount is a share of this sum. Built by :meth:`of` and consumed by
    :func:`build_financing_flows`; the separate type keeps it from being confused with the gross investment or the levy
    basis.
    """

    amount: UncertainValue
    provenance_ids: Tuple[int, ...]

    @property
    def is_financeable(self) -> bool:
        """Whether anything is left to finance after upfront support, tested on the band maximum.

        A band has three slots (minimum, best estimate, maximum), one per price world. Testing the maximum makes "is
        there a loan" one decision for all three slots and finances whenever any world has something left.
        """
        return self.amount.maximum > 0

    @staticmethod
    def principal_entries(entries: Sequence[CashFlowEntry]) -> List[CashFlowEntry]:
        """Return the entries a loan principal is taken of: the year-0 entries of `FINANCING_YEAR0_PRINCIPAL_CATEGORIES`.

        Example: of a year-0 INVESTMENT, a year-0 SUBSIDY, a year-0 MAINTENANCE and a year-3 REPLACEMENT only the first
        two are kept, in their order. Investment, planning and removal are what is paid on the day, and an upfront
        subsidy (negative) reduces it; the evaluator and the staged splice select with this one rule.

        Args:
            entries: Timeline entries, in timeline order.

        Returns:
            The selected entries, in the given order.
        """
        return [
            entry
            for entry in entries
            if entry.year == 0 and entry.category in EngineCategoryRules.FINANCING_YEAR0_PRINCIPAL_CATEGORIES
        ]

    @classmethod
    def of(cls, entries: Sequence[CashFlowEntry]) -> "Year0NetInvestment":
        """Return the sum of the given entries' amounts with the union of their records.

        Example: a 16,000 EUR INVESTMENT citing records (3, 4) and a -4,000 EUR SUBSIDY citing (9,) give 12,000 EUR,
        citing (3, 4, 9). The sum starts at an exact zero and runs in entry order, because float addition is not
        associative and the principal is published.

        Args:
            entries: The entries to net, usually :meth:`principal_entries` of a timeline; cost positive, support
                negative.

        Returns:
            The net amount (an exact zero for no entries) and the sorted, distinct ids of the entries' records.
        """
        total = UncertainValue.exact(0.0)
        for entry in entries:
            total = total + entry.amount_in_euro
        return cls(amount=total, provenance_ids=ProvenanceLedger.union_of_ids(entry.provenance_ids for entry in entries))


def compute_year0_net_investment(timeline: CashFlowTimeline) -> Year0NetInvestment:
    """Sum the year-0 investment categories net of upfront subsidies, with the records of the entries summed.

    SUBSIDY entries are negative, so including them makes the figure net (see `calculators/categories.py`). Reading it
    off the timeline makes the principal match what the timeline charges at year 0, removal and planning costs
    included. `timeline_calculators.FinancingCalculator` calls this after every subject is costed.

    Args:
        timeline: The timeline so far; only year-0 entries in `FINANCING_YEAR0_PRINCIPAL_CATEGORIES` are read.

    Returns:
        The net year-0 outflow as a cost-positive euro band, undiscounted, zero or negative when upfront grants cover
        the investment, with the records of the entries netted.
    """
    return Year0NetInvestment.of(Year0NetInvestment.principal_entries(timeline.entries))


class LoanTerm(str, enum.Enum):
    """A term of a financing plan that a loan flow is computed from; the value is the `FinancingPlan` field it names.

    The financed share sizes the principal; the rate, the term and the repayment shape set the schedule; the repayment
    grant share sets the grant. A soft-loan scheme may state the rate, the term and the grant share
    (`LoanTermRecords.SCHEME_BENEFIT_KEYS`); the financed share and the shape are always the plan's.
    """

    FINANCED_SHARE = "financed_share"
    INTEREST_RATE = "nominal_interest_rate"
    TERM = "term_in_years"
    LOAN_TYPE = "type"
    REPAYMENT_GRANT_SHARE = "repayment_grant_share"


@dataclass(frozen=True)
class RecordedLoanPlan:
    """A financing plan after any soft-loan award, with the ledger id of the record of each of its terms.

    Example: the default plan under no award is ``RecordedLoanPlan(plan=FinancingPlan(), provenance_ids={...})`` with
    five ENGINE_DEFAULT records. Built by `LoanTermRecords.record`; :func:`build_financing_flows` computes the loan from
    `plan` and cites the ids.
    """

    plan: FinancingPlan
    provenance_ids: Mapping[LoanTerm, int]
    #: Eligibility/input records of the applying LOAN_TERMS subsidy scheme, cited by schedule and repayment-grant flows.
    eligibility_provenance_ids: Tuple[int, ...] = ()

    def ids_of(self, terms: Sequence[LoanTerm]) -> Tuple[int, ...]:
        """Return the ledger ids of the records of the given terms, in the given order."""
        return tuple(self.provenance_ids[term] for term in terms)


class LoanTermRecords:
    """Resolves a loan's terms against the soft-loan award and records each term where it comes from.

    A term the applying LOAN_TERMS award states is a value of its scheme (`SubsidyCatalog.provenance_for_scheme`), e.g.
    ``subsidy.DE_KFW_358_LOAN_2024.benefit.interest_rate`` = 0.02 (1/a), citing the scheme's sources and rating. Every
    other term is the plan's, recorded like the fields of `EconomicParameters` (`engine_defaults.EngineDefaults`): with
    the origin the plan's builder states for it (`FinancingPlan.stated_origins`; the staged command states every loan
    term its `--parameters` block sets), whatever its value. A term nobody states (a perspective file, code) is told
    by comparing it with the field's default in `FinancingPlan`, the plan of ``"financing": {}``: equal is
    ENGINE_DEFAULT citing the engine's default table, any other value CONFIG_OVERRIDE naming the default it replaces.

    Example: ``FinancingPlan(financed_share=0.6, nominal_interest_rate=0.035)`` without an award records
    ``financing.financed_share`` = 0.6 and ``financing.nominal_interest_rate`` = 0.035 as CONFIG_OVERRIDE and the
    term of 20 a, the annuity shape and the repayment grant share 0 as ENGINE_DEFAULT.
    """

    #: First element of the dotted path of a plan term's record.
    PARAMETER_PREFIX: ClassVar[str] = "financing"
    #: The source text of a plan term the caller set.
    CONFIGURED_SOURCE_TEXT: ClassVar[str] = "set by the caller in the perspective's financing plan"
    #: Unit of each term as the ledger records it: "1" a share, "1/a" a rate per year, "a" years, None categorical.
    UNITS: ClassVar[Mapping[LoanTerm, Optional[str]]] = MappingProxyType({
        LoanTerm.FINANCED_SHARE: "1",
        LoanTerm.INTEREST_RATE: "1/a",
        LoanTerm.TERM: "a",
        LoanTerm.LOAN_TYPE: None,
        LoanTerm.REPAYMENT_GRANT_SHARE: "1",
    })
    #: The key under a soft-loan scheme's `benefit` that states a term, for the three terms a scheme may set.
    SCHEME_BENEFIT_KEYS: ClassVar[Mapping[LoanTerm, str]] = MappingProxyType({
        LoanTerm.INTEREST_RATE: "interest_rate",
        LoanTerm.TERM: "term",
        LoanTerm.REPAYMENT_GRANT_SHARE: "repayment_grant_rate",
    })

    @staticmethod
    def applying_award(plan: FinancingPlan, decisions: List[SubsidyDecision]) -> Optional[SubsidyAward]:
        """Return the LOAN_TERMS award that sets the plan's terms, or None.

        Only an applied award whose scheme is the plan's `subsidized_by_scheme_id` applies; when several match, the
        last one in decision order wins.

        Args:
            plan: The perspective's financing plan.
            decisions: The perspective's subsidy decisions in subject order.

        Returns:
            The award, or None when the plan names no scheme or no decision applied it.
        """
        found: Optional[SubsidyAward] = None
        for decision in decisions:
            for award in decision.applied:
                if award.payout_kind == PayoutKind.LOAN_TERMS and award.scheme_id == plan.subsidized_by_scheme_id:
                    found = award
        return found

    @staticmethod
    def award_value(award: SubsidyAward, term: LoanTerm) -> Optional[float]:
        """Return the value an award states for a term, or None when it states none.

        Example: an award with ``loan_interest_rate=0.0`` states 0.0 for `INTEREST_RATE`, a rate to keep, not an
        absent one; it states nothing for `FINANCED_SHARE`, which no scheme sets.

        Args:
            award: A LOAN_TERMS award.
            term: The term.

        Returns:
            The stated value, or None.
        """
        stated: Dict[LoanTerm, Optional[float]] = {
            LoanTerm.INTEREST_RATE: award.loan_interest_rate,
            LoanTerm.TERM: award.loan_term_in_years,
            LoanTerm.REPAYMENT_GRANT_SHARE: award.loan_repayment_grant_share,
        }
        return stated.get(term)

    @staticmethod
    def value_of(plan: FinancingPlan, term: LoanTerm) -> Union[float, str]:
        """Return a plan's value of a term as the ledger records it: a number as a float, the loan type as its name.

        Example: ``LoanTermRecords.value_of(FinancingPlan(), LoanTerm.TERM)`` is 20.0 and for `LOAN_TYPE` "ANNUITY".
        """
        value = getattr(plan, term.value)
        return value.value if isinstance(value, LoanType) else float(value)

    @staticmethod
    def plan_record(plan: FinancingPlan, term: LoanTerm) -> ParameterProvenance:
        """Return the record of a term the plan sets: its stated origin, else ENGINE_DEFAULT at the default, else CONFIG_OVERRIDE.

        A term `plan.stated_origins` names is recorded with that statement, also at the default value. Otherwise an
        ENGINE_DEFAULT record cites `EngineDefaults.SOURCE_ID` and is rated as the engine's other defaults are; a
        CONFIG_OVERRIDE record states `CONFIGURED_SOURCE_TEXT` as its source, carries no rating and names the default it replaces.

        Example: for ``FinancingPlan(term_in_years=12)`` and `TERM` the record is ``financing.term_in_years`` = 12.0
        (a), CONFIG_OVERRIDE, detail "replaces the engine default 20".

        Args:
            plan: The perspective's financing plan.
            term: The term.

        Returns:
            The record, not yet interned.
        """
        value = LoanTermRecords.value_of(plan, term)
        default = LoanTermRecords.value_of(FinancingPlan(), term)
        parameter = f"{LoanTermRecords.PARAMETER_PREFIX}.{term.value}"
        replaced = f"replaces the engine default {default:g}" if isinstance(default, float) else f"replaces the engine default {default}"
        stated = plan.stated_origins.get(term.value)
        if stated is not None:
            return stated.record(parameter, value, LoanTermRecords.UNITS[term], default_detail=replaced if value != default else None)
        if value == default:
            return ParameterProvenance(
                parameter=parameter,
                value=value,
                origin=ParameterOrigin.ENGINE_DEFAULT,
                source_ids=(EngineDefaults.SOURCE_ID,),
                unit=LoanTermRecords.UNITS[term],
                evidence_class=EngineDefaults.EVIDENCE_CLASS,
                author=EngineDefaults.AUTHOR,
            )
        return ParameterProvenance(
            parameter=parameter,
            value=value,
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            detail=replaced,
            unit=LoanTermRecords.UNITS[term],
            source_text=LoanTermRecords.CONFIGURED_SOURCE_TEXT,
        )

    @staticmethod
    def record(
        plan: FinancingPlan,
        decisions: List[SubsidyDecision],
        ledger: ProvenanceLedger,
        catalog: Optional[SubsidyCatalog],
        eligibility_provenance_ids_by_scheme: Optional[Mapping[str, Tuple[int, ...]]] = None,
    ) -> RecordedLoanPlan:
        """Resolve the plan against its soft-loan award (:func:`resolve_loan_plan`) and record each of its five terms.

        A term the award states is recorded as its scheme's benefit value, every other term as the plan's
        (:meth:`plan_record`). Recording interns, so a second call for the same plan and decisions, as the staged splice
        makes for a stage's loan, returns the same ids.

        Args:
            plan: The perspective's financing plan.
            decisions: The perspective's subsidy decisions in subject order.
            ledger: The evaluation's ledger.
            catalog: The catalog the decisions were made with; None when there was none, and then no award applies.
            eligibility_provenance_ids_by_scheme: Optional mapping from scheme id to provenance record ids for eligibility.

        Returns:
            The resolved plan with the id of each term's record.

        Raises:
            ValueError: If an award applies whose scheme the catalog does not hold.
        """
        award = LoanTermRecords.applying_award(plan, decisions)
        scheme = None
        if award is not None:
            scheme = catalog.scheme_by_id(award.scheme_id) if catalog is not None else None
            if scheme is None:
                raise ValueError(f"The soft-loan award of scheme {award.scheme_id!r} has no scheme in the subsidy catalog to cite.")
        provenance_ids: Dict[LoanTerm, int] = {}
        for term in LoanTerm:
            stated = LoanTermRecords.award_value(award, term) if award is not None else None
            if stated is None or scheme is None or catalog is None:
                provenance_ids[term] = ledger.record(LoanTermRecords.plan_record(plan, term))
            else:
                provenance_ids[term] = catalog.provenance_for_scheme(
                    scheme, ledger, float(stated), LoanTermRecords.SCHEME_BENEFIT_KEYS[term], LoanTermRecords.UNITS[term]
                )
        eligibility_ids = (
            (eligibility_provenance_ids_by_scheme or {}).get(award.scheme_id, ()) if award is not None else ()
        )
        return RecordedLoanPlan(
            plan=resolve_loan_plan(plan, decisions),
            provenance_ids=MappingProxyType(provenance_ids),
            eligibility_provenance_ids=eligibility_ids,
        )


def resolve_loan_plan(plan: FinancingPlan, decisions: List[SubsidyDecision]) -> FinancingPlan:
    """Apply a soft-loan scheme's LOAN_TERMS award to the financing plan.

    A soft loan (KfW-style) is a subsidy whose benefit is better terms: a lower rate, a longer term, and possibly a
    repayment grant (Tilgungszuschuss) that writes off a share of the principal. The award that applies is
    `LoanTermRecords.applying_award`'s.

    Args:
        plan: The perspective's financing plan.
        decisions: The perspective's subsidy decisions in subject order; only applied LOAN_TERMS awards are read.

    Returns:
        The plan itself when no award matches, otherwise a new plan with the award's rate, term and repayment-grant
        share. Each field the award states (is not None) overrides the plan's, so a stated 0.0 % rate is kept; an unset
        field keeps the plan's value.
    """
    award = LoanTermRecords.applying_award(plan, decisions)
    if award is None:
        return plan
    overridden = {
        field_name
        for field_name, award_val in (
            (LoanTerm.INTEREST_RATE.value, award.loan_interest_rate),
            (LoanTerm.TERM.value, award.loan_term_in_years),
            (LoanTerm.REPAYMENT_GRANT_SHARE.value, award.loan_repayment_grant_share),
        )
        if award_val is not None
    }
    stated_origins = {name: origin for name, origin in plan.stated_origins.items() if name not in overridden}
    return replace(
        plan,
        nominal_interest_rate=award.loan_interest_rate if award.loan_interest_rate is not None else plan.nominal_interest_rate,
        term_in_years=award.loan_term_in_years if award.loan_term_in_years is not None else plan.term_in_years,
        repayment_grant_share=(
            award.loan_repayment_grant_share if award.loan_repayment_grant_share is not None else plan.repayment_grant_share
        ),
        stated_origins=stated_origins,
    )


def build_financing_flows(
    loan: RecordedLoanPlan,
    year0_net: Year0NetInvestment,
    horizon: int,
) -> List[CashFlowEntry]:
    """Return the loan flows that replace a share of the year-0 outflow, each citing the records it was computed from.

    Nothing is emitted when nothing is left to finance. A slot in which upfront grants exceed the investment finances
    nothing (`financing.loan_principal_in_euro` clamps it to zero). The schedule stops at the horizon, so debt from a
    longer term is left outstanding. Financing barely changes the NPV but reshapes the nominal annual series, which
    answers "can I afford this". Every flow cites the records of the net investment and the financed share, which size
    the principal; the repayment grant also cites the grant share, and interest and principal also cite the rate, the
    term and the repayment shape.

    Args:
        loan: The plan after `LoanTermRecords.record`, with the records of its terms.
        year0_net: The year-0 investment net of upfront subsidies, with its records.
        horizon: Observation period T in years; schedule rows beyond it are dropped.

    Returns:
        A negative LOAN_DISBURSEMENT at year 0, optionally a negative SUBSIDY entry for the repayment grant, and
        cost-positive LOAN_INTEREST and LOAN_PRINCIPAL entries per year, each only when non-zero; nominal euros of their
        year, undiscounted.
    """
    if not year0_net.is_financeable:
        return []
    loan_plan = loan.plan
    entries: List[CashFlowEntry] = []
    principal_ids = ProvenanceLedger.union_of_ids([year0_net.provenance_ids, loan.ids_of((LoanTerm.FINANCED_SHARE,))])
    schedule_ids = ProvenanceLedger.union_of_ids(
        [principal_ids, loan.ids_of((LoanTerm.INTEREST_RATE, LoanTerm.TERM, LoanTerm.LOAN_TYPE)), loan.eligibility_provenance_ids]
    )
    principal = loan_principal_in_euro(year0_net.amount, loan_plan.financed_share)
    disbursement, schedule = loan_flows(loan_plan, principal)
    entries.append(
        CashFlowEntry(
            year=0,
            amount_in_euro=disbursement.as_revenue(),
            category=CostCategory.LOAN_DISBURSEMENT,
            subject=FinancingConstants.FINANCING_SUBJECT,
            provenance_ids=principal_ids,
        )
    )
    if loan_plan.repayment_grant_share > 0:
        grant = principal.scale(loan_plan.repayment_grant_share)
        entries.append(
            CashFlowEntry(
                year=0,
                amount_in_euro=grant.as_revenue(),
                category=CostCategory.SUBSIDY,
                subject=FinancingConstants.FINANCING_SUBJECT,
                subsidy_scheme_id=loan_plan.subsidized_by_scheme_id,
                provenance_ids=ProvenanceLedger.union_of_ids(
                    [principal_ids, loan.ids_of((LoanTerm.REPAYMENT_GRANT_SHARE,)), loan.eligibility_provenance_ids]
                ),
            )
        )
    for year, interest, repayment in schedule:
        if year > horizon:
            break
        if interest.maximum:
            entries.append(
                CashFlowEntry(
                    year=year,
                    amount_in_euro=interest,
                    category=CostCategory.LOAN_INTEREST,
                    subject=FinancingConstants.FINANCING_SUBJECT,
                    provenance_ids=schedule_ids,
                )
            )
        if repayment.maximum:
            entries.append(
                CashFlowEntry(
                    year=year,
                    amount_in_euro=repayment,
                    category=CostCategory.LOAN_PRINCIPAL,
                    subject=FinancingConstants.FINANCING_SUBJECT,
                    provenance_ids=schedule_ids,
                )
            )
    return entries
