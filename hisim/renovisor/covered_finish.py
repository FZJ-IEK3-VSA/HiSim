"""What a new facade finish or roof covering costs beside insulation whose price already holds one.

HiSim prices the insulation of an outer wall as the whole job, with new render and the scaffold, and insulation above
the rafters with the old tiles laid again. A package that also names a new finish would pay for the render or the
laying twice. So the finish costs only what it adds:

* facade: the finish's price less that of render, e.g. cladding of 150 EUR/m2 over 110 for render adds 40, new render
  adds nothing;
* roof: what new tiles cost over the old ones laid again (the cost classes ROOF_INSULATION_OVER_JOISTS less
  WARM_ROOF_INSULATION, the same insulation with either), plus the covering's price less that of concrete tiles.

A finish cheaper than the one in the insulation price adds nothing; it takes nothing back. The prices compared are
HiSim's own. A price the request states for the finish is paid at the share they give, e.g. 32 of 120 EUR/m2 for cladding.

The insulation's own price comes from the envelope cost overlay, whose roof prices hold the old tiles laid again. The cost
class it is booked under, ROOF_INSULATION_OVER_JOISTS, gives it the service life and the maintenance, not the price.

The yearly upkeep of the element is the finish's too, a new one's or that of the one the house keeps: the insulation above
the rafters books slipped tiles, lead and gutters only where no covering does (`CoveredFinish.without_upkeep_of_the_finish`).

Only the first purchase is cheaper (`ComponentCostFacts.purchase_share`): the finish is renewed at its whole price, and
its embodied CO2 is its whole own, since the insulation's is that of its material alone (`layers.LayerCarbon`), with no
render or tile in it; only for the few materials without a footprint the insulation keeps the figure of its cost class,
which may hold a render too. A plan that adds the finish in another year than the insulation pays the whole price, since the
scaffold has to be put up again; the staged evaluator sees to that, as one request does not state the years.

The finish keeps its whole price beside insulation without a price, which pays for no render, beside a price the
request states, which does not say whether a finish is in it, and where HiSim has no price of its own for the finish.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.catalog_entries import DeviceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.facts import SubjectCostFacts
from hisim.loadtypes import ComponentType
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.cost_origins import RequestCostOrigins
from hisim.renovisor.economics_only_costs import CostPart


@dataclass(frozen=True)
class IncludedFinish:
    """The finish an insulation measure's price holds.

    Attributes:
        insulation_measure_id: The insulation measure of the same element, which is also its cost subject.
        standard: The cost class of the finish the insulation price holds, or of the new one it is compared with.
        same_job_with_new_finish: The class of the insulation with a new finish of the standard kind; None where the
            insulation price itself holds a new one.
        same_job_with_old_finish: The class of the same insulation with the old finish put back; None as above.
        what: The finish in words, for the note.
    """

    insulation_measure_id: str
    standard: ComponentType
    same_job_with_new_finish: Optional[ComponentType]
    same_job_with_old_finish: Optional[ComponentType]
    what: str


class CoveredFinish:
    """The share of its price a finish costs beside the insulation of its element."""

    #: Finish measure, which is also its cost subject -> the finish its element's insulation price holds.
    INCLUDED: ClassVar[Mapping[str, IncludedFinish]] = {
        "facade_surface": IncludedFinish("external_insulation", ComponentType.FACADE_RENDER, None, None, "new render and the scaffold"),
        "roof_covering": IncludedFinish(
            "warm_roof_insulation", ComponentType.ROOF_COVERING_CONCRETE_TILES, ComponentType.ROOF_INSULATION_OVER_JOISTS,
            ComponentType.WARM_ROOF_INSULATION, "taking off the old tiles and laying them again",
        ),
    }

    #: The note of a finish that costs only what it adds.
    SHARE_NOTE: ClassVar[str] = (
        "if done in the same year as {insulation}, whose price holds {what}, this finish costs only what it adds: {extra:g} instead of "
        "{whole:g} EUR/m2; done in another year, beside a quote for {insulation}, and at every renewal, it costs its whole price"
    )
    #: The note beside a request's own insulation price.
    REQUEST_PRICE_NOTE: ClassVar[str] = (
        "the request's price for {insulation} does not say whether it holds a finish, so this one keeps its whole price; if it does, "
        "part of the work is paid twice"
    )
    #: The note beside insulation nobody has a price for.
    UNPRICED_INSULATION_NOTE: ClassVar[str] = "{insulation} has no price, so nothing else pays for {what} and this finish keeps its whole price"
    #: The note of insulation whose upkeep the finish on it books. A plan may lay a new finish years after the insulation.
    UPKEEP_NOTE: ClassVar[str] = "no yearly upkeep of its own as long as that of the finish on it, {finish}, is booked"
    #: The note of a finish of a kind the cost database has no price for.
    NO_COMPARISON_NOTE: ClassVar[str] = (
        "the price of {insulation} holds {what}, but HiSim has no price of its own for this finish to compare it with, so it keeps its "
        "whole price and part of the work is paid twice"
    )

    @classmethod
    def share_of(
        cls,
        measure_id: str,
        asset_class: ComponentType,
        country: str,
        database: CostDatabase,
        year: Optional[int] = None,
    ) -> float:
        """Return what a finish adds to the insulation of its element, as a share of the finish's whole price.

        It is a share and no difference in euro, so that a price the request states for the finish keeps its level and
        the band stays ordered. Example: cladding of 150 EUR/m2 that adds 40 over render has the share 0.27.

        Args:
            measure_id: The finish measure, a key of `INCLUDED`.
            asset_class: The cost class of the finish that is bought.
            country: The country code.
            database: The cost database.
            year: Optional pre-resolved price basis year; derived for *country* and *database* when omitted.

        Returns:
            The share, 0 when the finish is no dearer than the one in the insulation's price.

        Raises:
            CostDataError: If the country has no row for one of the classes compared.
        """
        included = cls.INCLUDED[measure_id]
        basis_year = UnknownAge.price_basis_year(country, database) if year is None else year
        bought, standard = (cls._price(database.get_device_entry(item, basis_year, country)) for item in (asset_class, included.standard))
        extra = bought - standard
        if included.same_job_with_new_finish is not None and included.same_job_with_old_finish is not None:
            extra += cls._price(database.get_device_entry(included.same_job_with_new_finish, basis_year, country))
            extra -= cls._price(database.get_device_entry(included.same_job_with_old_finish, basis_year, country))
        return max(0.0, extra) / bought

    @classmethod
    def done_together(
        cls, insulation: Sequence[SubjectCostFacts], finishes: Sequence[SubjectCostFacts], country: str, database: CostDatabase, notes: Dict[str, str]
    ) -> Tuple[List[SubjectCostFacts], List[SubjectCostFacts]]:
        """Return a package's insulation and its finishes, both without what the other one pays for already.

        The finish pays the yearly upkeep (:meth:`without_upkeep_of_the_finish`), the insulation the work they share
        (:meth:`beside_insulation`).

        Args:
            insulation: The subjects of the envelope measures, priced.
            finishes: The subjects of the measures priced without a simulated effect.
            country: The country code.
            database: The cost database.
            notes: Subject -> its note; both methods add their sentences.

        Returns:
            The subjects of *insulation* and those of *finishes*, each in their order.
        """
        layers = cls.without_upkeep_of_the_finish(insulation, finishes, country, database, notes)
        return layers, cls.beside_insulation(finishes, layers, country, database, notes)

    @classmethod
    def beside_insulation(
        cls, finishes: Sequence[SubjectCostFacts], insulation: Sequence[SubjectCostFacts], country: str, database: CostDatabase, notes: Dict[str, str]
    ) -> List[SubjectCostFacts]:
        """Return the package's cost subjects with every finish at its share where HiSim prices the insulation of its element.

        A coating or a paint is no finish of its own and keeps its price.

        Args:
            finishes: The subjects of the measures priced without a simulated effect; others than a finish pass through.
            insulation: The subjects of the envelope measures, priced.
            country: The country code.
            database: The cost database.
            notes: Subject -> its note; the finish's gets a sentence on what it costs and why.

        Returns:
            The subjects of *finishes*, in their order.
        """
        layers = {item.subject: item.facts for item in insulation}
        year = UnknownAge.price_basis_year(country, database)
        result: List[SubjectCostFacts] = []
        for item in finishes:
            included = cls.INCLUDED.get(item.subject)
            layer = None if included is None else layers.get(included.insulation_measure_id)
            if included is None or layer is None or item.facts.is_unpriced():
                result.append(item)
                continue
            facts, note = cls._priced(item, included, layer, country, database, year)
            result.append(SubjectCostFacts(subject=item.subject, facts=facts))
            notes[item.subject] = "; ".join(text for text in (notes.get(item.subject), note) if text)
        return result

    @classmethod
    def without_upkeep_of_the_finish(
        cls, insulation: Sequence[SubjectCostFacts], finishes: Sequence[SubjectCostFacts], country: str, database: CostDatabase, notes: Dict[str, str]
    ) -> List[SubjectCostFacts]:
        """Return the insulation subjects without yearly upkeep where the finish on them, new or kept, books its own.

        Example: insulation above the rafters of 93 m2 in the Netherlands books 91 EUR a year for tiles, lead and gutters,
        and a new covering 47 EUR for the same work; with both, the 47 remain. The covering a house keeps is booked as well,
        whether its roof is insulated or not, so there the insulation adds nothing either. Every renewal is booked as before.

        Args:
            insulation: The subjects of the envelope measures; those without a finish on them pass through.
            finishes: The subjects of the measures priced without a simulated effect, and the parts the house keeps.
            country: The country code.
            database: The cost database, whose row of the finish holds the upkeep that remains.
            notes: Subject -> its note; the insulation's gets a sentence on the upkeep left out.

        Returns:
            The subjects of *insulation*, in their order.
        """
        with_upkeep = {item.subject for item in finishes if not item.facts.is_unpriced() and database.has_device_entry(item.facts.asset_class, country)}
        finish_on = {
            included.insulation_measure_id: subject
            for finish, included in cls.INCLUDED.items() for subject in (finish, f"{CostPart.EXISTING_PREFIX}{finish}") if subject in with_upkeep
        }
        year = UnknownAge.price_basis_year(country, database)
        result: List[SubjectCostFacts] = []
        for item in insulation:
            finish = finish_on.get(item.subject)
            if (
                finish is None or item.facts.is_unpriced()
                or database.get_device_entry(item.facts.asset_class, year, country).maintenance_rate_per_year.maximum == 0.0
            ):
                result.append(item)
                continue
            note = cls.UPKEEP_NOTE.format(finish=finish)
            origins = {**item.facts.stated_provenance, "maintenance_rate_override": RequestCostOrigins.translator_computation(note)}
            result.append(replace(item, facts=replace(item.facts, maintenance_rate_override=UncertainValue.exact(0.0), stated_provenance=origins)))
            notes[item.subject] = "; ".join(text for text in (notes.get(item.subject), note) if text)
        return result

    @classmethod
    def _priced(
        cls,
        item: SubjectCostFacts,
        included: IncludedFinish,
        layer: ComponentCostFacts,
        country: str,
        database: CostDatabase,
        year: int,
    ) -> Tuple[ComponentCostFacts, str]:
        """Return one finish's facts beside its element's insulation *layer*, and the sentence on its price."""
        names = {"insulation": included.insulation_measure_id, "what": included.what}
        if layer.is_unpriced():
            return item.facts, cls.UNPRICED_INSULATION_NOTE.format(**names)
        if layer.stated_provenance["investment_cost_override_in_euro"].origin is ParameterOrigin.REQUEST:
            return item.facts, cls.REQUEST_PRICE_NOTE.format(**names)
        if not database.has_device_entry(item.facts.asset_class, country):
            return item.facts, cls.NO_COMPARISON_NOTE.format(**names)
        share = cls.share_of(item.subject, item.facts.asset_class, country, database, year=year)
        stated = item.facts.investment_cost_override_in_euro
        whole_in_euro_per_m2 = (
            cls._price(database.get_device_entry(item.facts.asset_class, year, country))
            if stated is None else stated.best_estimate / item.facts.size
        )
        note = cls.SHARE_NOTE.format(extra=round(share * whole_in_euro_per_m2, 2), whole=round(whole_in_euro_per_m2, 2), **names)
        origins = {**item.facts.stated_provenance, "purchase_share": RequestCostOrigins.translator_computation(note)}
        return replace(item.facts, purchase_share=share, share_is_beside_subject=included.insulation_measure_id, stated_provenance=origins), note

    @staticmethod
    def _price(entry: DeviceEntry) -> float:
        """Return a row's best price per square metre."""
        return entry.specific_investment.best_estimate
