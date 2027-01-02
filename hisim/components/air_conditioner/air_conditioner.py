"""The air conditioner: a split unit that cools and, with heating points, heats the room, and its room-air controller.

:class:`AirConditioner` is the unit, physics: a capacity and a Carnot law through rating points, and a compressor that
modulates down to a minimum share of its power. :class:`AirConditionerController` is a room thermostat: it decides from the air
temperature how much of its power the unit runs at.
"""

import dataclasses
import math
import numbers
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, ClassVar, Dict, List, NamedTuple, Optional, Sequence

import pandas as pd
from dataclasses_json import dataclass_json
from scipy.optimize import brentq

from hisim import component as cp, log, utils
from hisim.components.air_conditioner.rating import AirConditionerRatingPoint, RatingCurve, TypicalSplitUnits, TypicalValue
from hisim.components.air_conditioner.refrigerant_cycle import RefrigerantCycle
from hisim.config import AUTO, ComponentID, ConfigBase, DisplayConfig, Sizable, Size, SizingLaw, concrete, constructor, is_auto, law, preset, sized_field
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.energy_ratio import EnergyRatio, EnergyRatioName
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.explicit_state_controller import ExplicitStateController
from hisim.loadtypes import AirConditionerType, EnergyBalanceCarrier, EnergyRole, InandOutputType, LoadTypes, OutputAggregation, Units
from hisim.part_load import PartLoadCommand, PartLoadRule, StartOfStepPartLoadRule
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pi_thermostat import PiThermostatValve, PiValveSecantMemory


