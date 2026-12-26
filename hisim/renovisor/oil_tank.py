"""The oil tank a plan leaves behind: taking it away costs money, and the price of a new heating system does not hold it.

A plan that replaces an oil boiler by anything that burns no oil pays once for emptying, cleaning and removing the tank.
One that keeps burning oil, or HVO out of the same tank, keeps the tank.
"""

from __future__ import annotations

from typing import Any, ClassVar, FrozenSet, Mapping, Optional

from hisim.economics.evaluator import SubjectCostFacts
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.cost_origins import RequestCostOrigins
from hisim.renovisor.request import House, SemanticChecks
from hisim.renovisor.vocabulary import HeatGenerator


class OilTankRemoval:
    """The cost subject of the tank's removal.

    Example: an Irish house with ``condensing_oil_heating`` whose package installs a heat pump gets the subject
    ``heating_system.oil_tank_removal`` of the cost class OIL_TANK_REMOVAL, bought once in year 0; with
    ``hvo_heating`` in place of the heat pump it gets none.
    """

    #: The generators that burn out of an oil tank.
    BURN_OUT_OF_THE_TANK: ClassVar[FrozenSet[HeatGenerator]] = frozenset(
        {HeatGenerator.CONVENTIONAL_OIL_HEATING, HeatGenerator.CONDENSING_OIL_HEATING, HeatGenerator.HVO_HEATING}
    )
    #: The measure the subject belongs to, and its name.
    MEASURE_ID: ClassVar[str] = SemanticChecks.HEATING_MEASURE[0]
    SUBJECT: ClassVar[str] = f"{MEASURE_ID}.oil_tank_removal"
    #: The subject's note in the result.
    NOTE: ClassVar[str] = (
        "the house leaves oil heating, so its tank is emptied and taken away once; the price is the mean of Austrian invoices, because "
        "no price for this country has been read yet"
    )

    @classmethod
    def is_left_behind(cls, before: HeatGenerator, after: HeatGenerator) -> bool:
        """Return whether a house that burned out of an oil tank does so no more."""
        return before in cls.BURN_OUT_OF_THE_TANK and after not in cls.BURN_OUT_OF_THE_TANK

    @classmethod
    def subject(cls, before: Mapping[str, Any], after: Mapping[str, Any], result: Any) -> Optional[SubjectCostFacts]:
        """Return the removal as a cost subject of the heating measure, noted in the result, or None when the tank stays.

        Args:
            before: The house document without the package.
            after: The house document with it.
            result: The `EconomicContextResult` being assembled, for its subject map and notes.
        """
        generators = [House.from_dict(house).heating.type_of_system for house in (before, after)]
        if not cls.is_left_behind(*generators):
            return None
        result.subjects[cls.SUBJECT] = cls.MEASURE_ID
        result.subject_notes[cls.SUBJECT] = cls.NOTE
        statement = RequestCostOrigins.translator_computation("one job: the house leaves oil heating")
        return SubjectCostFacts(
            subject=cls.SUBJECT,
            facts=ComponentCostFacts(
                asset_class=ComponentType.OIL_TANK_REMOVAL, size=1.0, size_unit=Units.ANY, one_off=True, stated_provenance={"size": statement}
            ),
        )
