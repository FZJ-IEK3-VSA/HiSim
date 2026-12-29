"""What one stage of a staged plan pays for and at which price level, as the splice of `hisim.economics.staged` reads it.

A stage's own evaluation books every purchase in year 0 at year-0 prices. The plan books it in the year the stage starts,
so the splice asks here which share of it the stage pays, by which factor it is escalated, and which ledger record the
escalated amount rests on. Example: a heat pump bought in year 4 at an escalation rate of 3 %/a is booked at 1.03**4 times
its year-0 price and cites the record of the 3 %.
"""

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Iterable, Mapping, Set, Tuple

from hisim.economics.calculators.escalation import EscalationRecords
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.facts import SubjectCostFacts
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.staged_operational import RebasedPayment
from hisim.economics.timeline import CashFlowEntry, CostCategory


@dataclass(frozen=True)
class StageCharges:
    """What one stage pays for and at what price level, bundled for the splice's per-entry decisions.

    Attributes:
        charged: Subject -> the share of its year-0 investment-class flows the stage pays.
        carried_over: Subjects the stage inherits unchanged and does not pay for again.
        rates: Subject -> its own investment escalation rate, for subjects with an asset class.
        default_rate: The general investment escalation rate, for synthetic subjects such as the replacement reserve.
        quoted: Subjects whose year-0 purchase in this stage is a reader's quote (the measure's main and further
            subjects); booked as stated, never escalated.
        operational: `(subject, scheme id)` -> the carrier paid on, for every per-kWh (OPERATIONAL) award of the
            stage's evaluation.
        operational_rebased: `(subject, scheme id)` -> plan year -> the factor an operational payment is booked with and
            the records it cites, for years whose active stage carries the subject in pieces; absent otherwise.
        leaves_house_in: Subject -> the plan year a later stage buys it whole again or drops it, the last one with an
            operational payment; absent for a subject that stays to the horizon.
        rate_ids: Subject -> the ledger id of its rate in `rates`, which every amount escalated at it cites.
    """

    charged: Dict[str, float]
    carried_over: Set[str]
    rates: Dict[str, float]
    default_rate: float
    quoted: FrozenSet[str] = frozenset()
    operational: Mapping[Tuple[str, str], EnergyCarrier] = field(default_factory=dict)
    operational_rebased: Mapping[Tuple[str, str], Mapping[int, RebasedPayment]] = field(default_factory=dict)
    leaves_house_in: Mapping[str, int] = field(default_factory=dict)
    rate_ids: Mapping[str, int] = field(default_factory=dict)

    def share_of(self, subject: str) -> float:
        """Return how much of one subject's year-0 figure this stage pays: all of it or none."""
        if subject in self.charged:
            return self.charged[subject]
        return 0.0 if subject in self.carried_over else 1.0

    def escalation_factor(self, subject: str, from_year: int) -> float:
        """Return the price level of the stage's year relative to year 0, for one subject."""
        return (1.0 + self.rates.get(subject, self.default_rate)) ** from_year

    def escalates(self, subject: str, from_year: int) -> bool:
        """Return whether the stage's purchase of a subject is escalated: a later stage's, unless it is a reader's quote."""
        return from_year > 0 and subject not in self.quoted

    def ids_with_rate(self, entry: CashFlowEntry) -> Tuple[int, ...]:
        """Return the ids an entry cites once its amount is escalated: its own and its subject's rate."""
        rate_id = self.rate_ids.get(entry.subject)
        return entry.provenance_ids if rate_id is None else ProvenanceLedger.union_of_ids([entry.provenance_ids, (rate_id,)])

    def stage_start_factor(self, subject: str, from_year: int) -> float:
        """Return the price level one subject's year-0 flows are booked at in the stage's year.

        This is `escalation_factor`, except that a reader's quote is taken as stated (its author already priced that
        year). The quoted subject's later replacements are database prices and still escalate.
        """
        return self.escalation_factor(subject, from_year) if self.escalates(subject, from_year) else 1.0

    def booked_factor(self, entry: CashFlowEntry, from_year: int) -> float:
        """Return the factor one of the stage's year-0 entries is booked with in the stage's year.

        The share the stage pays times `stage_start_factor`, except for a subsidy: the stage's evaluation already
        valued it on the cost at that price level (`booked_price_levels`), so only the share applies.
        """
        if entry.category is CostCategory.SUBSIDY:
            return self.share_of(entry.subject)
        return self.share_of(entry.subject) * self.stage_start_factor(entry.subject, from_year)

    def booked_price_levels(self, cost_facts: Iterable[SubjectCostFacts], from_year: int) -> Dict[str, float]:
        """Return the price level the plan books each of a stage's year-0 purchases at, per subject.

        That is the subject's investment escalation from year 0 to `from_year`. The stage's evaluation values its
        subsidies on the cost at this level (`EconomicEvaluator.build_timeline`), so fixed amounts and euro caps apply to
        the cost the splice books. Only purchases the level applies to are listed: none of a stage starting in year 0,
        and no quoted one.

        Args:
            cost_facts: The stage's cost subjects.
            from_year: The stage's start year.

        Returns:
            Subject -> price level, for every escalated purchase, also at a rate of 0.
        """
        return {
            facts.subject: self.stage_start_factor(facts.subject, from_year)
            for facts in cost_facts
            if self.escalates(facts.subject, from_year)
        }

    @staticmethod
    def escalation_rates(cost_facts: Iterable[SubjectCostFacts], evaluator: EconomicEvaluator) -> Dict[str, float]:
        """Return the investment escalation rate of each of a stage's subjects.

        Booking a year-0 price in year `t` means paying year-`t` prices, so each subject is escalated at its own rate (the
        fallback chain: explicit parameter, then the country defaults file, then the general rate).

        Args:
            cost_facts: The stage's cost subjects.
            evaluator: The bound engine, which owns the fallback chain.

        Returns:
            Subject -> nominal annual rate. A subject without cost facts (the replacement reserve) is absent and is
                escalated at the general investment escalation rate by `escalation_factor`.
        """
        return {facts.subject: evaluator.investment_escalation_rate(facts.facts.asset_class) for facts in cost_facts}

    @staticmethod
    def escalation_rate_ids(cost_facts: Iterable[SubjectCostFacts], evaluator: EconomicEvaluator, ledger: ProvenanceLedger) -> Dict[str, int]:
        """Return the ledger id of each rate `escalation_rates` returns.

        The stage's own evaluation has recorded every one of them, so the ledger does not grow.

        Args:
            cost_facts: The stage's cost subjects.
            evaluator: The bound engine, for its parameters and database.
            ledger: The plan's ledger.

        Returns:
            Subject -> the id of its investment escalation rate's record.
        """
        rates = EscalationRecords(ledger, evaluator.parameters, evaluator.database)
        return {facts.subject: rates.investment(facts.facts.asset_class).provenance_id for facts in cost_facts}