@dataclass_json
@dataclass
class AirConditionerConfig(ConfigBase):
    """Configuration of the air conditioner: its rating points, its minimum power and its kind.

    The unit is described by one or more **rating points** for cooling and, if it also heats, for heating. Between two
    points the capacity follows the straight line, beyond them it stays at the nearest point's. The efficiency follows the
    Carnot law of :class:`hisim.components.air_conditioner.refrigerant_cycle.RefrigerantCycle`, which every point meets exactly: each
    point gives a quality grade, the share of the loss-free efficiency the unit reaches there, and the grade is interpolated
    between the points and constant beyond them. The points are taken at the indoor air temperatures of EN 14511, 27 °C for
    cooling and 20 °C for heating.

    A request with one point describes a unit as well as a catalogue row with six. A unit of no particular maker is
    :meth:`for_generic_split`, and one of 3.5 kW the default, :meth:`preset_generic_split`. A product of the bundled catalogue is
    reached by naming it. What a product's data does not state stays ``AUTO`` and becomes the usual value of its size::

        AirConditionerConfig.for_generic_split("AirConditioner", 5000.0, can_heat=True)
        AirConditionerConfig.for_device("AirConditioner", "Daikin", "FTXZ35N/RXZ35N")

    The unit that heats a house alone takes its size from the house (:meth:`preset_generic_split_for_the_heating_load`): both lists of
    points are then ``AUTO``.

    What the unit costs follows from :attr:`air_conditioner_type` and :attr:`nominal_cooling_power_in_watt`, so no price is
    part of the configuration.
    """

    MAIN_CLASS = "hisim.components.air_conditioner.AirConditioner"

    #: Key under which the smart-devices database lists the air conditioners.
    CATALOGUE_NAME: ClassVar[str] = "Air Conditioner"
    #: Outdoor dry-bulb temperature of the EN 14511 standard cooling rating point, in °C, at which the size is stated.
    RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 35.0
    #: Indoor dry-bulb temperature of the EN 14511 cooling rating points, in °C.
    RATING_INDOOR_AIR_TEMPERATURE_FOR_COOLING_IN_CELSIUS: ClassVar[float] = 27.0
    #: Indoor dry-bulb temperature of the EN 14511 heating rating points, in °C.
    RATING_INDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS: ClassVar[float] = 20.0
    #: Outdoor dry-bulb temperature of the EN 14511 standard heating rating point, in °C.
    RATING_OUTDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS: ClassVar[float] = 7.0
    #: The size of :meth:`preset_generic_split`, in W: one of the size classes of the data sheets.
    GENERIC_NOMINAL_COOLING_POWER_IN_WATT: ClassVar[float] = 3500.0

    #: The laws of the points of a unit that heats the house: the cooling points give the size, and the heating points follow from it.
    COOLING_POINTS_LAW: ClassVar[SizingLaw] = law(
        lambda ctx: AirConditionerConfig.generic_split_for_heating_load(
            heating_load_in_watt=Size.HEATING_LOAD_IN_WATT.evaluate(ctx),
            design_outdoor_temperature_in_celsius=Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS.evaluate(ctx),
        ).cooling_points,
        reads=("heating_load_in_watt", "heating_reference_temperature_in_celsius"),
        description="the cooling point of the generic split unit that heats with heating_load_in_watt at heating_reference_temperature_in_celsius outdoors",
    )
    HEATING_POINTS_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.typical_heating_points(own.value_of("cooling_points")),
        reads=(),
        fields=("cooling_points",),
        description="the heating point usual among split units of the size of cooling_points",
    )
    #: The laws of the smallest shares and of the two efficiency ratios.
    MINIMUM_COOLING_POWER_SHARE_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.typical_of_points(TypicalSplitUnits.MINIMUM_COOLING_POWER_SHARE, own.value_of("cooling_points")),
        reads=(),
        fields=("cooling_points",),
        description="the smallest over the nominal cooling power, usual among split units of the size of cooling_points",
    )
    MINIMUM_HEATING_POWER_SHARE_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.typical_of_points(TypicalSplitUnits.MINIMUM_HEATING_POWER_SHARE, own.value_of("cooling_points")),
        reads=(),
        fields=("cooling_points",),
        description="the smallest over the nominal heating power, usual among split units of the size of cooling_points",
    )
    COOLING_EFFICIENCY_RATIO_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.typical_of_points(TypicalSplitUnits.COOLING_EFFICIENCY_RATIO_AT_MINIMUM_POWER, own.value_of("cooling_points")),
        reads=(),
        fields=("cooling_points",),
        description="the cooling efficiency at the smallest over that at the nominal power, usual among split units of the size of cooling_points",
    )
    HEATING_EFFICIENCY_RATIO_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.typical_of_points(TypicalSplitUnits.HEATING_EFFICIENCY_RATIO_AT_MINIMUM_POWER, own.value_of("cooling_points")),
        reads=(),
        fields=("cooling_points",),
        description="the heating efficiency at the smallest over that at the nominal power, usual among split units of the size of cooling_points",
    )

    component_id: ComponentID
    #: The unit's cooling at full power at one or more outdoor temperatures, in rising order of the temperature. ``AUTO``, which needs
    #: ``AUTO`` heating points beside it, is the generic unit that covers the heating load of the house.
    cooling_points: Sizable[List[AirConditionerRatingPoint]] = sized_field(
        rule=COOLING_POINTS_LAW, value_type=AirConditionerRatingPoint, default=dataclasses.MISSING
    )
    #: The smallest share of its full power at which the compressor runs without stopping while cooling, above 0 and at most 1.
    #: Left ``AUTO`` it is the usual one of the unit's size; state it for a unit whose data sheet does, and for several units
    #: simulated as one.
    minimum_cooling_power_share: Sizable[float] = sized_field(rule=MINIMUM_COOLING_POWER_SHARE_LAW, unit=Units.FRACTION)
    #: The same while heating, where data sheets state another share. Each of the two stands alone: where only one is stated, the other
    #: stays the usual one. A unit without heating points does not use it.
    minimum_heating_power_share: Sizable[float] = sized_field(rule=MINIMUM_HEATING_POWER_SHARE_LAW, unit=Units.FRACTION)
    #: The efficiency at the smallest power over that at full power, dimensionless, while cooling and while heating. In between
    #: the efficiency lies on the straight line. 1 is a unit whose efficiency does not depend on its power. ``AUTO`` as above.
    cooling_efficiency_ratio_at_minimum_power: Sizable[float] = sized_field(rule=COOLING_EFFICIENCY_RATIO_LAW, unit=Units.ANY)
    heating_efficiency_ratio_at_minimum_power: Sizable[float] = sized_field(rule=HEATING_EFFICIENCY_RATIO_LAW, unit=Units.ANY)
    #: The unit's heating at full power at one or more outdoor temperatures, in rising order; empty for a unit that only cools, which
    #: is the default. ``AUTO`` is the usual heating of a unit of the size of the cooling points.
    heating_points: Sizable[List[AirConditionerRatingPoint]] = sized_field(
        rule=HEATING_POINTS_LAW, value_type=AirConditionerRatingPoint, default_factory=list
    )
    #: Air minus evaporating refrigerant temperature, in K: the upper end of the typical 8-12 K range of direct-expansion air
    #: coils in https://elysiatools.com/en/tools/condensing-temperature-calculator (read 2026-12-10).
    evaporator_approach_in_kelvin: float = field(default=12.0, metadata={"unit": Units.KELVIN})
    #: Condensing refrigerant minus air temperature, in K: inside the typical 8-15 K range of the same calculator.
    condenser_approach_in_kelvin: float = field(default=10.0, metadata={"unit": Units.KELVIN})
    #: Smallest refrigerant lift the Carnot law is evaluated at, in K: a limit of the model, below which nothing supports the law.
    minimal_refrigerant_lift_in_kelvin: float = field(default=10.0, metadata={"unit": Units.KELVIN})
    #: The kind of unit. Only the lifecycle cost engine reads it; the physics is the same for every kind.
    air_conditioner_type: AirConditionerType = AirConditionerType.SPLIT

    def __post_init__(self) -> None:
        """Refuse a configuration that would make the power or the efficiency undefined.

        Raises:
            ValueError: If the unit has no cooling point, if its size is left to the heating load of the house while its heating points
                are stated or empty, if the points of a list are not in strictly rising order of their
                outdoor temperature, if a capacity or an efficiency is not finite and positive, if an efficiency is above the
                Carnot limit of its point, if a minimum power share or the power share of a point is outside (0, 1], if a
                direction that runs only at full power has a point at part load, if an efficiency ratio is not finite and
                positive, or if an approach or the minimum lift is outside its domain.
        """
        if is_auto(self.cooling_points) and self.is_a_number(self.heating_points):
            raise ValueError(
                "The size of an air conditioner follows from the heating load of the house only when it heats the house: beside "
                f"AUTO cooling_points the heating_points are AUTO as well, not {self.heating_points}."
            )
        if self.is_a_number(self.cooling_points) and not self.cooling_points:
            raise ValueError("An air conditioner needs at least one cooling point.")
        for direction, share in (("cooling", self.minimum_cooling_power_share), ("heating", self.minimum_heating_power_share)):
            if self.is_a_number(share) and (
                isinstance(share, bool) or not isinstance(share, numbers.Real) or not 0.0 < float(concrete(share)) <= 1.0
            ):
                raise ValueError(f"The minimum {direction} power share lies above 0 and is at most 1, not {share}.")
        for direction, ratio in (
            ("cooling", self.cooling_efficiency_ratio_at_minimum_power), ("heating", self.heating_efficiency_ratio_at_minimum_power)
        ):
            if self.is_a_number(ratio) and (
                isinstance(ratio, bool)
                or not isinstance(ratio, numbers.Real)
                or not (math.isfinite(float(concrete(ratio))) and float(concrete(ratio)) > 0.0)
            ):
                raise ValueError(f"The {direction} efficiency ratio at minimum power must be finite and positive, not {ratio}.")
        for direction, stated_points, share in (
            ("cooling", self.cooling_points, self.minimum_cooling_power_share), ("heating", self.heating_points, self.minimum_heating_power_share)
        ):
            if not self.is_a_number(stated_points):
                continue
            points = concrete(stated_points)
            temperatures_in_celsius = [point.outdoor_temperature_in_celsius for point in points]
            if not all(math.isfinite(temperature) for temperature in temperatures_in_celsius) or any(
                following <= previous for previous, following in zip(temperatures_in_celsius, temperatures_in_celsius[1:], strict=False)
            ):
                raise ValueError(f"The {direction} points need finite outdoor temperatures in rising order, not {temperatures_in_celsius}.")
            for point in points:
                if not all(math.isfinite(value) and value > 0.0 for value in (point.capacity_in_watt, point.efficiency)):
                    raise ValueError(f"The capacity and the efficiency of a {direction} point must be finite and positive, not {point}.")
                if not 0.0 < point.power_share <= 1.0:
                    raise ValueError(f"The power share of a {direction} point lies above 0 and is at most 1, not {point}.")
                if point.power_share < 1.0 and share == 1.0:
                    raise ValueError(f"A unit that runs only at full power has no {direction} point at part load, as {point} is.")
        for direction, points, quality_grades in (
            ("cooling", self.cooling_points, self.cooling_quality_grades), ("heating", self.heating_points, self.heating_quality_grades)
        ):
            grades = [] if not self.is_a_number(points) else quality_grades()
            if any(grade > 1.0 for grade in grades):
                raise ValueError(f"A {direction} point is more efficient than a loss-free Carnot cycle; the quality grades are {grades}.")

    @staticmethod
    def is_a_number(value: Any) -> bool:
        """Return whether a sizable field holds a concrete value already, not ``AUTO``, a sizing law, or empty ``None``.

        Args:
            value: The value of the field.
        """
        return not (is_auto(value) or isinstance(value, SizingLaw) or value is None)

    @property
    def nominal_cooling_power_in_watt(self) -> float:
        """Return the size by which units are sold and priced, in W."""
        return self.nominal_cooling_power_of_points_in_watt(concrete(self.cooling_points))

    @classmethod
    def nominal_cooling_power_of_points_in_watt(cls, cooling_points: Sequence[AirConditionerRatingPoint]) -> float:
        """Return the capacity of the cooling point nearest 35 °C outdoors, in W.

        A size is always a stated one, never a value between two points. Example: 4000 W at 30 °C and 3000 W at 40 °C is a
        unit of 3000 W, because at the same distance the warmer point counts.

        Args:
            cooling_points: The unit's cooling at full power, at least one point.
        """
        return cooling_points[cls.place_of_the_size([point.outdoor_temperature_in_celsius for point in cooling_points])].capacity_in_watt

    @classmethod
    def place_of_the_size(cls, outdoor_temperatures_in_celsius: Sequence[float]) -> int:
        """Return the place in a list of cooling points of the one that gives the unit its size: the one nearest 35 °C outdoors.

        Example: 2 for points at 20, 30 and 40 °C, because at the same distance the warmer point counts.

        Args:
            outdoor_temperatures_in_celsius: The outdoor temperatures of the cooling points, at least one, in any order.
        """
        distances = [(abs(temperature - cls.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS), -temperature) for temperature in outdoor_temperatures_in_celsius]
        return distances.index(min(distances))

    def carnot_parameters(self) -> Dict[str, float]:
        """Return the two approaches and the minimum lift, each in K, as the arguments the Carnot law takes."""
        return {
            "evaporator_approach_in_kelvin": self.evaporator_approach_in_kelvin,
            "condenser_approach_in_kelvin": self.condenser_approach_in_kelvin,
            "minimal_refrigerant_lift_in_kelvin": self.minimal_refrigerant_lift_in_kelvin,
        }

    def cooling_quality_grades(self) -> List[float]:
        """Return the share of the loss-free efficiency the unit reaches at each cooling point, at the point's power, dimensionless."""
        return [
            point.efficiency
            / RefrigerantCycle.energy_efficiency_ratio(
                indoor_air_temperature_in_celsius=self.RATING_INDOOR_AIR_TEMPERATURE_FOR_COOLING_IN_CELSIUS,
                outdoor_air_temperature_in_celsius=point.outdoor_temperature_in_celsius,
                eta_carnot=1.0,
                **self.carnot_parameters(),
            )
            for point in concrete(self.cooling_points)
        ]

    def heating_quality_grades(self) -> List[float]:
        """Return the share of the loss-free efficiency the unit reaches at each heating point, at the point's power, dimensionless."""
        return [
            point.efficiency
            / RefrigerantCycle.coefficient_of_performance(
                indoor_air_temperature_in_celsius=self.RATING_INDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS,
                outdoor_air_temperature_in_celsius=point.outdoor_temperature_in_celsius,
                eta_carnot=1.0,
                **self.carnot_parameters(),
            )
            for point in concrete(self.heating_points)
        ]

    @classmethod
    def typical_of_points(cls, values: Sequence[TypicalValue], cooling_points: Sequence[AirConditionerRatingPoint]) -> float:
        """Return what is usual among split units of the size these cooling points state.

        Args:
            values: One of the tables of :class:`hisim.components.air_conditioner.rating.TypicalSplitUnits`.
            cooling_points: The unit's cooling, at least one point.
        """
        return TypicalSplitUnits.at(values, cls.nominal_cooling_power_of_points_in_watt(cooling_points))

    @classmethod
    def typical_heating_points(cls, cooling_points: Sequence[AirConditionerRatingPoint]) -> List[AirConditionerRatingPoint]:
        """Return the heating usual among split units of the size these cooling points state.

        Args:
            cooling_points: The unit's cooling, at least one point.
        """
        unit = cls.for_generic_split("AirConditioner", cls.nominal_cooling_power_of_points_in_watt(cooling_points), can_heat=True)
        points: List[AirConditionerRatingPoint] = concrete(unit.heating_points)
        return points

    @preset(note=f"medians of {TypicalSplitUnits.SOURCE}, hisim/inputs/split_unit_data_sheets.csv")
    @classmethod
    def preset_generic_split(cls, name: str) -> "AirConditionerConfig":
        """Return a split unit of no particular maker that cools with 3.5 kW and also heats; another size is :meth:`for_generic_split`.

        Args:
            name: The instance name, which becomes the configuration's component identity.
        """
        return cls.for_generic_split(name, cls.GENERIC_NOMINAL_COOLING_POWER_IN_WATT, can_heat=True)

    @preset(note=f"medians of {TypicalSplitUnits.SOURCE}, hisim/inputs/split_unit_data_sheets.csv")
    @classmethod
    def preset_generic_split_for_the_heating_load(cls, name: str) -> "AirConditionerConfig":
        """Return a split unit of no particular maker that heats and cools, large enough to heat the house alone on the design day.

        Args:
            name: The instance name, which becomes the configuration's component identity.
        """
        return cls(component_id=ComponentID(name=name), cooling_points=AUTO, heating_points=AUTO)

    @constructor(note=f"medians of {TypicalSplitUnits.SOURCE}, hisim/inputs/split_unit_data_sheets.csv")
    @classmethod
    def for_generic_split(cls, name: str, nominal_cooling_power_in_watt: float, can_heat: bool) -> "AirConditionerConfig":
        """Return a split unit of no particular maker, with what is usual for its size.

        The data sheets state the cooling at 35 °C and the heating at 7 °C outdoors, so the unit has one point for each and the same
        greatest power at every outdoor temperature. In frost, and when it cools at more than 35 °C, a real one has less. The sheets
        reach from 2.5 to 7.1 kW; a smaller or larger unit has the efficiencies and shares of the nearer end.

        Args:
            name: Instance name of the air conditioner; its ``ComponentID`` is built from it.
            nominal_cooling_power_in_watt: The cooling at full power at 35 °C outdoors, in W.
            can_heat: Whether the unit also heats.
        """
        cooling_efficiency = TypicalSplitUnits.at(TypicalSplitUnits.COOLING_EFFICIENCY, nominal_cooling_power_in_watt)
        heating_points = []
        if can_heat:
            heating_power_in_watt = nominal_cooling_power_in_watt * TypicalSplitUnits.at(
                TypicalSplitUnits.HEATING_OVER_COOLING_POWER, nominal_cooling_power_in_watt
            )
            heating_efficiency = TypicalSplitUnits.at(TypicalSplitUnits.HEATING_EFFICIENCY, nominal_cooling_power_in_watt)
            heating_points.append(
                AirConditionerRatingPoint(cls.RATING_OUTDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS, heating_power_in_watt, heating_efficiency)
            )
        return cls(
            component_id=ComponentID(name=name),
            cooling_points=[AirConditionerRatingPoint(cls.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS, nominal_cooling_power_in_watt, cooling_efficiency)],
            heating_points=heating_points,
        )

    @classmethod
    def generic_split_for_heating_load(cls, *, heating_load_in_watt: float, design_outdoor_temperature_in_celsius: float) -> "AirConditionerConfig":
        """Return the generic split unit whose greatest heating power at the design outdoor temperature is the heating load of a house.

        A unit has three powers: the cooling at 35 °C by which it is sold, the heating at 7 °C on its data sheet, and the heating on the
        coldest day, which the house needs. The usual heating over cooling power gives the second from the first
        (:attr:`hisim.components.air_conditioner.rating.TypicalSplitUnits.HEATING_OVER_COOLING_POWER`), and the curve through the unit's
        heating points, the one the simulation follows, gives the third. The generic unit has one heating point and so the same power in
        frost as at 7 °C (:meth:`for_generic_split`), so a house that loses 7727 W at -7 °C gets a unit that heats with 7727 W and
        cools with 6754 W.

        Args:
            heating_load_in_watt: The heat the house loses at the design outdoor temperature, in W.
            design_outdoor_temperature_in_celsius: The outdoor temperature the heating load holds at, in °C.

        Raises:
            ValueError: If the heating load is not a finite real number above 0 W, or if the design outdoor temperature is not a
                finite real number below :attr:`RATING_INDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS` and above absolute zero.
        """
        def _as_finite_float(raw: Any, message: str) -> float:
            """Return ``raw`` as a finite float, or raise ``ValueError(message)``."""
            if isinstance(raw, bool) or not isinstance(raw, (int, float, numbers.Real)):
                raise ValueError(message)
            try:
                converted = float(raw)
            except OverflowError as error:
                raise ValueError(message) from error
            if not -math.inf < converted < math.inf:
                raise ValueError(message)
            return converted

        load_message = f"An air conditioner is sized for a finite heating load above 0 W, not {heating_load_in_watt!r} W."
        load_in_watt = _as_finite_float(heating_load_in_watt, load_message)
        if load_in_watt <= 0.0:
            raise ValueError(load_message)
        temperature_message = (
            "An air conditioner is sized for a finite design outdoor temperature below "
            f"{cls.RATING_INDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS:g} °C, not {design_outdoor_temperature_in_celsius!r} °C."
        )
        design_temperature_in_celsius = _as_finite_float(design_outdoor_temperature_in_celsius, temperature_message)
        if not -273.15 < design_temperature_in_celsius < cls.RATING_INDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS:
            raise ValueError(temperature_message)

        def of_size(nominal_cooling_power_in_watt: float) -> "AirConditionerConfig":
            """Return the generic unit of a size."""
            return cls.for_generic_split("AirConditioner", nominal_cooling_power_in_watt, can_heat=True)

        def missing_heating_power_in_watt(nominal_cooling_power_in_watt: float) -> float:
            """Return the heating load minus what the generic unit of a size delivers at the design outdoor temperature."""
            points = concrete(of_size(nominal_cooling_power_in_watt).heating_points)
            return load_in_watt - RatingCurve.value_at(
                design_temperature_in_celsius,
                [point.outdoor_temperature_in_celsius for point in points],
                [point.capacity_in_watt for point in points],
            )

        # The heating power grows with the size, and lies between a tenth and ten times of the cooling power for every unit.
        nominal_cooling_power_in_watt = brentq(missing_heating_power_in_watt, load_in_watt / 10.0, load_in_watt * 10.0)
        return of_size(float(nominal_cooling_power_in_watt))

    @constructor
    @classmethod
    def for_device(cls, name: str, manufacturer: str, model_name: str) -> "AirConditionerConfig":
        """Return the configuration of one named unit of the bundled smart-devices catalogue.

        The catalogue row gives three cooling and three heating points and, for one of the units, the smallest power. What it does not
        state about part load stays ``AUTO``. The database is read here, so a misspelling fails at build time.

        Args:
            name: Instance name of the air conditioner; its ``ComponentID`` is built from it.
            manufacturer: Manufacturer as the database spells it, e.g. ``"Panasonic"``.
            model_name: Model name as the database spells it, e.g. ``"CS-TZ71WKEW + CU-TZ71WKE"``.

        Raises:
            ValueError: If no catalogue row has that manufacturer and model name.
        """
        entries = utils.load_smart_appliance(cls.CATALOGUE_NAME)
        for entry in entries:
            if entry["Manufacturer"] == manufacturer and entry["Model"] == model_name:
                return cls.of_catalogue_entry(name, entry)
        known = ", ".join(f"{entry['Manufacturer']} / {entry['Model']}" for entry in entries)
        raise ValueError(
            f"Air conditioner model {manufacturer}/{model_name} not found in database. The smart devices database holds: {known}."
        )

    @classmethod
    def of_catalogue_entry(cls, name: str, entry: Dict[str, Any]) -> "AirConditionerConfig":
        """Return the configuration of one row of the smart-devices catalogue.

        Args:
            name: Instance name of the air conditioner; its ``ComponentID`` is built from it.
            entry: The row, with its outdoor temperatures in °C, capacities in W and efficiencies in W/W, and the smallest capacity
                of a direction in W where the unit's data sheet states it.

        Raises:
            ValueError: If the temperatures, capacities and efficiencies of a direction are not equally many.
        """

        def points(direction: str, efficiency_name: str) -> List[AirConditionerRatingPoint]:
            """Return the rating points of one direction, ``heating`` or ``cooling``, from the row's parallel lists."""
            return [
                AirConditionerRatingPoint(float(temperature), float(capacity), float(efficiency))
                for temperature, capacity, efficiency in zip(
                    entry[f"Outdoor temperature range - {direction}"], entry[f"{direction.capitalize()} capacity W"], entry[efficiency_name], strict=True
                )
            ]

        def smallest_share(direction: str, rated_at_in_celsius: float) -> Sizable[float]:
            """Return the smallest over the rated capacity of one direction, or ``AUTO`` for a row that does not state the smallest."""
            smallest_in_watt = entry.get(f"Minimum {direction} capacity W")
            if smallest_in_watt is None:
                return AUTO
            place = entry[f"Outdoor temperature range - {direction}"].index(rated_at_in_celsius)
            return float(smallest_in_watt) / float(entry[f"{direction.capitalize()} capacity W"][place])

        return cls(
            component_id=ComponentID(name=name),
            cooling_points=points("cooling", "EER W/W"),
            heating_points=points("heating", "COP W/W"),
            minimum_cooling_power_share=smallest_share("cooling", cls.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS),
            minimum_heating_power_share=smallest_share("heating", cls.RATING_OUTDOOR_AIR_TEMPERATURE_FOR_HEATING_IN_CELSIUS),
        )


