"""The air conditioner an ``air_conditioners`` occurrence describes: whether HiSim simulates it, how large and how efficient it is.

The costs, the simulation and the check of the request all read the occurrence through :class:`CoolingUnit`, so that the
unit that is priced is the unit that is simulated.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, List, Mapping, Optional, Sequence

from hisim.components.simple_air_conditioner import SimpleAirConditioner, SimpleAirConditionerConfig
from hisim.renovisor.inventory import InventoryPaths


@dataclass(frozen=True)
class CoolingUnit:
    """A unit that cools the rooms with a refrigerant, in the terms of the ``cooling/simple_air_conditioner`` assembly.

    Example: a unit rated 3500 W with an efficiency of 3.2 at 35 °C is
    ``CoolingUnit(nominal_cooling_power_in_watt=3500.0, rated_energy_efficiency_ratio=3.2, is_assumed=False)``.

    Args:
        nominal_cooling_power_in_watt: The cooling capacity.
        rated_energy_efficiency_ratio: Cooling over electrical power at 35 °C outdoors.
        is_assumed: Whether the occurrence states no cooling point, so that both values are HiSim's assumption.
    """

    #: The measure whose occurrence is read.
    MEASURE: ClassVar[str] = "air_conditioners"
    #: The options that say what the unit is.
    TYPE: ClassVar[str] = "type_of_system"
    COOLING_POINTS: ClassVar[str] = "cooling_rating_points"
    HEATING_POINTS: ClassVar[str] = "heating_rating_points"
    #: The fields of a rating point.
    OUTDOOR_TEMPERATURE: ClassVar[str] = "outdoor_temperature_in_celsius"
    EFFICIENCY: ClassVar[str] = "efficiency"
    CAPACITY: ClassVar[str] = "capacity_in_watt"

    #: The type that cools by evaporating water, which HiSim has no model for.
    EVAPORATIVE: ClassVar[str] = "evaporative_cooling"
    #: The type of an occurrence that states none.
    DEFAULT_TYPE: ClassVar[str] = "split"

    #: The rated efficiencies the assembly accepts. Above the upper one the unit would beat the Carnot process.
    MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO: ClassVar[float] = 1.0
    MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO: ClassVar[float] = 9.5

    nominal_cooling_power_in_watt: float
    rated_energy_efficiency_ratio: float
    is_assumed: bool

    @classmethod
    def of(cls, options: Optional[Mapping[str, Any]]) -> Optional["CoolingUnit"]:
        """Return the unit HiSim simulates for an occurrence, or None when it simulates none.

        None is a house without a unit and an evaporative cooler. Every other type can cool and heat, so an occurrence
        that states only heating points, or no points at all, is a unit of the size HiSim assumes. Nothing is taken over
        from another unit: a split unit planned in place of a 5 kW one states its own size or gets the assumed one.

        Args:
            options: The occurrence's own options, or None when there is no unit.
        """
        if options is None or options.get(cls.TYPE) == cls.EVAPORATIVE:
            return None
        point = cls.nominal_point(options)
        if point is None:
            return cls.assumed()
        return cls(float(point[cls.CAPACITY]), cls.rated_efficiency(point), is_assumed=False)

    @classmethod
    def assumed(cls) -> "CoolingUnit":
        """Return the unit HiSim takes for an occurrence without a cooling point: the assembly's default, 2000 W with 3.75."""
        default = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
        return cls(default.nominal_cooling_power_w, default.rated_energy_efficiency_ratio, is_assumed=True)

    @classmethod
    def capacity_in_watt(cls, options: Mapping[str, Any]) -> Optional[float]:
        """Return the cooling capacity a unit is priced at, or None when nothing says how large it is.

        It is the capacity of the point nearest 35 °C, whatever the type, else that of the unit HiSim assumes. Example: an
        evaporative cooler of 4000 W gives 4000.0, one without a rating point None.

        Args:
            options: The occurrence's options.
        """
        point = cls.nominal_point(options)
        if point is not None:
            return float(point[cls.CAPACITY])
        unit = cls.of(options)
        return None if unit is None else unit.nominal_cooling_power_in_watt

    @classmethod
    def is_assumed_for(cls, options: Mapping[str, Any]) -> bool:
        """Return whether the capacity of an occurrence is HiSim's assumption, because it states no cooling point."""
        unit = cls.of(options)
        return unit is not None and unit.is_assumed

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

    #: Why a cooling point is refused.
    IMPOSSIBLE: ClassVar[str] = (
        f"converted to 35 °C, this efficiency is outside the {MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO:g} to "
        f"{MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO:g} HiSim can simulate for a unit with a refrigerant"
    )

    @classmethod
    def impossible_efficiencies(cls, inventory: Mapping[str, Any], measures: Sequence[Mapping[str, Any]]) -> List[str]:
        """Return the request paths of the efficiencies HiSim cannot simulate, of the house's unit and of a planned one.

        Only the point that is simulated is judged (:meth:`nominal_point`). Example: 14 at 35 °C is impossible, since the
        Carnot process reaches 9.6 there. 5.15 at 35 °C beside 20.3 at 20 °C is accepted: a data sheet states the efficiency
        below 35 °C at part load, where it is higher than the conversion to 35 °C assumes.

        Args:
            inventory: The home inventory.
            measures: The package's measures.
        """
        house = (inventory.get("already_performed_measures") or {}).get(cls.MEASURE)
        units = [(InventoryPaths.occurrence(cls.MEASURE), house)]
        units += [(f"package.measures[{index}].options", entry.get("options")) for index, entry in enumerate(measures) if entry.get("id") == cls.MEASURE]
        judged = [(path, cls._impossible_point(options)) for path, options in units]
        return [f"{path}.{cls.COOLING_POINTS}[{index}].{cls.EFFICIENCY}" for path, index in judged if index is not None]

    @classmethod
    def _impossible_point(cls, options: Any) -> Optional[int]:
        """Return the index of one unit's simulated cooling point when its efficiency is impossible, else None.

        An evaporative cooler is not judged, and neither is a unit with a point that lacks a number, which another check
        refuses.

        Args:
            options: The occurrence's options as the request states them, not checked yet.
        """
        if not isinstance(options, Mapping) or options.get(cls.TYPE) == cls.EVAPORATIVE:
            return None
        points = options.get(cls.COOLING_POINTS)
        numbers = (cls.OUTDOOR_TEMPERATURE, cls.EFFICIENCY)
        if not isinstance(points, list) or not all(
            isinstance(point, Mapping) and all(isinstance(point.get(name), (int, float)) for name in numbers) for point in points
        ):
            return None
        simulated = cls.nominal_point(options)
        if simulated is None or cls.MINIMUM_RATED_ENERGY_EFFICIENCY_RATIO <= cls.rated_efficiency(simulated) <= cls.MAXIMUM_RATED_ENERGY_EFFICIENCY_RATIO:
            return None
        return next(index for index, point in enumerate(points) if point is simulated)
