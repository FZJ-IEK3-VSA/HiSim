"""The price of renewing an old part that only the plan states a price for.

The comparison without renovation renews the parts of the house when they wear out. HiSim has no price for renewing old
windows, but a plan that replaces them states what new ones cost. Booking the comparison's renewal at zero would make the
plan look too expensive by that amount. So the old part is renewed at the plan's price.

Example: a plan replaces 20 m2 of windows in year 4 for 12,000 euro. The comparison's windows wear out in year 9, and their
renewal then costs 600 euro/m2 over the same 20 m2 too, instead of nothing. If the reader has a quote of 15,000 euro for the
new windows, the plan pays the quote, and the comparison pays 750 euro/m2 at the prices of year 4.

A part takes part only if its cost facts say so (`ComponentCostFacts.renewal_priced_by_successor`). The insulation of a
facade, a roof or a floor does not: a facade without insulation has none to renew when a plan adds some.
"""

import enum
from dataclasses import dataclass, replace
from typing import ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.economics.calculators.escalation import escalate, resolve_investment_escalation_rate
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import SubjectCostFacts
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.contracts.provenance import ParameterOrigin, StatedProvenance
from hisim.economics.staged import InvestmentOverride, Stage
from hisim.contracts.uncertainty import UncertainValue


class PriceStatement(str, enum.Enum):
    """Who states the price of a successor, in the words of the note."""

    BY_PLAN = "the plan states"
    BY_QUOTE = "the reader's quote states"


@dataclass(frozen=True)
class SuccessorPrice:
    """What the plan pays for the part that replaces an old one.

    Attributes:
        subject: The part, e.g. "windows".
        stage: The index of the stage that buys it.
        facts: Its cost facts in that stage.
        price_per_unit_in_euro: What one of its `count` units costs, at the prices of year 0.
        stated_by: Who states the price.
        origin: The origin of the price for the ledger, or None when the facts state none.
    """

    subject: str
    stage: int
    facts: ComponentCostFacts
    price_per_unit_in_euro: UncertainValue
    stated_by: PriceStatement
    origin: Optional[StatedProvenance]

    @classmethod
    def of_band(cls, part: SubjectCostFacts, stage: int) -> Optional["SuccessorPrice"]:
        """Return the price a part's own cost facts state, or None when they state none.

        The origin is the band's without its request pointer. The pointer leads into the request of the stage that buys
        the part, and the ledger would read it as one into the request of the comparison.
        """
        stated = part.facts.investment_cost_override_in_euro
        if stated is None or part.facts.is_unpriced():
            return None
        origin = part.facts.stated_provenance.get("investment_cost_override_in_euro")
        return cls(part.subject, stage, part.facts, stated, PriceStatement.BY_PLAN, None if origin is None else origin.for_another_value())

    @classmethod
    def of_quote(cls, part: SubjectCostFacts, quote: InvestmentOverride, from_year: int, escalation_rate: float) -> "SuccessorPrice":
        """Return the price a reader's quote states for a part.

        A quote is money of the year its stage starts in and covers all units, so it is brought back to the prices of year
        0 and divided by the count. Example: 15,000 euro for one set of windows in year 4 at 2 % a year are 13,857.68 euro.

        Args:
            part: The part the quote prices.
            quote: The quote.
            from_year: The year its stage starts in.
            escalation_rate: The part's yearly investment escalation rate, as a fraction.
        """
        price_in_year_zero = escalate(UncertainValue.exact(quote.amount_in_euro), escalation_rate, -from_year)
        origin = StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text=quote.cited(main=True))
        return cls(part.subject, quote.stage, part.facts, price_in_year_zero.scale(1.0 / part.facts.count), PriceStatement.BY_QUOTE, origin)