class AirConditioner(cp.PhysicsComponent):
    """A split air conditioner that cools or heats the room air at the power its controller asks for.

    The controller sends a signed power share, positive for heating and negative for cooling, and the part of the step the
    unit runs at it. The heat is the capacity at the current outdoor temperature times both; the electricity is the heat
    divided by the efficiency of a Carnot cycle between the two air temperatures of the pass
    (:class:`AirConditionerConfig`). For example, a unit of 2000 W asked for a share of -0.65 for the whole step takes 1300 W
    from the room and, at an efficiency of 4, draws 325 W. The efficiency also depends on the power share (:class:`RatingCurve`).

    Apart from logging the minimum-lift warning once per run, the unit remembers nothing and calculates in every pass, a forced one
    included. It publishes its smallest power share for each direction, which is all its controller reads of it; 0 says that it does not
    work in that direction.

    Its energy ports: it consumes electricity (``ElectricalPowerConsumption``). While it heats it takes heat from the outside
    air (``HeatFromAmbientInWatt``) and delivers the sum as space heating (``HeatDeliveredInWatt``); while it cools it draws
    heat from the building (``HeatDrawnForCoolingInWatt``) and rejects that heat plus its electricity to the outside air
    (``HeatToAmbientInWatt``). Both directions of the building heat are non-negative outputs, tagged as heating and cooling of the
    room air, by which the building finds them (``HeatDeliveredInWatt`` carries the heating tag and space-heating port only when the
    configuration has heating points); the signed ``ThermalPowerDelivered`` carries no port.
    """

    cost_relevance = CostRelevance.PRICED

    #: Seconds in one hour, to turn a step's mean power in W into its energy in Wh.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    # Inputs
    OutdoorAirTemperature: ClassVar[str] = "TemperatureOutside"
    TemperatureIndoorAir: ClassVar[str] = "TemperatureIndoorAir"
    ModulatingPowerSignal: ClassVar[str] = "ModulatingPowerSignal"
    RequestedPartLoadRatio: ClassVar[str] = "RequestedPartLoadRatio"

    # Outputs
    ThermalPowerDelivered: ClassVar[str] = "ThermalPowerDelivered"
    #: The positive part of ThermalPowerDelivered, the heat delivered while heating, in W.
    HeatDeliveredInWatt: ClassVar[str] = "HeatDeliveredInWatt"
    #: Minus the negative part of ThermalPowerDelivered, the heat taken from the building while cooling, in W.
    HeatDrawnForCoolingInWatt: ClassVar[str] = "HeatDrawnForCoolingInWatt"
    #: The heat taken from the outside air while heating, in W, >= 0.
    HeatFromAmbientInWatt: ClassVar[str] = "HeatFromAmbientInWatt"
    #: The heat rejected to the outside air while cooling, in W, >= 0.
    HeatToAmbientInWatt: ClassVar[str] = "HeatToAmbientInWatt"
    ThermalEnergyDelivered: ClassVar[str] = "ThermalEnergyDelivered"
    ElectricalPowerConsumption: ClassVar[str] = "ElectricalPowerConsumption"
    #: The cooling part of ElectricalPowerConsumption, in W, >= 0; unported, it marks the cooling share for the Sankey.
    ElectricalPowerConsumptionForCoolingInWatt: ClassVar[str] = "ElectricalPowerConsumptionForCoolingInWatt"
    ElectricalEnergyConsumption: ClassVar[str] = "ElectricalEnergyConsumption"
    Efficiency: ClassVar[str] = "EnergyEfficiencyRatio"
    ActualPartLoadRatio: ClassVar[str] = "ActualPartLoadRatio"
    MinimumCoolingPowerShare: ClassVar[str] = "MinimumCoolingPowerShare"
    #: 0 for a unit that only cools.
    MinimumHeatingPowerShare: ClassVar[str] = "MinimumHeatingPowerShare"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: AirConditionerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initialize the unit and prepare the curves through its rating points."""
        self.my_simulation_parameters = my_simulation_parameters
        self.config: AirConditionerConfig = config
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.cooling_curve = RatingCurve.through(
            concrete(config.cooling_points),
            config.cooling_quality_grades(),
            minimum_power_share=concrete(config.minimum_cooling_power_share),
            efficiency_ratio_at_minimum_power=concrete(config.cooling_efficiency_ratio_at_minimum_power),
        )
        self.heating_curve = RatingCurve.through(
            concrete(config.heating_points),
            config.heating_quality_grades(),
            minimum_power_share=concrete(config.minimum_heating_power_share),
            efficiency_ratio_at_minimum_power=concrete(config.heating_efficiency_ratio_at_minimum_power),
        )
        #: The smallest shares, read in every pass; 0 for heating says that the unit only cools.
        self.minimum_cooling_power_share: float = self.cooling_curve.minimum_power_share
        self.minimum_heating_power_share: float = self.heating_curve.minimum_power_share if config.heating_points else 0.0
        #: Whether the run has logged that the minimum refrigerant lift took effect; the warning comes once per run.
        self.minimal_refrigerant_lift_warning_logged: bool = False

        self.t_out_channel = self.add_input(
            self.component_name, self.OutdoorAirTemperature, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.indoor_air_temperature_channel = self.add_input(
            self.component_name, self.TemperatureIndoorAir, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.modulating_power_signal_channel = self.add_input(
            self.component_name, self.ModulatingPowerSignal, LoadTypes.ANY, Units.FRACTION, True
        )

        self.thermal_power_generation_channel = self.add_output(
            self.component_name, self.ThermalPowerDelivered, LoadTypes.HEATING, Units.WATT, output_description="Delivered thermal power"
        )
        # The two directions of the signed heat above, each >= 0, which the building finds by their tags:
        # a port books one direction only. A cooling-only unit declares no heating tag or space-heating port.
        can_heat = bool(config.heating_points)
        self.heat_delivered_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.HeatDeliveredInWatt, LoadTypes.HEATING, Units.WATT,
            output_description=(
                f"Heat the device delivers to the building while it heats, in W, >= 0: {self.ThermalPowerDelivered} "
                "in a step in which it is positive, else 0."
            ),
            postprocessing_flag=[InandOutputType.HEATING_OF_ROOM_AIR] if can_heat else None,
            energy_port=EnergyPort(EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT) if can_heat else None,
        )
        self.heat_drawn_for_cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.HeatDrawnForCoolingInWatt, LoadTypes.COOLING, Units.WATT,
            output_description=(
                f"Heat the device takes out of the building while it cools, in W, >= 0: minus {self.ThermalPowerDelivered} "
                "in a step in which that is negative, else 0. The building books it as the cooling it gives the device."
            ),
            postprocessing_flag=[InandOutputType.COOLING_OF_ROOM_AIR],
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.COOLING),
        )
        # The outside air is the device's source while it heats and its sink while it cools.
        self.heat_from_ambient_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.HeatFromAmbientInWatt, LoadTypes.HEATING, Units.WATT,
            output_description=(
                f"Heat the device takes from the outside air while it heats, in W: {self.HeatDeliveredInWatt} minus "
                f"{self.ElectricalPowerConsumption} in a step in which it heats, else 0."
            ),
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        self.heat_to_ambient_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.HeatToAmbientInWatt, LoadTypes.HEATING, Units.WATT,
            output_description=(
                f"Heat the device rejects to the outside air while it cools, in W, >= 0: {self.HeatDrawnForCoolingInWatt} "
                f"plus {self.ElectricalPowerConsumption} in a step in which it cools, else 0."
            ),
            energy_port=EnergyPort(EnergyRole.PRODUCTION, EnergyBalanceCarrier.AMBIENT_HEAT),
        )
        self.thermal_energy_generation_channel = self.add_output(
            self.component_name, self.ThermalEnergyDelivered, LoadTypes.HEATING, Units.WATT_HOUR, output_description="Delivered thermal energy"
        )
        self.electrical_power_consumption_channel = self.add_output(
            self.component_name, self.ElectricalPowerConsumption, LoadTypes.ELECTRICITY, Units.WATT,
            # Without this flag the KPI layer never counts the air conditioner: it gathers total
            # electricity consumption from the postprocessing flags, not from the load type, so an
            # untagged consumer makes grid import exceed total consumption and the KPI run refuses.
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            output_description="Electrical power consumption",
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, cooling_share_output=self.ElectricalPowerConsumptionForCoolingInWatt),
        )
        self.electrical_power_consumption_for_cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.ElectricalPowerConsumptionForCoolingInWatt, LoadTypes.ELECTRICITY, Units.WATT,
            output_description=(
                f"The cooling part of {self.ElectricalPowerConsumption}, in W, >= 0: the electricity the device draws "
                "while it cools, else 0. Unported: the shared electricity port already books it in the balance and the "
                "meter, and this output only gives the cooling-subsystem Sankey its cooling electricity."
            ),
        )
        self.electrical_energy_consumption_channel = self.add_output(
            self.component_name, self.ElectricalEnergyConsumption, LoadTypes.ELECTRICITY, Units.WATT_HOUR, output_description="Electrical energy consumption"
        )
        self.eer_channel = self.add_output(
            self.component_name, self.Efficiency, LoadTypes.ANY, Units.ANY,
            output_description="Efficiency of the step: heat taken from the room, or delivered to it, over the electricity; 0 when off.",
            aggregation=OutputAggregation.RATIO,
        )

        self.minimum_cooling_power_share_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.MinimumCoolingPowerShare, LoadTypes.COOLING, Units.FRACTION,
            output_description="The smallest share of its greatest cooling power at which the device runs without stopping.",
        )
        self.minimum_heating_power_share_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.MinimumHeatingPowerShare, LoadTypes.HEATING, Units.FRACTION,
            output_description="The smallest share of its greatest heating power at which the device runs without stopping; 0 for a device that only cools.",
        )
        self.part_load_command = PartLoadCommand(
            self,
            requested_ratio_input_name=self.RequestedPartLoadRatio,
            actual_ratio_output_name=self.ActualPartLoadRatio,
            device_description="the air conditioner",
        )

        self.add_default_connections(self.get_default_connections_from_weather())
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_controller())

    @classmethod
    def get_default_connections_from_weather(cls) -> List[cp.ComponentConnection]:
        """Return the connection of the outdoor air temperature."""
        return [cp.ComponentConnection(cls.OutdoorAirTemperature, "Weather", "TemperatureOutside")]

    @classmethod
    def get_default_connections_from_building(cls) -> List[cp.ComponentConnection]:
        """Return the connection of the indoor air temperature the current step ends with."""
        return [cp.ComponentConnection(cls.TemperatureIndoorAir, "Building", "TemperatureIndoorAir")]

    @classmethod
    def get_default_connections_from_controller(cls) -> List[cp.ComponentConnection]:
        """Return the connections of the power signal and the requested part-load ratio."""
        return [
            cp.ComponentConnection(name, "AirConditionerController", name)
            for name in (cls.ModulatingPowerSignal, cls.RequestedPartLoadRatio)
        ]

    def efficiency(
        self, *, is_heating: bool, power_share: float, indoor_air_temperature_in_celsius: float, outdoor_air_temperature_in_celsius: float
    ) -> float:
        """Return the heat moved over the electricity drawn, dimensionless.

        At a rating point and its power share it is the efficiency of that point. For example, a unit with an EER of 3.75 at 35 °C has 3.75 there
        with 27 °C indoors, and less with a cooler room, because the refrigerant then evaporates colder.

        Args:
            is_heating: Whether the unit heats; it cools otherwise.
            power_share: The share of its greatest power the unit runs at, above 0 and at most 1.
            indoor_air_temperature_in_celsius: The indoor air temperature of the pass, in °C.
            outdoor_air_temperature_in_celsius: The outdoor air temperature of the pass, in °C.
        """
        curve = self.heating_curve if is_heating else self.cooling_curve
        carnot_law = RefrigerantCycle.coefficient_of_performance if is_heating else RefrigerantCycle.energy_efficiency_ratio
        return carnot_law(
            indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
            outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
            eta_carnot=curve.quality_grade_at(outdoor_air_temperature_in_celsius, power_share),
            **self.config.carnot_parameters(),
        )

    def warn_once_when_the_minimal_lift_takes_effect(
        self, *, cooled_air_temperature_in_celsius: float, heated_air_temperature_in_celsius: float
    ) -> None:
        """Log one warning per run the first time the minimum refrigerant lift replaces the lift of the two air temperatures.

        For example, cooling a room at 24 °C with 10 °C outdoors gives a lift of 8 K, below the 10 K minimum.

        Args:
            cooled_air_temperature_in_celsius: The air the unit takes heat from, in °C.
            heated_air_temperature_in_celsius: The air the unit gives heat to, in °C.
        """
        if self.minimal_refrigerant_lift_warning_logged:
            return
        lift_in_kelvin = RefrigerantCycle.refrigerant_lift_in_kelvin(
            cooled_air_temperature_in_celsius=cooled_air_temperature_in_celsius,
            heated_air_temperature_in_celsius=heated_air_temperature_in_celsius,
            evaporator_approach_in_kelvin=self.config.evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=self.config.condenser_approach_in_kelvin,
        )
        # false for a lift that is not a number, which the efficiency carries into the results
        if lift_in_kelvin < self.config.minimal_refrigerant_lift_in_kelvin:
            log.warning(
                f"{self.component_name}: pumping heat from {cooled_air_temperature_in_celsius:.1f} °C to "
                f"{heated_air_temperature_in_celsius:.1f} °C gives a refrigerant lift of {lift_in_kelvin:.2f} K, below the model's "
                f"minimum of {self.config.minimal_refrigerant_lift_in_kelvin} K, so the efficiency is that at the minimum. The "
                "minimum is a limit of the model, not of the device; this warning is logged once per run."
            )
            self.minimal_refrigerant_lift_warning_logged = True

    def write_to_report(self) -> List[str]:
        """Output relevant info to final simulation report."""
        return self.config.get_string_dict()

    def i_prepare_simulation(self) -> None:
        """Do nothing: the unit has nothing to prepare."""

    def i_save_state(self) -> None:
        """Do nothing: the unit has no simulation state."""

    def i_restore_state(self) -> None:
        """Do nothing: the unit has no simulation state."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Do nothing: the energy balance checks the unit's ports."""

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Publish the heat and the electricity of the pass, and the smallest power shares the controller decides within.

        The unit refuses a share the compressor cannot hold, for example 0.3 where its smallest is 0.4, because less heat is only
        possible by running for a part of the step.

        Args:
            timestep: The step.
            stsv: The values of the pass.
            force_convergence: Not read: the unit is physics and calculates in a forced pass as in any other.

        Raises:
            ValueError: If the controller asks for more than the unit's full power, for less than its smallest without being off, or for
                a ratio outside [0, 1].
        """
        outdoor_in_celsius = stsv.get_input_value(self.t_out_channel)
        indoor_in_celsius = stsv.get_input_value(self.indoor_air_temperature_channel)
        signal = stsv.get_input_value(self.modulating_power_signal_channel)
        PartLoadRule.validated_ratio(abs(signal), self.modulating_power_signal_channel.fullname)
        minimum_power_share = self.minimum_heating_power_share if signal > 0.0 else self.minimum_cooling_power_share
        if 0.0 < abs(signal) < minimum_power_share:
            raise ValueError(
                f"{self.modulating_power_signal_channel.fullname}: the unit runs at {minimum_power_share} of its greatest power or more, not at {signal}."
            )
        ratio = self.part_load_command.requested_ratio(stsv)
        greatest_power_in_watt = (self.heating_curve if signal > 0.0 else self.cooling_curve).capacity_in_watt_at(outdoor_in_celsius)
        # positive while the unit heats, negative while it cools
        heat_in_watt = greatest_power_in_watt * signal * ratio
        efficiency = 0.0
        electricity_in_watt = 0.0
        if heat_in_watt != 0.0:
            is_heating = heat_in_watt > 0.0
            efficiency = self.efficiency(
                is_heating=is_heating,
                power_share=abs(signal),
                indoor_air_temperature_in_celsius=indoor_in_celsius,
                outdoor_air_temperature_in_celsius=outdoor_in_celsius,
            )
            self.warn_once_when_the_minimal_lift_takes_effect(
                cooled_air_temperature_in_celsius=outdoor_in_celsius if is_heating else indoor_in_celsius,
                heated_air_temperature_in_celsius=indoor_in_celsius if is_heating else outdoor_in_celsius,
            )
            electricity_in_watt = abs(heat_in_watt) / efficiency
        delivered_in_watt = max(0.0, heat_in_watt)
        drawn_in_watt = max(0.0, -heat_in_watt)
        hours_per_timestep = self.my_simulation_parameters.seconds_per_timestep / self.SECONDS_PER_HOUR

        stsv.set_output_value(self.eer_channel, efficiency)
        stsv.set_output_value(self.electrical_power_consumption_channel, electricity_in_watt)
        stsv.set_output_value(self.electrical_power_consumption_for_cooling_channel, electricity_in_watt if drawn_in_watt > 0.0 else 0.0)
        stsv.set_output_value(self.electrical_energy_consumption_channel, electricity_in_watt * hours_per_timestep)
        stsv.set_output_value(self.thermal_power_generation_channel, heat_in_watt)
        stsv.set_output_value(self.heat_delivered_channel, delivered_in_watt)
        stsv.set_output_value(self.heat_drawn_for_cooling_channel, drawn_in_watt)
        stsv.set_output_value(self.heat_from_ambient_channel, delivered_in_watt - electricity_in_watt if delivered_in_watt > 0.0 else 0.0)
        stsv.set_output_value(self.heat_to_ambient_channel, drawn_in_watt + electricity_in_watt if drawn_in_watt > 0.0 else 0.0)
        stsv.set_output_value(self.thermal_energy_generation_channel, heat_in_watt * hours_per_timestep)
        stsv.set_output_value(self.minimum_cooling_power_share_channel, self.minimum_cooling_power_share)
        stsv.set_output_value(self.minimum_heating_power_share_channel, self.minimum_heating_power_share)
        self.part_load_command.publish_actual_ratio(stsv, ratio if heat_in_watt != 0.0 else 0.0)

    def energy_ratios(self, column: Callable[[str], pd.Series]) -> Dict[EnergyRatioName, EnergyRatio]:
        """Return the heat given to and taken out of the rooms, each with its electricity; a unit that only cools has no heat to give."""
        for_cooling_in_watt = column(self.ElectricalPowerConsumptionForCoolingInWatt)
        ratios = {EnergyRatioName.COOLING: EnergyRatio(column(self.HeatDrawnForCoolingInWatt), for_cooling_in_watt)}
        if self.config.heating_points:
            for_heating_in_watt = column(self.ElectricalPowerConsumption) - for_cooling_in_watt
            ratios[EnergyRatioName.SPACE_HEATING] = EnergyRatio(column(self.HeatDeliveredInWatt), for_heating_in_watt)
        return ratios

    def get_component_kpi_entries(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        electricity_consumption_kwh: Optional[float] = None
        thermal_energy_delivered_cooling_in_kwh = 0.0
        thermal_energy_delivered_heating_in_kwh = 0.0
        for index, output in enumerate(all_outputs):
            if output.component_name != self.component_name or output.unit != Units.WATT_HOUR:
                continue
            if output.field_name == self.ElectricalEnergyConsumption:
                electricity_consumption_kwh = round(sum(postprocessing_results.iloc[:, index]) * 1e-3, 1)
            elif output.field_name == self.ThermalEnergyDelivered:
                series = postprocessing_results.iloc[:, index]
                thermal_energy_delivered_cooling_in_kwh = round(series[series < 0].sum() * 1e-3, 1)
                thermal_energy_delivered_heating_in_kwh = round(series[series > 0].sum() * 1e-3, 1)
        assert electricity_consumption_kwh is not None

        kpi_specs = [
            ("Electrical energy consumption", "kWh", electricity_consumption_kwh),
            ("Thermal energy delivered - cooling", "kWh", thermal_energy_delivered_cooling_in_kwh),
            ("Thermal energy delivered - heating", "kWh", thermal_energy_delivered_heating_in_kwh),
        ]
        return [
            KpiEntry(
                name=name,
                unit=unit,
                value=value,
                tag=KpiTagEnumClass.AIR_CONDITIONER,
                description=self.component_name,
            )
            for name, unit, value in kpi_specs
        ]


@dataclass_json
@dataclass
class AirConditionerControllerConfig(ConfigBase):
    """Configuration of the air conditioner's controller: the shortest time the unit runs and the shortest time it rests.

    The set temperatures belong to the room thermostat (:class:`hisim.components.room_thermostat.RoomThermostat`), the law that
    turns the air temperature into a power share to :class:`hisim.subcomponents.pi_thermostat.PiThermostatValve`. Steps longer
    than :attr:`hisim.simulationparameters.SimulationParameters.part_load_above_seconds` are about as long as the two times and
    ignore them. The named default is :meth:`preset_standard`::

        AirConditionerControllerConfig.preset_standard("AirConditionerController")
    """

    MAIN_CLASS = "hisim.components.air_conditioner.AirConditionerController"

    component_id: ComponentID
    #: Shortest time the unit runs once it has started, in seconds; 0 means no minimum. Not read in steps longer than
    #: ``part_load_above_seconds``.
    minimum_runtime_s: float = field(default=1800.0, metadata={"unit": Units.SECONDS})
    #: Shortest time the unit rests once it has stopped, in seconds; 0 means no minimum. Not read in steps longer than
    #: ``part_load_above_seconds``.
    minimum_idle_time_s: float = field(default=900.0, metadata={"unit": Units.SECONDS})

    def __post_init__(self) -> None:
        """Refuse a value the control law has no meaning for.

        Raises:
            ValueError: If a minimum time is not finite or negative.
        """
        for name in ("minimum_runtime_s", "minimum_idle_time_s"):
            if not math.isfinite(getattr(self, name)) or getattr(self, name) < 0.0:
                raise ValueError(f"The air conditioner's controller needs a finite {name} of at least 0 s, not {getattr(self, name)!r}.")

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "AirConditionerControllerConfig":
        """Return the fleet's controller: at least 30 minutes of running and 15 of rest.

        Args:
            name: Instance name of the controller in the simulation.
        """
        return cls(component_id=ComponentID(name=name))


class AirConditionerControllerMode(str, Enum):
    """What the controller asks of the air conditioner: heat, cool or stay off."""

    HEATING = "heating"
    COOLING = "cooling"
    OFF = "off"


class AirConditionerControllerState(NamedTuple):
    """Everything the controller remembers from one time step to the next, and everything it publishes."""

    #: The share of its greatest power the unit runs at, from its smallest share to 1; 0 when off.
    power_share: float
    #: The part of the step the unit runs at that share, from 0 to 1; 1 in steps short enough for run and idle times, 0 when off.
    part_load_ratio: float
    #: The time from the start of the step in which the mode last changed to the end of this one, in seconds.
    seconds_since_change: float
    #: The integral part of the thermostat law the next step works with, dimensionless. It belongs to :attr:`direction`.
    integral: float
    #: The memory of the solver that finds the power share within a step. Its ``timestep`` is the step the state was decided in, its
    #: ``active_mode`` the direction the season asked for.
    solver: PiValveSecantMemory

    @property
    def direction(self) -> AirConditionerControllerMode:
        """Return whether the season asked for heating or for cooling; off before the first step."""
        if self.solver.active_mode == 0:
            return AirConditionerControllerMode.OFF
        return AirConditionerControllerMode.HEATING if self.solver.active_mode > 0 else AirConditionerControllerMode.COOLING

    @property
    def mode(self) -> AirConditionerControllerMode:
        """Return whether the unit heats, cools or is off."""
        return self.direction if self.power_share > 0.0 else AirConditionerControllerMode.OFF


class AirConditionerController(ExplicitStateController[AirConditionerControllerState], cp.L1ControllerComponent):
    """Holds the room air at its heating or cooling set temperature with an air conditioner, as a room thermostat does.

    All it reads of the room is the air temperature. The law of the radiator valves
    (:class:`hisim.subcomponents.pi_thermostat.PiThermostatValve`) turns it into the *demand*, from 0 to 1: 0.5 at the set
    temperature, 1 when the room is 1 K on the wrong side of it, 0 when it is 1 K on the right side. The integral part shifts this
    slowly, so that the air is at the set temperature on average. The unit cools only outside the heating season and heats only
    inside it.

    A unit cannot run below its smallest power share. In steps of up to ``part_load_above_seconds`` it therefore starts and stops
    (:meth:`next_power_share`). Longer steps are about as long as its run and idle times. There it gives the demand on average: a
    demand of at least the smallest share for the whole step, a lower one with the smallest share for a part of the step.

    The first pass of a step still reads the air of the step before, so it repeats what the unit did then; only a unit that ran the
    other way before a change of the season is off at once. From the second pass on the solver looks for the share at which the room,
    heated or cooled with it, asks for the same share. There always is a second pass, because :attr:`SecondsSinceLastChange` changes
    with every step.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    TemperatureIndoorAir: ClassVar[str] = "TemperatureIndoorAir"
    #: The unit's smallest power share in each direction; 0 where the unit does not work.
    MinimumCoolingPowerShare: ClassVar[str] = "MinimumCoolingPowerShare"
    MinimumHeatingPowerShare: ClassVar[str] = "MinimumHeatingPowerShare"
    EffectiveSetHeatingTemperatureInCelsius: ClassVar[str] = "EffectiveSetHeatingTemperatureInCelsius"
    EffectiveSetCoolingTemperatureInCelsius: ClassVar[str] = "EffectiveSetCoolingTemperatureInCelsius"
    #: 1 on a day of the heating season, 0 otherwise, as the heating curve publishes it.
    HeatingSeason: ClassVar[str] = "HeatingSeason"

    # Outputs
    ModulatingPowerSignal: ClassVar[str] = "ModulatingPowerSignal"
    RequestedPartLoadRatio: ClassVar[str] = "RequestedPartLoadRatio"
    SecondsSinceLastChange: ClassVar[str] = "SecondsSinceLastChange"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: AirConditionerControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initialize the controller with a unit that is off and has rested long enough to start."""
        self.my_simulation_parameters = my_simulation_parameters
        self.config: AirConditionerControllerConfig = config
        self.thermostat = PiThermostatValve()
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        def temperature_input(name: str) -> cp.ComponentInput:
            """Add a mandatory temperature input, in °C."""
            return self.add_input(self.component_name, name, LoadTypes.TEMPERATURE, Units.CELSIUS, True)

        self.indoor_air_temperature_channel = temperature_input(self.TemperatureIndoorAir)
        self.effective_set_heating_temperature_channel = temperature_input(self.EffectiveSetHeatingTemperatureInCelsius)
        self.effective_set_cooling_temperature_channel = temperature_input(self.EffectiveSetCoolingTemperatureInCelsius)
        self.minimum_cooling_power_share_channel = self.add_input(
            self.component_name, self.MinimumCoolingPowerShare, LoadTypes.COOLING, Units.FRACTION, True
        )
        self.minimum_heating_power_share_channel = self.add_input(
            self.component_name, self.MinimumHeatingPowerShare, LoadTypes.HEATING, Units.FRACTION, True
        )
        self.heating_season_channel = self.add_input(
            self.component_name, self.HeatingSeason, LoadTypes.ANY, Units.BINARY, True
        )
        self.operation_modulating_signal_channel = self.add_output(
            self.component_name, self.ModulatingPowerSignal, LoadTypes.ANY, Units.FRACTION,
            output_description=(
                "The share of its greatest power the air conditioner runs at, from -1 to 1: positive while it heats, negative "
                "while it cools, 0 when off."
            ),
        )
        self.requested_part_load_ratio_channel = self.add_output(
            self.component_name, self.RequestedPartLoadRatio, LoadTypes.ANY, Units.FRACTION,
            output_description="The part of the step the air conditioner is to run at that share, from 0 to 1; 0 when off.",
        )
        self.seconds_since_last_change_channel = self.add_output(
            self.component_name, self.SecondsSinceLastChange, LoadTypes.TIME, Units.SECONDS,
            output_description=(
                "How long the unit has run, or rested, at the end of the step, in s. It changes in every step, so that no step ends "
                "after the first pass, which reads the room of the step before and decides nothing."
            ),
        )
        self.add_default_connections(self.get_default_connections_from_building())
        self.add_default_connections(self.get_default_connections_from_air_conditioner())
        self.add_default_connections(self.get_default_connections_from_room_thermostat())
        self.add_default_connections(self.get_default_connections_from_heating_curve())

    @classmethod
    def get_default_connections_from_building(cls) -> List[cp.ComponentConnection]:
        """Return the connection of the room's air temperature."""
        return [cp.ComponentConnection(cls.TemperatureIndoorAir, "Building", cls.TemperatureIndoorAir)]

    @classmethod
    def get_default_connections_from_air_conditioner(cls) -> List[cp.ComponentConnection]:
        """Return the connections of the unit's smallest power share in each direction."""
        return [cp.ComponentConnection(name, "AirConditioner", name) for name in (cls.MinimumCoolingPowerShare, cls.MinimumHeatingPowerShare)]

    @classmethod
    def get_default_connections_from_room_thermostat(cls) -> List[cp.ComponentConnection]:
        """Return the connections of the effective heating and cooling set temperatures."""
        return [
            cp.ComponentConnection(name, "RoomThermostat", name)
            for name in (cls.EffectiveSetHeatingTemperatureInCelsius, cls.EffectiveSetCoolingTemperatureInCelsius)
        ]

    @classmethod
    def get_default_connections_from_heating_curve(cls) -> List[cp.ComponentConnection]:
        """Return the connection of the heating season."""
        return [cp.ComponentConnection(cls.HeatingSeason, "HeatingCurveController", cls.HeatingSeason)]

    @staticmethod
    def next_power_share(
        *,
        demand: float,
        solved_share: float,
        minimum_power_share: float,
        ran_before_the_step: bool,
        share_of_the_last_pass: float,
        may_change: bool,
    ) -> float:
        """Return the power share of a pass in a step short enough for run and idle times, 0 when the unit is off.

        ======= =========================================================== ===============================
        Unit    Condition                                                   Power share
        ======= =========================================================== ===============================
        off     idle time over, and the demand at least the smallest share  the smallest share
        off     started by an earlier pass of this step                     the smallest share
        off     otherwise                                                   0
        running run time over, and a demand of 0 at the smallest share      0
        running stopped by an earlier pass of this step                     0
        running otherwise                                                   the solved one, at least the smallest
        ======= =========================================================== ===============================

        "Off" and "running" mean the step *before*. A change made by one pass is kept by the later ones, because the room that a
        started unit has moved towards the set temperature would stop it again.

        With a smallest share of 0.35, no integral part and a cooling set temperature of 24 °C the unit starts at 23.7 °C and stops
        at 23 °C.

        Args:
            demand: What the thermostat asks for with the room of this pass, from 0 to 1.
            solved_share: The share the solver tries next, from 0 to 1.
            minimum_power_share: The smallest share the unit runs at, above 0.
            ran_before_the_step: Whether the unit ran in the step before.
            share_of_the_last_pass: The share the room of this pass is the answer to.
            may_change: Whether the unit has run, or rested, long enough to stop, or to start.
        """
        if not ran_before_the_step:
            started = share_of_the_last_pass > 0.0 or (may_change and demand >= minimum_power_share)
            return minimum_power_share if started else 0.0
        if share_of_the_last_pass <= 0.0 or (may_change and demand <= 0.0 and share_of_the_last_pass <= minimum_power_share):
            return 0.0
        return max(solved_share, minimum_power_share)

    def initial_state(self) -> AirConditionerControllerState:
        """Return a unit that is off and has rested long enough to start."""
        return AirConditionerControllerState(0.0, 0.0, self.config.minimum_idle_time_s, 0.0, PiValveSecantMemory())

    def decide(
        self, *, timestep: int, stsv: cp.SingleTimeStepValues, state: AirConditionerControllerState
    ) -> AirConditionerControllerState:
        """Return the mode, the power share and the part of the step for the room of this pass.

        What the unit did in the pass before, to which the room of this pass is the answer, comes from the last free pass
        (:attr:`state_of_last_free_pass`), not from ``state``.

        Args:
            timestep: The step.
            stsv: The values of the pass.
            state: The state at the end of the step before.

        Raises:
            ValueError: If the smallest power share lies outside [0, 1].
        """
        is_heating_season = stsv.get_input_value(self.heating_season_channel) > 0.5
        air_in_celsius = stsv.get_input_value(self.indoor_air_temperature_channel)
        if is_heating_season:
            direction = AirConditionerControllerMode.HEATING
            error_in_kelvin = stsv.get_input_value(self.effective_set_heating_temperature_channel) - air_in_celsius
            minimum_power_share_channel = self.minimum_heating_power_share_channel
        else:
            direction = AirConditionerControllerMode.COOLING
            error_in_kelvin = air_in_celsius - stsv.get_input_value(self.effective_set_cooling_temperature_channel)
            minimum_power_share_channel = self.minimum_cooling_power_share_channel
        minimum_power_share = PartLoadRule.validated_ratio(stsv.get_input_value(minimum_power_share_channel), minimum_power_share_channel.fullname)
        solver_direction = 1 if is_heating_season else -1
        runs_part_load = self.my_simulation_parameters.runs_part_load()
        ran_the_other_way = state.mode not in (direction, AirConditionerControllerMode.OFF)
        integral = state.integral if state.direction == direction else 0.0
        last_pass = self.state_of_last_free_pass

        share, ratio = 0.0, 0.0
        # Smallest share 0: the unit does not work in this direction, or no pass of the run has told its share yet.
        if minimum_power_share == 0.0 or last_pass.solver.timestep != timestep:
            if minimum_power_share == 0.0:
                integral = 0.0
            elif not ran_the_other_way:
                share, ratio = state.power_share, state.part_load_ratio
            # The step is noted, so the solver takes the next pass for the second one and narrows its search from the first answer on.
            solver = PiValveSecantMemory(timestep=timestep, active_mode=solver_direction)
        else:
            raw_demand = self.thermostat.raw_target_opening(error_in_kelvin=error_in_kelvin, integral=integral)
            demand = min(1.0, max(0.0, raw_demand))
            mean_share_of_the_last_pass = last_pass.power_share * last_pass.part_load_ratio
            opening, solver = self.thermostat.step_opening(
                target=demand,
                raw_target=raw_demand,
                previous_opening=mean_share_of_the_last_pass,
                timestep=timestep,
                active_mode=solver_direction,
                memory=last_pass.solver,
            )
            if runs_part_load:
                if opening > 0.0:
                    share, ratio = StartOfStepPartLoadRule.signal_and_ratio(landing_signal_step=opening, minimal_signal=minimum_power_share)
            elif not ran_the_other_way:
                share = self.next_power_share(
                    demand=demand,
                    solved_share=opening,
                    minimum_power_share=minimum_power_share,
                    ran_before_the_step=state.mode != AirConditionerControllerMode.OFF,
                    share_of_the_last_pass=last_pass.power_share,
                    may_change=state.seconds_since_change
                    >= (self.config.minimum_idle_time_s if state.mode == AirConditionerControllerMode.OFF else self.config.minimum_runtime_s),
                )
                ratio = 1.0 if share > 0.0 else 0.0
            integral = self.thermostat.next_integral(
                integral=integral,
                error_in_kelvin=error_in_kelvin,
                # A unit that has to run on heats or cools a room that asks for nothing. If the integral part stood still then and only
                # grew after the unit stopped, the room would be too warm, or too cold, on average.
                opening=max(demand, mean_share_of_the_last_pass),
                seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            )
        decided = AirConditionerControllerState(share, ratio, state.seconds_since_change, integral, solver)
        seconds_before_step = state.seconds_since_change if decided.mode == state.mode else 0.0
        return decided._replace(seconds_since_change=seconds_before_step + self.my_simulation_parameters.seconds_per_timestep)

    def publish(self, *, stsv: cp.SingleTimeStepValues, state: AirConditionerControllerState) -> None:
        """Write the signed power share, the part of the step and the time since the last change of a state.

        Args:
            stsv: The values of the pass.
            state: The state whose outputs are written.
        """
        stsv.set_output_value(self.operation_modulating_signal_channel, self.signed_power_share(state))
        stsv.set_output_value(self.requested_part_load_ratio_channel, state.part_load_ratio)
        stsv.set_output_value(self.seconds_since_last_change_channel, state.seconds_since_change)

    @staticmethod
    def signed_power_share(state: AirConditionerControllerState) -> float:
        """Return the power share of a state as the unit reads it: positive for heating, negative for cooling, 0 when off."""
        return -state.power_share if state.mode == AirConditionerControllerMode.COOLING else state.power_share

    def i_prepare_simulation(self) -> None:
        """Do nothing: the controller has nothing to prepare."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Do nothing: the controller moves no energy."""

    def write_to_report(self) -> List[str]:
        """Return the configuration for the report."""
        return self.config.get_string_dict()

    def get_component_kpi_entries(
        self, all_outputs: List[cp.ComponentOutput], postprocessing_results: pd.DataFrame
    ) -> List[KpiEntry]:
        """Return no KPI: the unit reports what it delivered and drew."""
        return []
