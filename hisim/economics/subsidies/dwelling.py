"""Which purchase of a dwelling gets a grant the dwelling is paid only once.

`solver.solve_cumulation` picks the best schemes for one measure. A plan may hold several measures that qualify for the
same once-per-dwelling grant (`SubsidyScheme.once_per_dwelling`), such as outer wall insulation and dry lining under the
Dutch facade grant. `solve_dwelling_cumulation` shares such grants out over all measures of one evaluation, and
`EarlierGrants` carries what one stage of a plan received into the next.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, ClassVar, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

from hisim.economics.subsidies.assessment import MeasureForSubsidy, SubsidyContext, SubsidyDecision
from hisim.economics.subsidies.catalog import SubsidyCatalog
from hisim.economics.subsidies.solver import StagePurchases, solve_cumulation


class GrantReasons:
    """Why a measure does not get a once-per-dwelling grant it may be eligible for, as the reports print it."""

    @staticmethod
    def awarded_to(holder: str) -> str:
        """Another purchase gets the grant."""
        return f"already awarded once per dwelling to {holder}"

    @staticmethod
    def open_for(holder: str) -> str:
        """Nobody gets the grant yet, but another purchase may, once its open questions are answered."""
        return f"paid once per dwelling and still open for {holder}"


@dataclass(frozen=True)
class EarlierGrants:
    """The grants earlier stages of a plan received or left open.

    A stage is paid when it is carried out, so the first stage that gets a grant keeps it, also when a purchase of a later
    stage would get more. Example: after a stage that insulated the roof with the Dutch grant, `received` is
    ``{"NL_ISDE_ROOF_2027": "roof (stage 1)"}``.

    Attributes:
        received: Id of each awarded scheme -> the purchase that got it, with its stage.
        left_open: Id of each scheme nobody got and an unanswered question left open -> the purchase it is open for.
    """

    received: Mapping[str, str] = field(default_factory=dict)
    left_open: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def of_stages(cls, decisions_by_stage: Iterable[Sequence[SubsidyDecision]]) -> "EarlierGrants":
        """Return what the given stages, the first ones of a plan, received or left open; the first stage that names a grant holds it."""
        received: Dict[str, str] = {}
        left_open: Dict[str, str] = {}
        for stage_index, decisions in enumerate(decisions_by_stage):
            for decision in decisions:
                holder = cls._holder(decision, stage_index)
                for award in decision.applied:
                    received.setdefault(award.scheme_id, holder)
                for row in decision.undetermined:
                    left_open.setdefault(row["scheme_id"], holder)
        return cls(received, left_open)

    @classmethod
    def withdraw_open(cls, catalog: Optional[SubsidyCatalog], decisions_by_stage: Iterable[Sequence[SubsidyDecision]]) -> None:
        """Reject what a stage left open and a later stage received, so that no report promises the grant twice.

        Example: the first stage cannot say whether its floor insulation gets the grant, and the second stage gets it for
        another floor. The first stage's decision then names the second as the holder and promises nothing more for it.

        Args:
            catalog: The country catalog; without one there are no decisions.
            decisions_by_stage: The decisions of every stage of the plan, in order; changed in place.
        """
        if catalog is None:
            return
        reasons: Dict[str, str] = {}
        for stage_index, decisions in reversed(list(enumerate(decisions_by_stage))):
            for decision in decisions:
                cls._reject_open(decision, reasons)
            for decision in decisions:
                for award in decision.applied:
                    holder = cls._holder(decision, stage_index)
                    reasons.update(dict.fromkeys(catalog.once_per_dwelling_variants(award.scheme_id), GrantReasons.awarded_to(holder)))

    @staticmethod
    def _holder(decision: SubsidyDecision, stage_index: int) -> str:
        """Return how a report names a purchase of another stage."""
        return f"{decision.measure_subject} (stage {stage_index})"

    @staticmethod
    def _reject_open(decision: SubsidyDecision, reasons: Mapping[str, str]) -> None:
        """Move the open schemes that have a reason to the rejected ones and lower the bound to what is still open."""
        taken = [row for row in decision.undetermined if row["scheme_id"] in reasons]
        if not taken:
            return
        decision.undetermined = [row for row in decision.undetermined if row["scheme_id"] not in reasons]
        decision.rejected.extend(
            {"scheme_id": row["scheme_id"], "display_name": row["display_name"], "reason": reasons[row["scheme_id"]]} for row in taken
        )
        # What is still open can add no more than each scheme pays alone; a scheme without an amount leaves the old bound.
        maxima = [decision.maximum_by_scheme[row["scheme_id"]].amount_in_euro for row in decision.undetermined]
        amounts = [maximum.best_estimate for maximum in maxima if maximum is not None]
        if len(amounts) == len(maxima):
            decision.undetermined_upper_bound_in_euro = min(decision.undetermined_upper_bound_in_euro, sum(amounts))


class _OncePerDwellingChoice:
    """Finds which measure gets each once-per-dwelling grant so that the dwelling as a whole gets the most.

    Every measure is solved alone first. While two measures use the same grant, both possibilities are tried: the first
    measure keeps it and the others do without, or it does without. Of all endings without such a clash the one with the
    highest discounted support is taken. No measure is refused a grant for the sake of one that ends up not using it.
    """

    #: Two totals closer than this, in euro, count as equal; the measure with the most support then keeps the grant.
    TOLERANCE_IN_EURO: ClassVar[float] = 1e-9

    def __init__(self, catalog: SubsidyCatalog, solve: Callable[[int, Mapping[str, str]], SubsidyDecision], count: int, refused: Mapping[str, str]) -> None:
        """Hold the catalog, the solver of one measure by its index and the schemes no measure gets any more."""
        self._catalog = catalog
        self._solve = solve
        self._refused = refused
        self._variants: Dict[str, FrozenSet[str]] = {}
        self._solved: Dict[Tuple[int, FrozenSet[str]], SubsidyDecision] = {}
        self.alone = [self._decision(index, frozenset()) for index in range(count)]
        #: By measure, the schemes it is eligible for or may be. Holding back any other scheme changes nothing for it.
        self.candidates = [
            frozenset(decision.maximum_by_scheme) - {row["scheme_id"] for row in decision.rejected} for decision in self.alone
        ]

    def variants(self, scheme_id: str) -> FrozenSet[str]:
        """Return the catalog's `once_per_dwelling_variants`, looked up once."""
        if scheme_id not in self._variants:
            self._variants[scheme_id] = self._catalog.once_per_dwelling_variants(scheme_id)
        return self._variants[scheme_id]

    def best(self) -> List[SubsidyDecision]:
        """Return one decision per measure, no two of which use the same once-per-dwelling grant."""
        found = self._best(tuple(frozenset() for _ in self.alone), float("-inf"))
        assert found is not None
        return found[1]

    def _decision(self, index: int, held_back: FrozenSet[str]) -> SubsidyDecision:
        """Return the decision of one measure without the schemes held back, solved once for each set."""
        key = (index, held_back)
        if key not in self._solved:
            self._solved[key] = self._solve(index, {**dict.fromkeys(held_back, ""), **self._refused})
        return self._solved[key]

    def _best(self, held_back: Tuple[FrozenSet[str], ...], more_than_in_euro: float) -> Optional[Tuple[float, List[SubsidyDecision]]]:
        """Return the best total and its decisions, or None when no ending pays more than `more_than_in_euro`."""
        decisions = [self._decision(index, held) for index, held in enumerate(held_back)]
        # Holding back more never pays more, so this total bounds every ending from here.
        total = sum(decision.discounted_support_in_euro for decision in decisions)
        if total <= more_than_in_euro + self.TOLERANCE_IN_EURO:
            return None
        clash = self._first_clash(decisions)
        if clash is None:
            return total, decisions
        keeper, scheme_id = clash
        others_without = tuple(
            held if index == keeper else held | (self.variants(scheme_id) & self.candidates[index]) for index, held in enumerate(held_back)
        )
        keeper_without = tuple(held | {scheme_id} if index == keeper else held for index, held in enumerate(held_back))
        kept = self._best(others_without, more_than_in_euro)
        return self._best(keeper_without, kept[0] if kept else more_than_in_euro) or kept

    def _first_clash(self, decisions: Sequence[SubsidyDecision]) -> Optional[Tuple[int, str]]:
        """Return the best supported measure that uses a grant another one uses too, and the grant; None without a clash."""
        for index in sorted(range(len(decisions)), key=lambda item: -decisions[item].discounted_support_in_euro):
            used_by_others = {award.scheme_id for other, decision in enumerate(decisions) if other != index for award in decision.applied}
            for award in decisions[index].applied:
                if self.variants(award.scheme_id) & used_by_others:
                    return index, award.scheme_id
        return None


