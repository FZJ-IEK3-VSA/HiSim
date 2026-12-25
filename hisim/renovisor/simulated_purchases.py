"""The mark on every measure the simulation installs, which decides where the measure's price is read.

A measure's occurrence whose purchase is a component of the simulated house is marked with that component, and is priced from the
component's own cost facts. Only an occurrence without a mark is priced from the request (:mod:`hisim.renovisor.economics_only_costs`).
So the unit that is paid for cannot differ from the unit that is simulated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar, Collection, Dict, FrozenSet, Iterable, List, Mapping, Optional, Set

from hisim.economics.facts import ComponentCostFacts
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.economics_assets import DeviceAssets, TwinEquipment
from hisim.renovisor.pv_array_costs import SolarArrayCosts
from hisim.renovisor.roles import SystemNames
from hisim.renovisor.whitelist import TranslatorError


class PurchasePlace(str, Enum):
    """Where the purchase of a measure is priced. The value is how an error message calls it."""

    COMPONENT = "a component of the simulated house"
    REQUEST = "the request"
    ENVELOPE = "an element of the envelope"
    NOTHING_BOUGHT = "nothing bought"


@dataclass(frozen=True)
class PurchasePlaces:
    """Where the purchase of each measure of one package is priced, noted while the economic context is built.

    Args:
        by_measure: Measure -> its places, extended by :meth:`add`.
    """

    #: What the translation refuses with when a measure it acts on has no subject.
    MISSING_MESSAGE: ClassVar[str] = (
        "the package acts on {measures}, but no cost subject stands for {them}: economics_result.json "
        "would have no by_subject row for {them}, so the plan's cost would silently leave {them} out. "
        "A measure that buys nothing must be declared in MeasureSubjects.COSTLESS (hisim/renovisor/economics.py) with the "
        "note its row carries, any other one needs a cost subject, such as a row of EconomicsOnlyCosts.COSTS"
    )
    #: What it refuses with when a measure is priced at more than one place.
    TWO_PLACES_MESSAGE: ClassVar[str] = (
        "the purchase of the measure '{measure}' is priced as {places}: it would be paid for twice. A measure whose component is in "
        "the simulated house is priced as that component (SimulatedPurchases), and only one without a component from the request"
    )

    by_measure: Dict[str, Set[PurchasePlace]] = field(default_factory=dict)

    def add(self, measure_id: str, place: PurchasePlace) -> None:
        """Note where a measure is priced; several subjects of one measure may be priced at the same place."""
        self.by_measure.setdefault(measure_id, set()).add(place)

    def assert_every_measure_is_priced_once(self, measure_ids: Collection[str], subjects: Mapping[str, Optional[str]]) -> None:
        """Refuse a translation in which a measure it acts on stands for no cost subject, or is priced at two places.

        Example: an air conditioner that is a component of the simulated house and has a price read from the request as well
        would be paid for twice. The translator asks once the context is built, with every twin in hand; a unit test that
        builds the context without the twins is not asked.

        Args:
            measure_ids: The measures the translation acts on.
            subjects: Cost subject -> the measure that created it, or None.

        Raises:
            TranslatorError: Naming the first measure with two places, or every one without a subject or a place.
        """
        for measure_id in measure_ids:
            places = sorted(place.value for place in self.by_measure.get(measure_id, ()))
            if len(places) > 1:
                raise TranslatorError(self.TWO_PLACES_MESSAGE.format(measure=measure_id, places=" and as ".join(places)))
        missing = [measure_id for measure_id in measure_ids if measure_id not in subjects.values() or not self.by_measure.get(measure_id)]
        if missing:
            raise TranslatorError(self.MISSING_MESSAGE.format(measures=", ".join(missing), them="it" if len(missing) == 1 else "them"))


@dataclass(frozen=True)
class SimulatedPurchases:
    """The marks of one house: the component that stands for the purchase of each measure, and what it is bought as.

    A mark means "this component is what is bought", not "this measure changes the simulation". Example: a split unit is
    marked with the component ``cooling-SimpleAirConditioner``. An evaporative cooler has no component, and the insulation of
    the hot-water tank only changes a loss of the tank, so neither is marked.

    Args:
        measure_of_component: Component name -> the measure it is the purchase of. A measure may have several components, e.g.
            the generator and the buffer of ``heating_system``.
        measure_of_part: Name of a component that comes with another purchase and costs nothing of its own -> the measure of that
            purchase. Such a component is no mark. Example: the energy manager of a battery belongs to ``battery_system``, and
            that of a heating control to ``temperature_control_system``, whose price is read from the request.
        facts_by_component: The cost facts of the marked components, as far as the house is realized as components.
    """

    #: The measure whose purchase is the heat generator.
    GENERATOR_MEASURE: ClassVar[str] = "heating_system"

    measure_of_component: Mapping[str, str] = field(default_factory=dict)
    measure_of_part: Mapping[str, str] = field(default_factory=dict)
    facts_by_component: Mapping[str, ComponentCostFacts] = field(default_factory=dict)

    @classmethod
    def of_house(
        cls,
        measure_ids: Collection[str],
        twin: Any,
        names: SystemNames,
        generator: Optional[str],
        arrays: Iterable[str],
        house: Mapping[str, Any],
        controls: Optional[Mapping[str, Any]],
    ) -> "SimulatedPurchases":
        """Return the marks of the occurrences that act on one house: a package's, or those the building has already.

        Args:
            measure_ids: The measures of the occurrences.
            twin: The house as the components that are simulated (`RealizedTwin`), or None in a test that builds none. Such a
                house has only the devices whose component the request names.
            names: The names of the house's components.
            generator: The name of the heat generator, or None when it is not known, as in the house before a package.
            arrays: The names of the solar arrays the package's photovoltaic measure stands for; empty for the building's own.
            house: The house model.
            controls: The options of the house's ``temperature_control_system``, or None without one.
        """
        marks: Dict[str, str] = {device.component: device.measure_id for device in DeviceAssets.ALL}
        marks.update({array: SolarArrayCosts.MEASURE_ID for array in arrays})
        if generator:
            marks[generator] = cls.GENERATOR_MEASURE
        parts: Dict[str, str] = {}
        if twin is not None:
            for equipment in TwinEquipment.ALL:
                owner = TwinEquipment.owner_of(equipment, house, controls)
                installed = twin.cost_facts(equipment.component_class)
                if installed is not None and owner is not None:
                    parts[installed[0]] = owner.measure_id
                elif installed is not None and equipment.measure_id is not None:
                    marks[installed[0]] = equipment.measure_id
            if twin.facts_of_component(names.cooling) is not None:
                marks[names.cooling] = CoolingUnit.MEASURE
        marks = {component: measure_id for component, measure_id in marks.items() if measure_id in measure_ids}
        facts = {component: twin.facts_of_component(component) for component in marks} if twin is not None else {}
        parts = {component: measure_id for component, measure_id in parts.items() if measure_id in measure_ids}
        return cls(marks, parts, {component: found for component, found in facts.items() if found is not None})

    def measures(self) -> FrozenSet[str]:
        """Return the marked measures, which are not priced from the request."""
        return frozenset(self.measure_of_component.values())

    def facts_of(self, measure_id: str) -> Optional[ComponentCostFacts]:
        """Return the cost facts of the first component a measure is marked with, or None when it has no mark."""
        found: List[ComponentCostFacts] = [
            facts for component, facts in self.facts_by_component.items() if self.measure_of_component[component] == measure_id
        ]
        return found[0] if found else None
