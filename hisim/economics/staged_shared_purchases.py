"""Which subjects of a staged plan share the work of their purchase with another one, asked by the year they are bought in.

Example: cladding beside outer insulation costs only what it adds to the render and the scaffold in the insulation's price
(`ComponentCostFacts.purchase_share`). A stage's request repeats every measure of the stages before, so the cost facts of
one stage cannot tell whether two measures are one job. The plan can: cladding added five years after the insulation needs
a scaffold of its own and costs its whole price.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, AbstractSet, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.loadtypes import ComponentType

if TYPE_CHECKING:
    from hisim.economics.staged import InvestmentOverride, Stage


class SharedPurchases:
    """Sets the purchase shares of a plan by what is bought in the same year."""

    @staticmethod
    def quoted_by_stage(quotes: Sequence[InvestmentOverride], number_of_stages: int) -> Tuple[FrozenSet[str], ...]:
        """Return, for every stage, the subjects whose purchase a reader's quote prices, the further ones of its measure included."""
        return tuple(
            frozenset(subject for quote in quotes if quote.stage == index for subject in (quote.main_subject, *quote.other_subjects))
            for index in range(number_of_stages)
        )

    @staticmethod
    def by_year(
        stages: Sequence[Stage], bought_by_stage: Sequence[Iterable[str]], quoted_by_stage: Sequence[AbstractSet[str]]
    ) -> Tuple[Stage, ...]:
        """Return the plan with a subject at its share where the one it shares its work with is bought in the same year, else at its whole price.

        A subject beside one that a reader's quote prices costs its whole price too: the quote does not say whether it
        holds a finish. That holds for the whole year, and also where the quote prices only an enlargement. Two stages
        that start in one year are one job, in either order: cladding in the first and insulation in the second costs
        its share, which only the second stage's request states.

        Args:
            stages: The plan.
            bought_by_stage: Per stage, the subjects it buys, an enlargement under the name of what it enlarges.
            quoted_by_stage: Per stage, the subjects a reader's quote prices, an enlargement under the same name.

        Returns:
            The plan; a stage in which no share changes is returned as it was.
        """
        bought_in: Dict[int, Set[str]] = {}
        quoted_in: Dict[int, Set[str]] = {}
        for stage, bought, quoted in zip(stages, bought_by_stage, quoted_by_stage, strict=True):
            bought_in.setdefault(stage.from_year, set()).update(bought)
            quoted_in.setdefault(stage.from_year, set()).update(quoted)
        shares: Dict[Tuple[int, str, ComponentType], ComponentCostFacts] = {
            (stage.from_year, item.subject, item.facts.asset_class): item.facts
            for stage in stages for item in stage.inputs.cost_facts
            if item.facts.purchase_share < 1.0 and item.facts.share_is_beside_subject in bought_in[stage.from_year] - quoted_in[stage.from_year]
        }
        result: List[Stage] = []
        for stage in stages:
            cost_facts = [
                replace(item, facts=SharedPurchases._with_share_of(item.facts, shares.get((stage.from_year, item.subject, item.facts.asset_class))))
                for item in stage.inputs.cost_facts
            ]
            changed = any(new.facts is not old.facts for new, old in zip(cost_facts, stage.inputs.cost_facts, strict=True))
            result.append(replace(stage, inputs=replace(stage.inputs, cost_facts=cost_facts)) if changed else stage)
        return tuple(result)

    @staticmethod
    def _with_share_of(facts: ComponentCostFacts, other: Optional[ComponentCostFacts]) -> ComponentCostFacts:
        """Return a subject's facts with the share, its reason and its origin of the facts of one year; without such at the whole price."""
        if other is None:
            return facts if facts.purchase_share == 1.0 else replace(facts, purchase_share=1.0)
        if facts.purchase_share == other.purchase_share:
            return facts
        origins = {**facts.stated_provenance, "purchase_share": other.stated_provenance["purchase_share"]}
        return replace(facts, purchase_share=other.purchase_share, share_is_beside_subject=other.share_is_beside_subject, stated_provenance=origins)
