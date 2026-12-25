"""What the economic context says about simulated air conditioners: the one the house has and the one a plan installs."""

from __future__ import annotations

from typing import Any, ClassVar, Dict, List, Mapping, Optional

from hisim.economics.bridge import SubjectCostOverride
from hisim.economics.facts import ComponentCostFacts, ExistingAsset
from hisim.economics.provenance import StatedProvenance
from hisim.loadtypes import ComponentType
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.cost_origins import RequestCostOrigins
from hisim.renovisor.economics_only_costs import EconomicsOnlyCosts
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import Measure, Request
from hisim.renovisor.simulated_purchases import SimulatedPurchases


class AirConditionerCosts:
    """The subject, the register entry and the notes of the simulated air conditioners of one calculation.

    The class and the size of a unit are read from its component: from the house before the package for the unit the house
    has, from the house after it for a planned one. The request adds only what no component knows: the installation year, and
    where the size was stated. Example: a house with a 5 kW split unit whose plan installs a 7 kW VRF unit has a register entry
    of ``AIR_CONDITIONER_SPLIT`` with 5 kW, replaced by the subject ``air_conditioners`` of ``AIR_CONDITIONER_VRF`` with 7 kW.

    Args:
        request: The validated request.
        component: The name of the air conditioner's component.
        before: The marks of the house before the package.
        after: The marks of the package.
        planned: The planned occurrence, simulated or not; None when the package has no such measure.
    """

    MEASURE: ClassVar[str] = CoolingUnit.MEASURE
    #: The subject of a unit the house has, as :meth:`CostPart.existing_subject` names that of every other part.
    EXISTING_SUBJECT: ClassVar[str] = f"existing_{CoolingUnit.MEASURE}"
    #: Where the size of a unit with a cooling point is stated.
    STATED_CAPACITY: ClassVar[str] = "the capacity of the cooling point nearest 35 °C in kW"
    #: The note of a unit without a cooling point.
    ASSUMED_CAPACITY_NOTE: ClassVar[str] = "the request states no {option}, so the unit is of {size:g} kW, sized for the house, which is also simulated"

    def __init__(
        self, request: Request, component: str, before: SimulatedPurchases, after: SimulatedPurchases, planned: Optional[Measure],
    ) -> None:
        """Read the two units; either may be missing."""
        self._request = request
        self._component = component
        self._planned = planned
        self._old = before.facts_of(self.MEASURE)
        self._new = after.facts_of(self.MEASURE)
        stated = request.document[InventoryPaths.ROOT].get("already_performed_measures", {}).get(self.MEASURE)
        self._house: Mapping[str, Any] = stated if isinstance(stated, Mapping) else {}

    def overrides(self) -> Dict[str, SubjectCostOverride]:
        """Return the subject the component is filed under, with where its size comes from; empty without a simulated unit."""
        if self._new is not None and self._planned is not None:
            path = f"{InventoryPaths.package_measure_of(self._request.document, self.MEASURE)}.options.{CoolingUnit.COOLING_POINTS}"
            subject, origin = self.MEASURE, self._size_origin(self._planned.options, path, self._new)
        elif self._old is not None and self._planned is None:
            path = InventoryPaths.occurrence_option(self.MEASURE, CoolingUnit.COOLING_POINTS)
            subject, origin = self.EXISTING_SUBJECT, self._size_origin(self._house, path, self._old)
        else:
            return {}
        return {self._component: SubjectCostOverride(own_register_entry=True, subject=subject, size_origin=origin)}

    def record(self, only_costs: EconomicsOnlyCosts, result: Any) -> List[ExistingAsset]:
        """Enter the simulated units on *result*, and return the register entry of the one the house has, if it has one.

        An old unit that a planned evaporative cooler without a price replaces gets no entry, because nothing could be
        compared with it.

        Args:
            only_costs: The costs of the measures priced from the request, which date a part the house has.
            result: The `EconomicContextResult` being assembled. An evaporative cooler a plan installs is on it already.
        """
        if self._new is not None and self._planned is not None:
            result.subjects[self.MEASURE] = self.MEASURE
            result.replaces_subjects[self.MEASURE] = [self.EXISTING_SUBJECT] if self._house else []
            if CoolingUnit.is_sized_for_the_house(self._planned.options):
                result.subject_notes[self.MEASURE] = self._assumed_capacity(self._new)
        if self._old is None:
            return []
        house = Measure.of_occurrence(self.MEASURE, self._house, stage_zero=True)
        is_assumed = CoolingUnit.is_sized_for_the_house(house.options)
        if is_assumed:
            only_costs.assume_size(house, CoolingUnit.COOLING_POINTS, self._old.size, self._old.size_unit, "", result)
        if self._planned is None:
            result.subjects[self.EXISTING_SUBJECT] = None
            notes = [EconomicsOnlyCosts.EXISTING_PART_NOTE, *([self._assumed_capacity(self._old)] if is_assumed else [])]
            result.subject_notes[self.EXISTING_SUBJECT] = "; ".join(notes)
            return [only_costs.register_entry(house, self._old, self.EXISTING_SUBJECT, [], result)]
        result.replaces_subjects[self.MEASURE] = [self.EXISTING_SUBJECT]
        if self.MEASURE in result.unpriced_subjects:
            return []
        new_class = ComponentType.EVAPORATIVE_COOLER if self._new is None else self._new.asset_class
        return [only_costs.register_entry(house, self._old, self.MEASURE, [new_class], result)]

    @classmethod
    def _size_origin(cls, options: Mapping[str, Any], path: str, facts: ComponentCostFacts) -> StatedProvenance:
        """Return where the size of a unit comes from: its cooling point at *path*, or the translator when it states none."""
        if CoolingUnit.is_sized_for_the_house(options):
            return RequestCostOrigins.translator_computation(cls._assumed_capacity(facts))
        return RequestCostOrigins.request_field(path, cls.STATED_CAPACITY)

    @classmethod
    def _assumed_capacity(cls, facts: ComponentCostFacts) -> str:
        """Return the note of a unit that is sized for the house, with its size."""
        return cls.ASSUMED_CAPACITY_NOTE.format(option=CoolingUnit.COOLING_POINTS, size=facts.size)