def solve_dwelling_cumulation(
    catalog: SubsidyCatalog,
    measures: Sequence[MeasureForSubsidy],
    context: SubsidyContext,
    year: int,
    discount: Callable[[int], float],
    admits: Optional[Callable[[str], bool]] = None,
    financed_share: float = 1.0,
    stage_purchases: Optional[StagePurchases] = None,
    earlier_grants: EarlierGrants = EarlierGrants(),
) -> List[SubsidyDecision]:
    """Pick the schemes of every measure of one evaluation, giving each once-per-dwelling grant to one measure at most.

    The choice is the one with the highest discounted support of all measures together. When several pay the same, the
    measure with the most support of its own keeps the grant, and then the first in order. A measure that does not get a
    grant lists it as rejected and names the purchase that does. A grant nobody gets but several measures leave open stays
    open for the one it could bring the most. Measures that share no such grant are decided as `solve_cumulation` decides them alone.

    Args:
        catalog: The country catalog.
        measures: Every measure bought in this evaluation.
        context: The applicant, building and package answers.
        year: The year scheme validity is tested against.
        discount: Year to discount factor, for comparing payout timings.
        admits: The perspective's subsidy-mode filter on scheme ids; ``None`` admits everything.
        financed_share: Share of the year-0 net investment the perspective's loan finances, in [0, 1].
        stage_purchases: What the stage buys, for a scheme shared by all of it; None values each measure alone.
        earlier_grants: What earlier stages of the plan received or left open.

    Returns:
        One :class:`SubsidyDecision` per measure, in the order of `measures`.

    Raises:
        SubsidyDataError: If `earlier_grants` names a scheme the catalog does not have.
    """

    def solve(index: int, held_back: Mapping[str, str]) -> SubsidyDecision:
        """Solve one measure without the schemes held back."""
        return solve_cumulation(
            catalog, measures[index], context, year, discount, admits=admits, financed_share=financed_share, stage_purchases=stage_purchases,
            held_back=held_back,
        )

    refused: Dict[str, str] = {}
    for received, holder in earlier_grants.received.items():
        for scheme_id in catalog.not_paid_after(received):
            refused.setdefault(scheme_id, GrantReasons.awarded_to(holder))
    choice = _OncePerDwellingChoice(catalog, solve, len(measures), refused)
    decisions = choice.best()

    # The awards are settled. Solve a measure once more with the reasons to print, where it does not get what it could.
    still_open = {
        scheme_id: GrantReasons.open_for(holder)
        for left_open, holder in earlier_grants.left_open.items()
        for scheme_id in catalog.once_per_dwelling_variants(left_open)
    }
    for index in sorted(range(len(measures)), key=lambda item: -decisions[item].undetermined_upper_bound_in_euro):
        reasons = {row["scheme_id"]: still_open[row["scheme_id"]] for row in choice.alone[index].undetermined if row["scheme_id"] in still_open}
        for other, decision in enumerate(decisions):
            if other != index:
                for award in decision.applied:
                    reasons.update(dict.fromkeys(choice.variants(award.scheme_id) & choice.candidates[index], GrantReasons.awarded_to(measures[other].subject)))
        decisions[index] = solve(index, {**reasons, **refused}) if reasons else choice.alone[index]
        for row in decisions[index].undetermined:
            for scheme_id in choice.variants(row["scheme_id"]):
                still_open.setdefault(scheme_id, GrantReasons.open_for(measures[index].subject))
    return decisions