@dataclass(frozen=True)
class RenewalPrices:
    """The stages of a plan with their old parts priced, and the note of each part that got a price.

    Attributes:
        stages: The stages, in plan order.
        notes: Cost subject of an old part -> its note, which now says where its price is from.
    """

    #: What an old part priced this way is noted with.
    PRICE_NOTE: ClassVar[str] = (
        "its renewal at the end of its service life costs what {stated_by} for its successor '{successor}' in stage {stage}: "
        "{price:g} EUR/{size_unit} at the prices of year 0, since HiSim has no price for renewing it"
    )
    #: What the note adds when the embodied CO2 stays unknown.
    UNKNOWN_CARBON_NOTE: ClassVar[str] = "; its embodied CO2 is unknown, not zero, and left out of every total"
    #: What the note adds when the service life is the engine's fallback.
    FALLBACK_LIFE_NOTE: ClassVar[str] = "; its service life is the engine's fallback of {life_in_years:g} years, not a figure of the data"

    stages: Tuple[Stage, ...]
    notes: Dict[str, str]

    @classmethod
    def of_plan(  # pylint: disable=too-many-arguments  # the plan, its two maps, its quotes and what escalates them
        cls,
        stages: Sequence[Stage],
        replaces: Mapping[str, Sequence[str]],
        notes: Mapping[str, str],
        quotes: Sequence[InvestmentOverride],
        parameters: EconomicParameters,
        database: CostDatabase,
    ) -> "RenewalPrices":
        """Price every old part whose renewal has no price at what the first stage that replaces it pays per unit of size.

        Args:
            stages: The stages of the plan, the comparison first.
            replaces: Subject a measure created -> the subjects of the comparison it replaces.
            notes: Cost subject -> its note so far.
            quotes: The reader's quotes, resolved to the subjects they price.
            parameters: The assumptions of the plan, for the escalation of a quote's year to year 0.
            database: The cost database, for the same.

        Returns:
            The stages, in which every stage that still has such a part renews it at that price, and the notes. A part
            whose successor has no stated price either, or is measured in another unit, keeps its unknown price.
        """
        successors = cls.successors(stages, replaces, quotes, parameters, database)
        new_notes: Dict[str, str] = {}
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
                facts = cls.priced(part.facts, successor)
                parts[index] = replace(part, facts=facts)
                assert facts.override_source is not None, "a priced part states where its price is from"
                new_notes[part.subject] = cls.updated_note(notes.get(part.subject), part.facts.override_source, facts.override_source)
            priced_stages.append(replace(stage, inputs=replace(stage.inputs, cost_facts=parts)))
        return cls(stages=tuple(priced_stages), notes=new_notes)

    @staticmethod
    def successors(
        stages: Sequence[Stage],
        replaces: Mapping[str, Sequence[str]],
        quotes: Sequence[InvestmentOverride],
        parameters: EconomicParameters,
        database: CostDatabase,
    ) -> Dict[str, SuccessorPrice]:
        """Return, for every old part, what the plan pays for the first priced part that replaces it.

        A reader's quote for the part wins over the part's own price, as in the plan. It counts in the stage that brings
        the part into the house, since a quote for a later enlargement prices only what is added. A part bought within
        the quote for another part has no price of its own, so it prices nothing. Example: windows bought in stage 1 with
        a price of 12,000 euro and a quote of 15,000 euro cost 15,000 euro.

        Args:
            stages: The stages of the plan, the comparison first.
            replaces: Subject a measure created -> the subjects of the comparison it replaces.
            quotes: The reader's quotes, resolved to the subjects they price.
            parameters: The assumptions of the plan, for the escalation of a quote's year to year 0.
            database: The cost database, for the same.

        Returns:
            Subject of the old part -> the price; an old part that no priced part replaces is absent.
        """
        found: Dict[str, SuccessorPrice] = {}
        before: List[str] = []
        for index, stage in enumerate(stages):
            for part in stage.inputs.cost_facts:
                quote = next((quote for quote in quotes if quote.stage == index and quote.covers(part.subject) is not None), None)
                price: Optional[SuccessorPrice] = None
                if quote is None or part.subject in before:
                    price = SuccessorPrice.of_band(part, index)
                elif quote.covers(part.subject):
                    rate = resolve_investment_escalation_rate(part.facts.asset_class, parameters, database).rate
                    price = SuccessorPrice.of_quote(part, quote, stage.from_year, rate)
                if price is not None:
                    for old in replaces.get(part.subject, ()):
                        found.setdefault(old, price)
            before = [part.subject for part in stage.inputs.cost_facts]
        return found

    @staticmethod
    def updated_note(note: Optional[str], reason: Optional[str], price_note: str) -> str:
        """Return the note of a part that got a price: the old note, with the reason for the missing price replaced.

        Example: "the house has it; no row for it, so it is unpriced" with the reason "no row for it, so it is unpriced"
        becomes "the house has it; its renewal ... costs what the plan states ...".

        Args:
            note: The part's note so far, or None.
            reason: Why the part had no price, as its cost facts say (`override_source`), or None.
            price_note: Where the price is from now.

        Returns:
            The new note. An old note that does not contain the reason is kept whole, before the new sentences.
        """
        if not note:
            return price_note
        if reason and reason in note:
            return note.replace(reason, price_note)
        return f"{note}; {price_note}"

    @classmethod
    def priced(cls, old: ComponentCostFacts, successor: SuccessorPrice) -> ComponentCostFacts:
        """Return the cost facts of an old part with its successor's price per unit of size.

        The price is that of one unit, so it is scaled by the sizes alone, and the engine multiplies it by the old part's
        count. The embodied CO2 is that of all units, so it is scaled by size times count. It is the successor's only when
        both have one asset class; otherwise it stays unknown. Example: 12,000 euro for 20 m2 of new windows price 10 m2 of
        old ones at 6,000 euro.

        Args:
            old: The old part, without a price.
            successor: What the plan pays for the part that replaces it.

        Returns:
            The priced facts. `override_source` says where the price is from and what stays unknown.
        """
        new = successor.facts
        carbon_in_kg = old.embodied_co2_override_in_kg
        if old.asset_class is new.asset_class:
            carbon_in_kg = new.embodied_co2_override_in_kg
            if carbon_in_kg is not None:
                carbon_in_kg *= (old.size * old.count) / (new.size * new.count)
        note = cls.PRICE_NOTE.format(
            stated_by=successor.stated_by.value, successor=successor.subject, stage=successor.stage,
            price=successor.price_per_unit_in_euro.best_estimate / new.size, size_unit=old.size_unit.value,
        )
        if carbon_in_kg == 0.0:  # no part is free of embodied CO2: a stated zero is the placeholder of an unknown one
            note += cls.UNKNOWN_CARBON_NOTE
        if old.lifetime_is_engine_fallback:
            note += cls.FALLBACK_LIFE_NOTE.format(life_in_years=old.lifetime_override_in_years)
        origins = dict(old.stated_provenance)
        if successor.origin is not None:
            origins["investment_cost_override_in_euro"] = successor.origin
        return replace(
            old, investment_cost_override_in_euro=successor.price_per_unit_in_euro.scale(old.size / new.size),
            embodied_co2_override_in_kg=carbon_in_kg, override_source=note, price_is_unknown=False, stated_provenance=origins,
        )
