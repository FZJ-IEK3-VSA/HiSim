"""The air conditioner an ``air_conditioners`` occurrence describes: whether HiSim simulates it, how large and how efficient it is.

The simulation and the check of the request read the occurrence through :class:`CoolingUnit`. The costs of a simulated unit
are read from its component, never from the occurrence.
"""

import math
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.components.simple_air_conditioner import SimpleAirConditioner, SimpleAirConditionerConfig
from hisim.loadtypes import AirConditionerType
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request_bounds import BoundsTable, as_float, is_number


@dataclass(frozen=True)
class CoolingUnit:
    """A unit that cools the rooms with a refrigerant, in the terms of the ``cooling/simple_air_conditioner`` assembly.

    Example: a split unit rated 3500 W with an efficiency of 3.2 at 35 °C is ``CoolingUnit(nominal_cooling_power_in_watt=3500.0,
    rated_energy_efficiency_ratio=3.2, air_conditioner_type=AirConditionerType.SPLIT)``.

    Args:
        nominal_cooling_power_in_watt: The cooling capacity.
        rated_energy_efficiency_ratio: Cooling over electrical power at 35 °C outdoors.
        air_conditioner_type: The kind of unit, which decides its price (:meth:`type_of`).
        design_load_in_watt: The cooling the house needs, from which the unit is sized because the occurrence states no
            cooling point; None for a unit of a stated size.
    """

    #: The measure whose occurrence is read.
    MEASURE: ClassVar[str] = "air_conditioners"
    #: The options that say what the unit is.
    TYPE: ClassVar[str] = "type_of_system"
    COOLING_POINTS: ClassVar[str] = "cooling_rating_points"
    #: The two lists of rating points, one per mode.
    RATING_POINTS: ClassVar[Tuple[str, ...]] = (COOLING_POINTS, "heating_rating_points")
    #: The fields of a rating point.
    OUTDOOR_TEMPERATURE: ClassVar[str] = "outdoor_temperature_in_celsius"
    EFFICIENCY: ClassVar[str] = "efficiency"
    CAPACITY: ClassVar[str] = "capacity_in_watt"

    #: The type that cools by evaporating water, which HiSim has no model for.
    EVAPORATIVE: ClassVar[str] = "evaporative_cooling"
    #: The type of an occurrence that states none.
    DEFAULT_TYPE: ClassVar[AirConditionerType] = AirConditionerType.SPLIT

    #: The rated efficiencies the assembly accepts. Above the upper one the unit would beat the Carnot process.
    MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO: ClassVar[float] = 1.0
    MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO: ClassVar[float] = 9.5

    #: The usual sizes of a single unit in the manufacturers' lists, and the step a load above the largest is rounded up to:
    #: a larger house gets several units, whose sum is simulated as one.
    SIZES_IN_WATT: ClassVar[Tuple[float, ...]] = (2000.0, 2500.0, 3500.0, 5000.0, 7100.0)
    STEP_ABOVE_THE_SIZES_IN_WATT: ClassVar[float] = 500.0
    #: The largest unit the assembly accepts.
    LARGEST_SIMULATED_IN_WATT: ClassVar[float] = 50000.0

    nominal_cooling_power_in_watt: float
    rated_energy_efficiency_ratio: float
    air_conditioner_type: AirConditionerType
    design_load_in_watt: Optional[float] = None

    @classmethod
    def is_simulated(cls, options: Optional[Mapping[str, Any]]) -> bool:
        """Return whether HiSim simulates the unit of an occurrence: every type but an evaporative cooler.

        A unit that states only heating points is simulated too, because every other type can cool and heat.

        Args:
            options: The occurrence's own options, or None when there is no unit.
        """
        return options is not None and options.get(cls.TYPE) != cls.EVAPORATIVE

    @classmethod
    def type_of(cls, options: Mapping[str, Any]) -> AirConditionerType:
        """Return the kind of a simulated unit: the one its occurrence states, or a split unit when it states none.

        No other place fills a type that is not stated. Example: ``{"type_of_system": "multi_split"}`` is ``MULTI_SPLIT``.

        Args:
            options: The occurrence's options.

        Raises:
            KeyError: If the occurrence states a type that is not simulated, e.g. an evaporative cooler.
        """
        stated = options.get(cls.TYPE)
        return cls.DEFAULT_TYPE if stated is None else AirConditionerType[str(stated).upper()]

    @classmethod
    def is_sized_for_the_house(cls, options: Optional[Mapping[str, Any]]) -> bool:
        """Return whether a simulated unit gets its size from the house, because its occurrence states no cooling point."""
        return options is not None and cls.is_simulated(options) and cls.nominal_point(options) is None

    @classmethod
    def stated(cls, options: Mapping[str, Any]) -> "CoolingUnit":
        """Return the unit of an occurrence that states a cooling point, with the capacity and the efficiency of that point.

        Args:
            options: The occurrence's options.

        Raises:
            ValueError: If the occurrence states no cooling point.
        """
        point = cls.nominal_point(options)
        if point is None:
            raise ValueError(f"The air conditioner {dict(options)} states no {cls.COOLING_POINTS}, so its size comes from the house.")
        return cls(float(point[cls.CAPACITY]), cls.rated_efficiency(point), cls.type_of(options))

    @classmethod
    def for_load(cls, design_load_in_watt: float, air_conditioner_type: AirConditionerType) -> "CoolingUnit":
        """Return the unit for a house that needs a cooling power: the smallest size that covers it, with HiSim's default efficiency.

        Example: 2366 W takes a unit of 2500 W and 0 W one of 2000 W. Above the largest size the load is rounded up to a
        multiple of 500 W, so 7474 W takes 7500 W, up to the 50 kW HiSim can simulate.

        Args:
            design_load_in_watt: The cooling the house needs.
            air_conditioner_type: The kind of unit.
        """
        step_in_watt = cls.STEP_ABOVE_THE_SIZES_IN_WATT
        above_in_watt = math.ceil(design_load_in_watt / step_in_watt) * step_in_watt
        power_in_watt = next((size for size in cls.SIZES_IN_WATT if size >= design_load_in_watt), min(above_in_watt, cls.LARGEST_SIMULATED_IN_WATT))
        default = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
        return cls(power_in_watt, default.rated_energy_efficiency_ratio, air_conditioner_type, design_load_in_watt)

    @classmethod
    def stated_capacity_in_watt(cls, options: Mapping[str, Any]) -> Optional[float]:
        """Return the capacity of the cooling point nearest 35 °C, whatever the type, or None without a point.

        Args:
            options: The occurrence's options.
        """
        point = cls.nominal_point(options)
        return None if point is None else float(point[cls.CAPACITY])

    @classmethod
    def nominal_point(cls, options: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        """Return the cooling point nearest 35 °C, where the catalogue reads a unit's size, or None without a point.

        Example: of points at 20, 30 and 40 °C it is the one at 40 °C; at the same distance the warmer one counts.

        Args:
            options: The occurrence's options.
        """
        points: List[Mapping[str, Any]] = options.get(cls.COOLING_POINTS) or []
        rating_in_celsius = SimpleAirConditionerConfig.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS
        return min(
            points,
            key=lambda point: (abs(point[cls.OUTDOOR_TEMPERATURE] - rating_in_celsius), -point[cls.OUTDOOR_TEMPERATURE]),
            default=None,
        )

    @classmethod
    def rated_efficiency(cls, point: Mapping[str, Any]) -> float:
        """Return the efficiency at 35 °C of the unit that reaches a point's efficiency at the point's temperature.

        Example: 5.0 at 25 °C is 3.33 at 35 °C, because the refrigerant is lifted by 30 K instead of 20 K.

        Args:
            point: A cooling rating point.
        """
        default = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
        at_the_point = SimpleAirConditioner.energy_efficiency_ratio(
            indoor_air_temperature_in_celsius=default.RATING_INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
            outdoor_air_temperature_in_celsius=float(point[cls.OUTDOOR_TEMPERATURE]),
            evaporator_approach_in_kelvin=default.evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=default.condenser_approach_in_kelvin,
            eta_carnot=default.eta_carnot,
            minimal_refrigerant_lift_in_kelvin=default.minimal_refrigerant_lift_in_kelvin,
        )
        return default.rated_energy_efficiency_ratio * float(point[cls.EFFICIENCY]) / at_the_point

    #: The smallest unit the assembly accepts.
    SMALLEST_SIMULATED_IN_WATT: ClassVar[float] = 500.0
    #: Why the capacity and the efficiency of the simulated cooling point are refused.
    TOO_SMALL: ClassVar[str] = (
        f"this is the cooling point HiSim simulates, and HiSim simulates no air conditioner of less than {SMALLEST_SIMULATED_IN_WATT:g} W"
    )
    IMPOSSIBLE: ClassVar[str] = (
        f"converted to 35 °C, this efficiency is outside the {MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO:g} to "
        f"{MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO:g} HiSim can simulate for a unit with a refrigerant"
    )

    @classmethod
    def refusals(cls, inventory: Mapping[str, Any], measures: Sequence[Mapping[str, Any]]) -> List[Tuple[str, str]]:
        """Return the values HiSim cannot simulate, of the house's unit and of a planned one, as request path and reason.

        Only the point that is simulated is judged (:meth:`nominal_point`). Example: 14 at 35 °C is impossible, since the
        Carnot process reaches 9.6 there. 5.15 at 35 °C beside 20.3 at 20 °C is accepted: a data sheet states the efficiency
        below 35 °C at part load, where it is higher than the conversion to 35 °C assumes. For the same reason 450 W at
        20 °C beside 2000 W at 35 °C is accepted, while 450 W as the only point is refused.

        Args:
            inventory: The home inventory.
            measures: The package's measures.
        """
        house = (inventory.get("already_performed_measures") or {}).get(cls.MEASURE)
        units = [(InventoryPaths.occurrence(cls.MEASURE), house), *cls._planned(measures)]
        return [(f"{path}.{cls.COOLING_POINTS}{field}", reason) for path, options in units for field, reason in cls._refused_fields(options)]

    @classmethod
    def _planned(cls, measures: Sequence[Mapping[str, Any]]) -> List[Tuple[str, Any]]:
        """Return the request path and the options of every unit the package plans."""
        return [
            (f"{InventoryPaths.package_measure(index)}.options", entry.get("options"))
            for index, entry in enumerate(measures) if entry.get("id") == cls.MEASURE
        ]

    @classmethod
    def repeated_in_plan(cls, measures: Sequence[Mapping[str, Any]]) -> List[Tuple[str, str]]:
        """Return the repeated temperatures (:meth:`repeated_temperatures`) of the units the package plans.

        Args:
            measures: The package's measures.
        """
        return [problem for path, options in cls._planned(measures) for problem in cls.repeated_temperatures(options, path)]

    @classmethod
    def repeated_temperatures(cls, options: Any, path: str) -> List[Tuple[str, str]]:
        """Return every rating point at the outdoor temperature of an earlier one of its mode, as request path and reason.

        The catalogue refuses such a pair: it identifies a point by its temperature and gives the order of the points no
        meaning. Example: of 3000 W and 4000 W, both at 35 °C, the second is returned, since nothing says which one holds.

        Args:
            options: The unit's options as the request states them, not checked yet.
            path: The request path of the options.
        """
        repeated: List[Tuple[str, str]] = []
        for option in cls.RATING_POINTS:
            points = options.get(option) if isinstance(options, Mapping) else None
            seen: Dict[Any, int] = {}
            for index, point in enumerate(points if isinstance(points, list) else []):
                temperature = point.get(cls.OUTDOOR_TEMPERATURE) if isinstance(point, Mapping) else None
                if is_number(temperature) and seen.setdefault(temperature, index) != index:
                    reason = f"two {option} at {temperature} °C (beside {option}[{seen[temperature]}])"
                    repeated.append((f"{path}.{option}[{index}].{cls.OUTDOOR_TEMPERATURE}", reason))
        return repeated

    @classmethod
    def _refused_fields(cls, options: Any) -> List[Tuple[str, str]]:
        """Return the fields of one unit's simulated cooling point that are refused, e.g. ``[1].efficiency``, each with the reason.

        An evaporative cooler is not judged, and neither is a unit with a point that lacks a finite number, which another
        check refuses. An efficiency at an outdoor temperature outside the accepted range is not judged either: the temperature is
        refused on its own, and the conversion to 35 °C does not hold there.

        Args:
            options: The occurrence's options as the request states them, not checked yet.
        """
        if not isinstance(options, Mapping) or options.get(cls.TYPE) == cls.EVAPORATIVE:
            return []
        points = options.get(cls.COOLING_POINTS)
        numbers = (cls.OUTDOOR_TEMPERATURE, cls.EFFICIENCY, cls.CAPACITY)
        if not isinstance(points, list) or not all(
            isinstance(point, Mapping) and all(is_number(point.get(name)) and math.isfinite(as_float(point[name])) for name in numbers) for point in points
        ):
            return []
        simulated = cls.nominal_point(options)
        if simulated is None:
            return []
        place = next(index for index, point in enumerate(points) if point is simulated)
        refused = []
        if 0 < simulated[cls.CAPACITY] < cls.SMALLEST_SIMULATED_IN_WATT:
            refused.append((f"[{place}].{cls.CAPACITY}", cls.TOO_SMALL))
        is_convertible = BoundsTable.COOLING_POINT_OUTDOOR_TEMPERATURE_IN_CELSIUS.holds(simulated[cls.OUTDOOR_TEMPERATURE])
        if is_convertible and not cls.MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO <= cls.rated_efficiency(simulated) <= cls.MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO:
            refused.append((f"[{place}].{cls.EFFICIENCY}", cls.IMPOSSIBLE))
        return refused
