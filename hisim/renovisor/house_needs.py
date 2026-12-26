"""Which house an insulation measure needs, and what follows when the request says something else or nothing.

The insulation of a basement ceiling needs a basement that nobody heats, rafter insulation a roof that is not flat. A
request may state the opposite, and then it is refused. It may also state nothing: whoever insulates a basement ceiling
has a basement, so HiSim assumes one and the mapping report says so. Two measures that need different houses are refused.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from hisim.renovisor.inventory import InventoryPaths


@dataclass(frozen=True)
class HouseNeed:
    """What one measure needs the house to be.

    Attributes:
        path: Where the request states it, below ``home_inventory``.
        fitting: The values the measure fits; the first one is assumed where the request states none.
        phrase: What the measure needs, in the words of a message.
    """

    path: str
    fitting: Tuple[Any, ...]
    phrase: str

    def stated_in(self, inventory: Mapping[str, Any]) -> Any:
        """Return what the inventory states at the path, or `None` when it is absent or null."""
        value: Any = inventory
        for key in self.path.split("."):
            value = value.get(key) if isinstance(value, Mapping) else None
        return value

    @property
    def request_path(self) -> str:
        """Return the path in the request."""
        return f"{InventoryPaths.ROOT}.{self.path}"


class HouseNeeds:
    """Compares the insulation measures of a request with the house it states."""

    #: Where the request states the attic, the basement, the shape of the roof and the kind of ground floor.
    ATTIC: ClassVar[str] = "building_config.general.attic"
    BASEMENT: ClassVar[str] = "building_config.general.basement"
    ROOF_SHAPE: ClassVar[str] = "building_config.envelope_details.roof.shape"
    SUSPENDED_FLOOR: ClassVar[str] = "building_config.envelope_details.floor.suspended"

    #: What each insulation measure needs, as the contract lists it under ``already_performed_measures``. A measure without
    #: an entry fits every house.
    BY_MEASURE: ClassVar[Dict[str, HouseNeed]] = {
        "rafter_insulation": HouseNeed(ROOF_SHAPE, ("pitched",), "a roof that is not flat"),
        "rolled_out_attic_insulation": HouseNeed(ATTIC, ("unconditioned",), "an attic that is unconditioned"),
        "top_floor_ceiling_insulation": HouseNeed(ATTIC, ("unconditioned", "none"), "an attic that is not conditioned"),
        "basement_ceiling_insulation": HouseNeed(BASEMENT, ("unconditioned",), "a basement that is unconditioned"),
        "basement_internal_insulation": HouseNeed(BASEMENT, ("conditioned",), "a basement that is conditioned"),
        "basement_external_insulation": HouseNeed(BASEMENT, ("conditioned",), "a basement that is conditioned"),
        "external_foundation_insulation": HouseNeed(BASEMENT, ("none",), "no basement"),
        "suspended_ground_floor_insulation": HouseNeed(SUSPENDED_FLOOR, (True,), "a floor that is not stated as solid"),
        "solid_ground_floor_insulation": HouseNeed(SUSPENDED_FLOOR, (False,), "a floor that is not stated as suspended"),
    }

    @classmethod
    def contradiction(cls, inventory: Mapping[str, Any], measure_id: str) -> Optional[str]:
        """Return why the stated house does not fit a measure, or `None` when it fits or says nothing.

        Example: a basement stated as ``none`` beside ``basement_ceiling_insulation`` gives "basement_ceiling_insulation needs a
        basement that is unconditioned (beside home_inventory.building_config.general.basement = 'none')".

        Args:
            inventory: The home inventory of the request.
            measure_id: The catalogue's name of the measure, planned or already performed.

        Returns:
            The sentence, or `None`.
        """
        need = cls.BY_MEASURE.get(measure_id)
        stated = need.stated_in(inventory) if need is not None else None
        if need is None or stated is None or stated in need.fitting:
            return None
        return f"{measure_id} needs {need.phrase} (beside {need.request_path} = {stated!r})"

    @classmethod
    def refusals(cls, inventory: Mapping[str, Any], measures: Sequence[Mapping[str, Any]]) -> List[Tuple[str, str]]:
        """Return every planned measure that does not fit the house, as request path and reason.

        A measure is refused when the stated house contradicts it. Where the house is not stated, it is refused when another
        measure, planned or already performed, needs a different house.

        Example: ``basement_ceiling_insulation`` and ``external_foundation_insulation`` in one plan, with no word on the basement,
        are both refused, because the first needs a basement and the second a house without one.

        Args:
            inventory: The home inventory of the request.
            measures: The package's measures.

        Returns:
            The path of the measure's id and why it is refused, in the order of the package.
        """
        problems: List[Tuple[str, str]] = []
        everything = [*cls._performed(inventory), *(str(entry["id"]) for entry in measures)]
        for index, entry in enumerate(measures):
            measure_id = str(entry["id"])
            why = cls.contradiction(inventory, measure_id) or cls._needs_another_house(inventory, measure_id, everything)
            if why is not None:
                problems.append((f"{InventoryPaths.package_measure(index)}.id", why))
        return problems

    @classmethod
    def assumptions(cls, document: Mapping[str, Any]) -> List[Tuple[str, Any, str]]:
        """Return what HiSim assumes of the house because a planned measure needs it and the request does not state it.

        Example: ``basement_ceiling_insulation`` with no word on the basement gives the value ``unconditioned`` at
        ``home_inventory.building_config.general.basement``.

        Args:
            document: A whole request that :meth:`refusals` accepts.

        Returns:
            The request path, the assumed value and the sentence for the mapping report, one entry per path.
        """
        inventory, measures = document[InventoryPaths.ROOT], document[InventoryPaths.PACKAGE]["measures"]
        assumed: Dict[str, Tuple[str, Any, str]] = {}
        everything = [*cls._performed(inventory), *(str(entry["id"]) for entry in measures)]
        for measure_id in dict.fromkeys(str(entry["id"]) for entry in measures):
            need = cls.BY_MEASURE.get(measure_id)
            if need is None or need.stated_in(inventory) is not None or need.request_path in assumed:
                continue
            others: List[Set[Any]] = [set(other.fitting) for name in everything if (other := cls.BY_MEASURE.get(name)) and other.path == need.path]
            value = next(value for value in need.fitting if all(value in fitting for fitting in others))
            assumed[need.request_path] = (need.request_path, value, f"not stated; assumed because the planned measure '{measure_id}' needs {need.phrase}")
        return list(assumed.values())

    @classmethod
    def _performed(cls, inventory: Mapping[str, Any]) -> List[str]:
        """Return the insulation measures the house already has."""
        performed = inventory.get("already_performed_measures") or {}
        return [measure_id for measure_id in cls.BY_MEASURE if isinstance(performed.get(measure_id), Mapping)]

    @classmethod
    def _needs_another_house(cls, inventory: Mapping[str, Any], measure_id: str, everything: Sequence[str]) -> Optional[str]:
        """Return why a measure and another one of the request cannot be meant for one house, or `None`.

        Only where the request states nothing: a stated house is judged by :meth:`contradiction`.
        """
        need = cls.BY_MEASURE.get(measure_id)
        if need is None or need.stated_in(inventory) is not None:
            return None
        for name in everything:
            other = cls.BY_MEASURE.get(name)
            if other is not None and other.path == need.path and not set(other.fitting) & set(need.fitting):
                return f"{measure_id} needs {need.phrase}, but {name} needs {other.phrase}; {need.request_path} states neither"
        return None
