"""The rent increases of a staged plan: each stage's purchases raise the rent for good, whatever stage follows.

A German landlord may raise the rent by a share of what a modernization cost (the modernization levy, §559 and §559e BGB),
and the increase is permanent. A stage's own evaluation sees the parts of earlier stages as already installed, so its
levy counts only its own purchases. Taking the levy from the active stage would therefore end every increase as soon as
the next stage starts. Example: insulation of year 0 raises the rent by 384 euro a year and a heat pump of year 4 by 187
euro, so the tenant pays 384 euro until the heat pump arrives and 571 euro a year from then on.

`StagedLevy` collects what each stage buys, in the terms the ruleset computes the levy of one modernization from, and
asks the ruleset for all increases at once, since the statutory caps hold for them together.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import List, Optional, Sequence, Tuple

from hisim.economics.actors import AllocationContext, ModernizationLevyOutcome, ModernizationLevySubjectBasis, RentIncrease, get_ruleset
from hisim.economics.calculators.financing_application import FinancingConstants
from hisim.economics.calculators.subsidy_application import nominal_support_from_entries
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import LifecycleCostResult, ModernizationLevySummary
from hisim.economics.staged_charges import StageCharges
from hisim.economics.timeline import CashFlowEntry
from hisim.economics.uncertainty import UncertainValue


@dataclass(frozen=True)
class StagePurchases:
    """What one stage buys, as the levy reads it.

    Attributes:
        from_year: The stage's start year, in which it pays.
        result: The stage's own evaluation, which values its purchases at the price level of that year.
        charges: Which subjects the stage pays for.
        loan: The loan the plan takes out for the stage, whose repayment grant is support received.
    """

    from_year: int
    result: LifecycleCostResult
    charges: StageCharges
    loan: Sequence[CashFlowEntry]

    @property
    def first_levy_year(self) -> int:
        """Return the first year the tenant pays the increase: the stage's year, and year 1 for a stage of year 0."""
        return max(1, self.from_year)

    def allocation_context(self) -> AllocationContext:
        """Return the levy basis of the stage's own purchases.

        The basis is the one the stage's evaluation computed, restricted to the subjects the stage pays for: cost at the
        price level the plan books it at, less support received, less the avoided maintenance. The loan's repayment
        grant is taken from the loan the plan books, since the stage's own evaluation finances year-0 prices.

        Returns:
            The stage's allocation context with that basis and the records it is computed from; the records of the levy
                rule and the tenancy are still to be added (`AllocationRuleset.with_recorded_inputs`).
        """
        context = self.result.allocation_context
        assert context is not None, "a tenant's or landlord's evaluation has an allocation"
        financing = FinancingConstants.FINANCING_SUBJECT
        bought = [part for part in context.levy_subjects if part.subject != financing and self.charges.share_of(part.subject) > 0.0]
        parts = [*bought, ModernizationLevySubjectBasis(subject=financing, subsidies_received_in_euro=nominal_support_from_entries(self.loan))]
        subjects = {part.subject for part in bought}
        entries = [
            replace(entry, provenance_ids=self.charges.ids_with_rate(entry)) if self.charges.escalates(entry.subject, self.from_year) else entry
            for entry in self.result.timeline.entries
            if entry.subject in subjects
        ]
        return replace(
            context,
            modernization_cost_in_euro=UncertainValue.sum(part.modernization_cost_in_euro for part in parts),
            subsidies_received_in_euro=UncertainValue.sum(part.subsidies_received_in_euro for part in parts),
            avoided_maintenance_in_euro=UncertainValue.sum(part.avoided_maintenance_in_euro for part in parts),
            levy_subjects=parts,
            levy_provenance_ids=ModernizationLevySubjectBasis.basis_provenance_ids(
                [*entries, *self.loan], [record_id for part in bought for record_id in part.avoided_maintenance_provenance_ids]
            ),
        )


@dataclass(frozen=True)
class StagedLevy:
    """The rent increases of a plan, booked: one transfer pair per year for all increases paid in it.

    Attributes:
        entries: The tenant's payments and the landlord's receipts, in year order.
        owners: The stage each entry is attributed to: the last one that raised the rent by then.
        summary: All increases together in the last year they are highest, or None for a plan without one.
    """

    entries: Tuple[CashFlowEntry, ...] = ()
    owners: Tuple[int, ...] = ()
    summary: Optional[ModernizationLevySummary] = None

    @staticmethod
    def of_plan(
        purchases: Sequence[StagePurchases], actor_scope: ActorScope, parameters: EconomicParameters, ledger: ProvenanceLedger,
    ) -> "StagedLevy":
        """Return the rent increases the purchases of a plan's stages cause.

        Args:
            purchases: What each stage buys, in stage order.
            actor_scope: Whose costs the perspective states.
            parameters: The assumptions, for the horizon and the country whose rule applies.
            ledger: The plan's ledger, in which the values the rule reads are recorded.

        Returns:
            The entries and the summary; empty for the whole system, an owner-occupier or a country without a levy.
        """
        if actor_scope not in (ActorScope.LANDLORD, ActorScope.TENANT):
            return StagedLevy()
        horizon = parameters.observation_period_in_years
        ruleset = get_ruleset(True, parameters.country)
        modernizations: List[Tuple[int, AllocationContext]] = []
        raising: List[Tuple[int, int]] = []
        for stage, purchase in enumerate(purchases):
            if purchase.first_levy_year > horizon:
                continue
            context = purchase.allocation_context()
            modernizations.append((purchase.first_levy_year, ruleset.with_recorded_inputs(context, ledger)))
            if context.modernization_cost_in_euro.maximum > 0.0:
                raising.append((purchase.first_levy_year, stage))
        increases = ruleset.rent_increases(modernizations)
        entries = RentIncrease.entries(increases, horizon)
        return StagedLevy(
            entries=tuple(entries),
            owners=tuple(max(stage for first_year, stage in raising if first_year <= entry.year) for entry in entries),
            summary=ModernizationLevyOutcome.summary_of(RentIncrease.largest(increases, horizon)),
        )
