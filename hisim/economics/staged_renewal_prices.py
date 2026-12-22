"""The price of renewing an old part that only the plan states a price for.

The comparison without renovation renews the parts of the house when they wear out. HiSim has no price for renewing old
windows, but a plan that replaces them states what new ones cost. Booking the comparison's renewal at zero would make the
plan look too expensive by that amount. So the old part is renewed at the plan's price.

Example: a plan replaces 20 m2 of windows in year 4 for 12,000 euro. The comparison's windows wear out in year 9, and their
renewal then costs 600 euro/m2 over the same 20 m2 too, instead of nothing.

A part takes part only if its cost facts say so (`ComponentCostFacts.renewal_priced_by_successor`). Insulation does not: a
facade without insulation has no insulation to renew when a plan adds some.
"""

from dataclasses import dataclass, replace
from typing import ClassVar, Dict, List, Mapping, Sequence, Tuple

from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ComponentCostFacts
from hisim.economics.staged import Stage


@dataclass(frozen=True)
class RenewalPrices:
    """The stages of a plan with their old parts priced, and the note of each part that got a price.

    Attributes:
        stages: The stages, in plan order.
        notes: Cost subject of an old part -> the sentence that says where its price is from.
    """

    #: The note of an old part priced this way.
    NOTE: ClassVar[str] = (
        "the house has it, and it is renewed at the end of its service life at the price the plan states for its successor "
        "'{successor}' ({price_per_unit:g} EUR/{unit}), since HiSim has no price for renewing it"
    )
    #: What the note adds when the embodied CO2 stays unknown.
    UNKNOWN_CARBON_NOTE: ClassVar[str] = "; its embodied CO2 is unknown, not zero, and left out of every total"

    stages: Tuple[Stage, ...]
    notes: Dict[str, str]

    @classmethod
    def of_plan(cls, stages: Sequence[Stage], replaces: Mapping[str, Sequence[str]]) -> "RenewalPrices":
        """Price every old part whose renewal has no price at what the first stage that replaces it pays per unit.

        Args:
            stages: The stages of the plan, the comparison first.
            replaces: Subject a measure created -> the subjects of the comparison it replaces.

        Returns:
            The stages, in which every stage that still has such a part renews it at that price, and the notes. A part
            whose successor has no stated price either, or is measured in another unit, keeps its unknown price.
        """
        successors: Dict[str, SubjectCostFacts] = {}
        for stage in stages:
            for part in stage.inputs.cost_facts:
                if part.facts.investment_cost_override_in_euro is not None and not part.facts.is_unpriced():
                    for old in replaces.get(part.subject, ()):
                        successors.setdefault(old, part)
        notes: Dict[str, str] = {}
        priced_stages: List[Stage] = []
        for stage in stages:
            parts = list(stage.inputs.cost_facts)
            for index, part in enumerate(parts):
                successor = successors.get(part.subject)
                if (
                    successor is None or not part.facts.renewal_priced_by_successor or not part.facts.is_unpriced()
                    or part.facts.size_unit is not successor.facts.size_unit
                ):
                    continue
                note = cls.note(part.facts, successor)
                notes[part.subject] = note
                parts[index] = replace(part, facts=cls.priced(part.facts, successor.facts, note))
            priced_stages.append(replace(stage, inputs=replace(stage.inputs, cost_facts=parts)))
        return cls(stages=tuple(priced_stages), notes=notes)

    @classmethod
    def note(cls, old: ComponentCostFacts, successor: SubjectCostFacts) -> str:
        """Return the sentence that says where the price of an old part is from, e.g. "... 'windows' (600 EUR/m2) ..."."""
        stated = successor.facts.investment_cost_override_in_euro
        assert stated is not None, "a successor has a stated price"
        note = cls.NOTE.format(
            successor=successor.subject, price_per_unit=stated.best_estimate / (successor.facts.size * successor.facts.count), unit=old.size_unit.value
        )
        return note if old.asset_class is successor.facts.asset_class else note + cls.UNKNOWN_CARBON_NOTE

    @staticmethod
    def priced(old: ComponentCostFacts, successor: ComponentCostFacts, note: str) -> ComponentCostFacts:
        """Return the cost facts of an old part with its successor's price per unit over the old part's own size.

        The embodied CO2 is the successor's too when both have one asset class; otherwise it stays unknown. Example: 12,000
        euro for 20 m2 of new windows price 10 m2 of old ones at 6,000 euro.

        Args:
            old: The old part, without a price.
            successor: The part that replaces it, with a stated price.
            note: Where the price is from, recorded as the source of the override.

        Returns:
            The priced facts. The origin of the price is the successor's.
        """
        stated = successor.investment_cost_override_in_euro
        assert stated is not None, "a successor has a stated price"
        units = (old.size * old.count) / (successor.size * successor.count)
        carbon_in_kg = old.embodied_co2_override_in_kg
        if old.asset_class is successor.asset_class:
            carbon_in_kg = None if successor.embodied_co2_override_in_kg is None else successor.embodied_co2_override_in_kg * units
        origins = dict(old.stated_provenance)
        origin = successor.stated_provenance.get("investment_cost_override_in_euro")
        if origin is not None:
            origins["investment_cost_override_in_euro"] = origin
        return replace(
            old, investment_cost_override_in_euro=stated.scale(units), embodied_co2_override_in_kg=carbon_in_kg,
            override_source=note, price_is_unknown=False, stated_provenance=origins,
        )
