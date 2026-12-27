"""Refuses a planned measure that states a condition and nothing about what is installed.

The contract's notes say that a device is serviced by planning its measure again with the condition the work
leaves: `air_conditioners` with only `condition: good` is a cleaning. The same options may also mean a new unit
whose type and size nobody stated, because `good` is the condition of new work too. HiSim has no servicing and
would simulate and price a new device, so it refuses the request instead. A measure that is a repair itself, such as
`facade_surface`, may state its condition alone.
"""

from typing import Any, ClassVar, Dict, FrozenSet, Mapping, Optional, Set


class PlannedCondition:
    """Tells whether a planned measure states a condition without saying what is installed."""

    #: The option that tells how worn a component is.
    CONDITION: ClassVar[str] = "condition"

    #: The options, and the fields of a collector's or an array's record, that do not say what is installed: the condition,
    #: a battery's state of health, which is its condition as a number, and the year of the work.
    _SAYS_NOTHING_INSTALLED: ClassVar[FrozenSet[str]] = frozenset({CONDITION, "state_of_health_in_percent", "installation_year"})

    #: The measures that are repairs themselves, so that the condition they leave is all there is to state:
    #: those of the catalogue's category `repair`.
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
    def refusal(cls, measure_id: str, options: Mapping[str, Any]) -> Optional[str]:
        """Return why a planned measure is refused that states only its condition, or None for any other measure.

        Example: `battery_system` with `{"condition": "good"}` is refused, also with an `installation_year` or a
        `state_of_health_in_percent` beside it. With a `capacity_in_kwh` it is a purchase and passes, and so does a
        measure that states no condition. `solar_thermal_system` states its condition in the records of `faces`, so
        `{"faces": [{"condition": "good"}]}` is refused too, and a record with a face or a power passes.

        Args:
            measure_id: The catalogue id of the planned measure.
            options: Its options as the request states them, each valid by itself.

        Returns:
            The sentence for the user, or None.
        """
        stated = cls._stated(options)
        if measure_id in cls.REPAIRS or cls.CONDITION not in stated or not stated <= cls._SAYS_NOTHING_INSTALLED:
            return None
        return (
            f"'{measure_id}' states its condition but not what is installed, which can mean servicing the device or buying a new one. HiSim does "
            "not calculate servicing: leave the measure out, or state what is installed, such as its type or size"
        )

    @staticmethod
    def _stated(options: Mapping[str, Any]) -> FrozenSet[str]:
        """Return the names of the stated options, with the fields of its records in place of an option that is a list of records.

        Example: `{"supplies": "dhw_only", "faces": [{"condition": "good"}]}` gives `supplies` and `condition`.
        """
        names: Set[str] = set()
        for name, value in options.items():
            if isinstance(value, list):
                names.update(*value)
            else:
                names.add(name)
        return frozenset(names)
