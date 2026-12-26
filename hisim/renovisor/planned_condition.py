"""Refuses a planned measure that states a condition and nothing about what is installed.

The contract's notes say that a device is serviced by planning its measure again with the condition the work
leaves: `air_conditioners` with only `condition: good` is a cleaning. The same options may also mean a new unit
whose type and size nobody stated, because `good` is the condition of new work too. HiSim has no servicing and
would simulate and price a new device, so it refuses the request instead.
"""

from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Sequence, Tuple

from hisim.renovisor.inventory import InventoryPaths


class PlannedCondition:
    """Finds the planned measures of which a request says nothing but the condition."""

    #: The option that tells how worn a component is.
    CONDITION: ClassVar[str] = "condition"

    #: The options that do not say what is installed: the condition, and the year of the work.
    SAYS_NOTHING_INSTALLED: ClassVar[FrozenSet[str]] = frozenset({CONDITION, "installation_year"})

    #: The measures that are repairs themselves, so that the condition they leave is all there is to state.
    REPAIRS: ClassVar[FrozenSet[str]] = frozenset({"facade_surface"})

    #: What a probe of the condition states beside it, by ``measure.option``: a type or a size, without which the
    #: measure is refused. Measures with a required option need no entry, because every package states that option.
    PROBED_BESIDE: ClassVar[Dict[str, Dict[str, Any]]] = {
        "air_conditioners.condition": {"type_of_system": "split"},
        "battery_system.condition": {"capacity_in_kwh": 10.0},
        "roof_covering.condition": {"type_of_system": "clay_tiles"},
        "window_shading.condition": {"type_of_system": "outside_manual_exterior"},
    }

    @classmethod
    def refusals(cls, measures: Sequence[Mapping[str, Any]]) -> List[Tuple[str, str]]:
        """Return every planned measure that states only its condition, as request path and reason.

        Example: `{"id": "battery_system", "options": {"condition": "good"}}` is refused, with or without an
        `installation_year`. With a `capacity_in_kwh` beside the condition it is a purchase and passes. A measure
        without any option passes too: it is a purchase whose size HiSim chooses.

        Args:
            measures: The package's measures.

        Returns:
            The path of the measure's options and why they are refused, in the order of the package.
        """
        return [
            (
                f"{InventoryPaths.package_measure(index)}.options",
                f"'{entry['id']}' states only '{cls.CONDITION}', which can mean servicing the device or buying a new one. HiSim does not "
                "calculate servicing: leave the measure out, or state what is installed, such as its type or size",
            )
            for index, entry in enumerate(measures)
            if entry["id"] not in cls.REPAIRS and cls._only_condition(entry.get("options") or {})
        ]

    @classmethod
    def _only_condition(cls, options: Mapping[str, Any]) -> bool:
        """Return whether *options* state a condition and nothing that says what is installed.

        An option stated as `null` counts as not stated.
        """
        stated = {name for name, value in options.items() if value is not None}
        return cls.CONDITION in stated and stated <= cls.SAYS_NOTHING_INSTALLED
