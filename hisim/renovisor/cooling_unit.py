"""The air conditioner an ``air_conditioners`` occurrence describes: whether HiSim simulates it, how large and how efficient it is.

The simulation and the check of the request read the occurrence through :class:`CoolingUnit`. The costs of a simulated unit
are read from its component, never from the occurrence.
"""

import math
from dataclasses import dataclass, replace
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.components.air_conditioner import AirConditionerConfig, AirConditionerRatingPoint
from hisim.config import SizingContext, concrete
from hisim.loadtypes import AirConditionerType
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request_bounds import BoundsTable, as_float, is_number


@dataclass(frozen=True)
class CoolingUnit:
    """A unit that cools the rooms with a refrigerant, in the terms of the ``cooling/air_conditioner`` assembly.

    Example: a split unit rated 3500 W with an efficiency of 3.2 at 35 °C has one cooling point, ``{"outdoor_temperature_in_celsius":
    35.0, "capacity_in_watt": 3500.0, "efficiency": 3.2}``, and runs down to 1300 W.

    Args:
        cooling_points: The capacity and the efficiency at each outdoor temperature, in rising order of the temperature, and the share
            of the capacity at which the efficiency holds where that is not the full one.
        nominal_cooling_power_in_watt: The size of the unit, the capacity of the point nearest 35 °C.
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
    #: The field a simulated point has beside them when it was measured at part load, which no request states.
    POWER_SHARE: ClassVar[str] = "power_share"

    #: The type that cools by evaporating water, which HiSim has no model for.
    EVAPORATIVE: ClassVar[str] = "evaporative_cooling"
    #: The type of an occurrence that states none.
    DEFAULT_TYPE: ClassVar[AirConditionerType] = AirConditionerType.SPLIT

    #: The efficiencies at 35 °C a request can state: the lower limit holds for every cooling point, the upper one for the point that
    #: gives the size. The upper one lies just below the 9.6 of a loss-free refrigerant cycle.
    MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO: ClassVar[float] = 1.0
    MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO: ClassVar[float] = 9.5
    #: The share by which :meth:`greatest_efficiency` stays below the limit of the component, which refuses a value above it by a rounding error.
    ROUNDING_MARGIN: ClassVar[float] = 1e-12

    #: The usual sizes of a single unit in the manufacturers' lists, and the step a load above the largest is rounded up to:
    #: a larger house gets several units, whose sum is simulated as one.
    SIZES_IN_WATT: ClassVar[Tuple[float, ...]] = (2000.0, 2500.0, 3500.0, 5000.0, 7100.0)
    STEP_ABOVE_THE_SIZES_IN_WATT: ClassVar[float] = 500.0
    #: The largest unit a request can state, and the largest one a house gets.
    LARGEST_SIMULATED_IN_WATT: ClassVar[float] = 50000.0

    cooling_points: Tuple[Mapping[str, float], ...]
    nominal_cooling_power_in_watt: float
    air_conditioner_type: AirConditionerType
    design_load_in_watt: Optional[float] = None

    @property
    def minimum_power_share(self) -> float:
        """Return the smallest share of its power the unit runs at, which no request states: the usual one of split units of its size.

        A multi-split and a VRF system count as one outdoor unit of the whole size, because all their rooms share its
        compressor. Example: 0.261 for a unit of 3.5 kW of any kind. Every unit from 7.1 kW on has the 0.229 of 7.1 kW, so one of
        12 kW runs down to 2.7 kW.
        """
        generic: AirConditionerConfig = self._generic(self.nominal_cooling_power_in_watt).resolve(SizingContext())
        minimum_power_share: float = concrete(generic.minimum_cooling_power_share)
        return minimum_power_share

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
        """Return the unit of an occurrence that states a cooling point, with the full power at every one of them.

        A data sheet of a unit sold in the EU rates the unit at part load below 35 °C: 1100 W at 25 °C for a unit of 2500 W. A
        unit can cool at least as much in cooler outdoor air, so a point colder than the one that gives the size gets at least
        that size, here 2500 W. Without this the simulated unit would be too weak on every day below 35 °C. The efficiency
        holds at the stated 1100 W, so the point also gets their share of the 2500 W, 0.44. An efficiency above the limit of
        :meth:`greatest_efficiency` is lowered to it, because no point of the simulated unit can lie above it;
        :meth:`refusals` refuses it at the point that gives the size.

        Args:
            options: The occurrence's options.

        Raises:
            ValueError: If the occurrence states no cooling point.
        """
        point = cls.nominal_point(options)
        if point is None:
            raise ValueError(f"The air conditioner {dict(options)} states no {cls.COOLING_POINTS}, so its size comes from the house.")
        size_in_watt = float(point[cls.CAPACITY])
        simulated: List[Mapping[str, float]] = []
        for stated in sorted(options[cls.COOLING_POINTS], key=lambda stated: float(stated[cls.OUTDOOR_TEMPERATURE])):
            capacity_in_watt = float(stated[cls.CAPACITY])
            is_part_load = stated[cls.OUTDOOR_TEMPERATURE] < point[cls.OUTDOOR_TEMPERATURE] and capacity_in_watt < size_in_watt
            simulated.append(
                {
                    cls.OUTDOOR_TEMPERATURE: float(stated[cls.OUTDOOR_TEMPERATURE]),
                    cls.CAPACITY: size_in_watt if is_part_load else capacity_in_watt,
                    cls.EFFICIENCY: min(float(stated[cls.EFFICIENCY]), cls.greatest_efficiency(stated[cls.OUTDOOR_TEMPERATURE])),
                    **({cls.POWER_SHARE: capacity_in_watt / size_in_watt} if is_part_load else {}),
                }
            )
        return cls(tuple(simulated), size_in_watt, cls.type_of(options))

    @classmethod
    def changed_temperatures(cls, options: Mapping[str, Any], field: str) -> List[float]:
        """Return the outdoor temperatures of the cooling points that :meth:`stated` simulates with another value, in rising order.

        Example: 25.0 for the capacity of a unit of 2500 W at 35 °C and 1100 W at 25 °C, which is simulated with 2500 W there.

        Args:
            options: The options of an occurrence that states a cooling point.
            field: The value compared, :attr:`CAPACITY` or :attr:`EFFICIENCY`.
        """
        stated = {float(point[cls.OUTDOOR_TEMPERATURE]): float(point[field]) for point in options[cls.COOLING_POINTS]}
        simulated = cls.stated(options).cooling_points
        return [point[cls.OUTDOOR_TEMPERATURE] for point in simulated if point[field] != stated[point[cls.OUTDOOR_TEMPERATURE]]]

    @classmethod
    def for_load(cls, design_load_in_watt: float, air_conditioner_type: AirConditionerType) -> "CoolingUnit":
        """Return the unit for a house that needs a cooling power: the smallest size that covers it, with the efficiency usual for the size.

        Example: 2366 W takes a unit of 2500 W and 0 W one of 2000 W. Above the largest size the load is rounded up to a
        multiple of 500 W, so 7474 W takes 7500 W, up to the 50 kW HiSim can simulate.

        Args:
            design_load_in_watt: The cooling the house needs.
            air_conditioner_type: The kind of unit.
        """
        step_in_watt = cls.STEP_ABOVE_THE_SIZES_IN_WATT
        above_in_watt = math.ceil(design_load_in_watt / step_in_watt) * step_in_watt
        power_in_watt = next((size for size in cls.SIZES_IN_WATT if size >= design_load_in_watt), min(above_in_watt, cls.LARGEST_SIMULATED_IN_WATT))
        (generic,) = concrete(cls._generic(power_in_watt).cooling_points)
        point = {
            cls.OUTDOOR_TEMPERATURE: generic.outdoor_temperature_in_celsius,
            cls.CAPACITY: power_in_watt,
            cls.EFFICIENCY: generic.efficiency,
        }
        return cls((point,), power_in_watt, air_conditioner_type, design_load_in_watt)

    @staticmethod
    def _generic(nominal_cooling_power_in_watt: float) -> AirConditionerConfig:
        """Return HiSim's generic unit of a size, which says what is usual for it."""
        return AirConditionerConfig.for_generic_split("AirConditioner", nominal_cooling_power_in_watt, can_heat=False)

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
        return points[AirConditionerConfig.place_of_the_size([point[cls.OUTDOOR_TEMPERATURE] for point in points])] if points else None

    @classmethod
    def rated_efficiency(cls, point: Mapping[str, Any]) -> float:
        """Return the efficiency at 35 °C of the unit that reaches a point's efficiency at the point's temperature.

        Example: 5.0 at 25 °C is 3.33 at 35 °C, because the refrigerant is lifted by 30 K instead of 20 K.

        Args:
            point: A cooling rating point.
        """
        at_35_degrees = cls.greatest_efficiency(AirConditionerConfig.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS)
        return float(point[cls.EFFICIENCY]) * (at_35_degrees / cls.greatest_efficiency(point[cls.OUTDOOR_TEMPERATURE]))

    @classmethod
    def greatest_efficiency(cls, outdoor_temperature_in_celsius: float) -> float:
        """Return the efficiency of a loss-free refrigerant cycle at a cooling point, the most the simulated unit can have there.

        Example: 9.6 at 35 °C, 14.4 at 25 °C and 19.2 at 20 °C. A data sheet can state more below 35 °C, where it rates the
        unit at part load, with a smaller difference between the refrigerant and the air than at full power.

        Args:
            outdoor_temperature_in_celsius: The outdoor temperature of the point.
        """
        unit = cls._generic(AirConditionerConfig.GENERIC_NOMINAL_COOLING_POWER_IN_WATT)
        point = AirConditionerRatingPoint(float(outdoor_temperature_in_celsius), unit.nominal_cooling_power_in_watt, 1.0)
        (share_of_the_loss_free_cycle,) = replace(unit, cooling_points=[point]).cooling_quality_grades()
        return (1.0 - cls.ROUNDING_MARGIN) / share_of_the_loss_free_cycle

    #: The smallest unit a request can state.
    SMALLEST_SIMULATED_IN_WATT: ClassVar[float] = 500.0
    #: Why the capacity and the efficiency of a cooling point are refused.
    TOO_SMALL: ClassVar[str] = (
        f"this is the cooling point that gives the unit its size, and HiSim simulates no air conditioner of less than {SMALLEST_SIMULATED_IN_WATT:g} W"
    )
    IMPOSSIBLE: ClassVar[str] = (
        f"converted to 35 °C, this efficiency is outside the {MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO:g} to "
        f"{MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO:g} HiSim can simulate for a unit with a refrigerant"
    )

    @classmethod
    def refusals(cls, inventory: Mapping[str, Any], measures: Sequence[Mapping[str, Any]]) -> List[Tuple[str, str]]:
        """Return the values HiSim cannot simulate, of the house's unit and of a planned one, as request path and reason.

        An efficiency below 1 at 35 °C is refused at every point, because every point is simulated. The smallest capacity and the
        greatest efficiency are judged only at the point nearest 35 °C (:meth:`nominal_point`). Example: 14 at 35 °C is
        impossible, since the Carnot process reaches 9.6 there. 5.15 at 35 °C beside 20.3 at 20 °C is accepted: a data sheet
        states the efficiency below 35 °C at part load, where it is higher than the conversion to 35 °C assumes. For the same
        reason 450 W at 20 °C beside 2000 W at 35 °C is accepted, while 450 W as the only point is refused.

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
        """Return the fields of one unit's cooling points that are refused, e.g. ``[1].efficiency``, each with the reason.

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
        nominal = cls.nominal_point(options)
        refused = []
        for place, point in enumerate(points):
            gives_the_size = point is nominal
            if gives_the_size and 0 < point[cls.CAPACITY] < cls.SMALLEST_SIMULATED_IN_WATT:
                refused.append((f"[{place}].{cls.CAPACITY}", cls.TOO_SMALL))
            if not BoundsTable.COOLING_POINT_OUTDOOR_TEMPERATURE_IN_CELSIUS.holds(point[cls.OUTDOOR_TEMPERATURE]):
                continue
            rated = cls.rated_efficiency(point)
            if rated < cls.MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO or (gives_the_size and rated > cls.MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO):
                refused.append((f"[{place}].{cls.EFFICIENCY}", cls.IMPOSSIBLE))
        return refused
