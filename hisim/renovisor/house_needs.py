"""Which house an insulation measure needs, and what follows when the request says something else or nothing.

The insulation of a basement ceiling needs a basement that nobody heats, rafter insulation a roof that is not flat. A
request may state the opposite, and then it is refused. It may also state nothing: whoever insulates a basement ceiling
has a basement, so HiSim assumes one and the mapping report says so. A planned measure is also refused when another one,
planned or already performed, needs a different house.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from hisim.renovisor.inventory import InventoryPaths


@dataclass(frozen=True)
class HouseNeed:
    """What one measure needs the house to be.

    Attributes:
        path: Where the request states it.
        fitting: The values the measure fits. Where the request states none, the first one that the request's other measures
            fit too is assumed.
        phrase: What the measure needs, in the words of a message.
        effect: What HiSim does with an assumed value, in the words of the mapping report.
    """

    path: str
    fitting: Tuple[Any, ...]
    phrase: str
    effect: str = "HiSim does not change the simulated building for it"


class HouseNeeds:
    """Compares the insulation measures of a request with the house it states."""

    #: Where the request states the attic, the basement and the kind of ground floor.
    ATTIC: ClassVar[str] = f"{InventoryPaths.GENERAL}.attic"
    BASEMENT: ClassVar[str] = f"{InventoryPaths.GENERAL}.basement"
    SUSPENDED_FLOOR: ClassVar[str] = f"{InventoryPaths.ENVELOPE}.floor.suspended"

    #: What each insulation measure needs, as the contract lists it under ``already_performed_measures``. A measure without
    #: an entry fits every house, except the fill of a cavity wall (:attr:`CAVITY_FILL`).
    BY_MEASURE: ClassVar[Dict[str, HouseNeed]] = {
        "rafter_insulation": HouseNeed(
            InventoryPaths.ROOF_SHAPE, ("pitched",), "a roof that is not flat", "it sets the tilt of solar panels and collectors that state none"
        ),
        "rolled_out_attic_insulation": HouseNeed(ATTIC, ("unconditioned",), "an attic that is unconditioned"),
        "top_floor_ceiling_insulation": HouseNeed(ATTIC, ("unconditioned", "none"), "an attic that is not conditioned"),
        "basement_ceiling_insulation": HouseNeed(BASEMENT, ("unconditioned",), "a basement that is unconditioned"),
        "basement_internal_insulation": HouseNeed(BASEMENT, ("conditioned",), "a basement that is conditioned"),
        "basement_external_insulation": HouseNeed(BASEMENT, ("conditioned",), "a basement that is conditioned"),
        "external_foundation_insulation": HouseNeed(BASEMENT, ("none",), "no basement"),
        "suspended_ground_floor_insulation": HouseNeed(SUSPENDED_FLOOR, (True,), "a floor that is not stated as solid"),
        "solid_ground_floor_insulation": HouseNeed(SUSPENDED_FLOOR, (False,), "a floor that is not stated as suspended"),
    }

    #: The fill of a cavity wall. Three statements about the facade decide whether it fits (:meth:`_without_a_cavity`), so it has
    #: no entry in :attr:`BY_MEASURE`.
    CAVITY_FILL: ClassVar[str] = "cavity_wall_insulation"
    CAVITY_WALL: ClassVar[HouseNeed] = HouseNeed(f"{InventoryPaths.ENVELOPE}.facade.cavity_wall_exists", (True,), "a cavity wall")
    WALL_TYPE: ClassVar[str] = f"{InventoryPaths.ENVELOPE}.facade.wall_type"
    CAVITY_WIDTH: ClassVar[str] = f"{InventoryPaths.ENVELOPE}.facade.cavity_width_in_mm"

    @staticmethod
    def stated(inventory: Mapping[str, Any], path: str) -> Any:
        """Return what the home inventory states at a path of the request, or `None` when it is absent or null.

        Example: ``home_inventory.building_config.general.basement`` gives ``"none"`` for a house stated to have no basement.
        """
        value: Any = {InventoryPaths.ROOT: inventory}
        for key in path.split("."):
            value = value.get(key) if isinstance(value, Mapping) else None
        return value

    @classmethod
    def contradiction(cls, inventory: Mapping[str, Any], measure_id: str) -> Optional[str]:
        """Return why the stated house does not fit a measure, or `None` when it fits or says nothing.

        Example: a basement stated as ``none`` beside ``basement_ceiling_insulation`` gives "basement_ceiling_insulation needs a
        basement that is unconditioned (beside home_inventory.building_config.general.basement = 'none')".

        Args:
            inventory: The home inventory of the request.
            measure_id: A measure of :attr:`BY_MEASURE`, planned or already performed; any other one fits.

        Returns:
            The sentence, or `None`.
        """
        need = cls.BY_MEASURE.get(measure_id)
        value, beside = cls._known(inventory, need.path) if need is not None else (None, "")
        if need is None or value is None or value in need.fitting:
            return None
        return f"{measure_id} needs {need.phrase} (beside {beside})"

    @classmethod
    def _known(cls, inventory: Mapping[str, Any], path: str) -> Tuple[Any, str]:
        """Return what the request says about a part of the house, and the statement that says it.

        A house whose roof is stated as flat has no attic, also where the attic itself is not stated. The value is `None` when
        the request says nothing.
        """
        value = cls.stated(inventory, path)
        if value is None and path == cls.ATTIC and cls.stated(inventory, InventoryPaths.ROOF_SHAPE) == "flat":
            return "none", f"{InventoryPaths.ROOF_SHAPE} = 'flat'"
        return value, f"{path} = {value!r}"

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
            if measure_id == cls.CAVITY_FILL:
                why = cls._without_a_cavity(inventory)
            else:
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
            if measure_id == cls.CAVITY_FILL and cls.stated(inventory, cls.WALL_TYPE) is None:
                need = cls.CAVITY_WALL
            if need is None or cls._known(inventory, need.path)[0] is not None or need.path in assumed:
                continue
            others: List[Set[Any]] = [set(other.fitting) for name in everything if (other := cls.BY_MEASURE.get(name)) and other.path == need.path]
            value = next(value for value in need.fitting if all(value in fitting for fitting in others))
            assumed[need.path] = (need.path, value, f"not stated; assumed because the planned measure '{measure_id}' needs {need.phrase}; {need.effect}")
        return list(assumed.values())

    @classmethod
    def _performed(cls, inventory: Mapping[str, Any]) -> List[str]:
        """Return the measures of :attr:`BY_MEASURE` the house already has."""
        performed = inventory.get("already_performed_measures") or {}
        return [measure_id for measure_id in cls.BY_MEASURE if isinstance(performed.get(measure_id), Mapping)]

    @classmethod
    def _without_a_cavity(cls, inventory: Mapping[str, Any]) -> Optional[str]:
        """Return why the stated facade has no cavity to fill, or `None` when it has one or the request does not say.

        The wall type is that of the largest wall, so a cavity wall stated to exist counts beside any type. For example,
        ``wall_type: timber_frame`` contradicts a fill, but not beside ``cavity_wall_exists: true``.
        """
        exists, wall_type = cls.stated(inventory, cls.CAVITY_WALL.path), cls.stated(inventory, cls.WALL_TYPE)
        if exists is False:
            beside = f"{cls.CAVITY_WALL.path} = False"
        elif exists is None and wall_type not in (None, "cavity_wall"):
            beside = f"{cls.WALL_TYPE} = {wall_type!r}"
        elif cls.stated(inventory, cls.CAVITY_WIDTH) == 0:
            beside = f"{cls.CAVITY_WIDTH} = 0"
        else:
            return None
        return f"{cls.CAVITY_FILL} needs {cls.CAVITY_WALL.phrase} (beside {beside})"

    @classmethod
    def _needs_another_house(cls, inventory: Mapping[str, Any], measure_id: str, everything: Sequence[str]) -> Optional[str]:
        """Return why a measure and another one of the request cannot be meant for one house, or `None`.

        Only where the request states nothing: a stated house is judged by :meth:`contradiction`.
        """
        need = cls.BY_MEASURE.get(measure_id)
        if need is None or cls._known(inventory, need.path)[0] is not None:
            return None
        for name in everything:
            other = cls.BY_MEASURE.get(name)
            if other is not None and other.path == need.path and not set(other.fitting) & set(need.fitting):
                return f"{measure_id} needs {need.phrase}, but {name} needs {other.phrase}; {need.path} states neither"
        return None
