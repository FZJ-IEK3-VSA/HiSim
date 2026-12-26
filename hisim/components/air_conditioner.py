"""The air conditioner: a split unit that cools and, with heating points, heats the room, and its room-air controller.

:class:`AirConditioner` is the unit, physics: a capacity and a Carnot law through rating points, and a compressor that
modulates down to a minimum share of its power. :class:`AirConditionerController` decides how much of its power the unit
runs at, on the room of the current step.
"""

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar, Dict, List, NamedTuple, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd
from dataclasses_json import dataclass_json

from hisim import component as cp, log, utils
from hisim.config import ComponentID, ConfigBase, DisplayConfig, Sizable, SizingLaw, concrete, constructor, is_auto, law, preset, sized_field
from hisim.economics.facts import CostRelevance
from hisim.energy_port import EnergyPort
from hisim.explicit_state_controller import ExplicitStateController
from hisim.loadtypes import AirConditionerType, EnergyBalanceCarrier, EnergyRole, InandOutputType, LoadTypes, Units
from hisim.part_load import PartLoadCommand, PartLoadRule, StartOfStepPartLoadRule
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.refrigerant_cycle import RefrigerantCycle


@dataclass_json
@dataclass
class AirConditionerRatingPoint:
    """What a unit delivers at one outdoor temperature, as a data sheet states it.

    For example, a unit rated at 3.5 kW of cooling with an efficiency of 3.27 at 35 °C is
    ``AirConditionerRatingPoint(35.0, 3500.0, 3.27)``. A data sheet for the EU states part load at the other temperatures: a unit
    of 2.5 kW that cools with 1.1 kW at 25 °C at an efficiency of 12.7 is ``AirConditionerRatingPoint(25.0, 2500.0, 12.7, 0.44)``.
    """

    #: Outdoor dry-bulb temperature of the measurement, in °C.
    outdoor_temperature_in_celsius: float
    #: The heat the unit takes from the room while cooling, or delivers to it while heating, at full power, in W.
    capacity_in_watt: float
    #: That heat divided by the electrical power, dimensionless: the EER of a cooling, the COP of a heating point.
    efficiency: float
    #: The share of the capacity at which the efficiency was measured, above 0 and at most 1.
    power_share: float = 1.0


class SplitUnitSize(NamedTuple):
    """One size of a common split unit: its heat and its electrical power at nominal and at minimum power, all in W."""

    nominal_cooling_power_in_watt: float
    minimum_cooling_power_in_watt: float
    nominal_electrical_power_for_cooling_in_watt: float
    minimum_electrical_power_for_cooling_in_watt: float
    nominal_heating_power_in_watt: float
    minimum_heating_power_in_watt: float
    nominal_electrical_power_for_heating_in_watt: float
    minimum_electrical_power_for_heating_in_watt: float

    @property
    def minimum_power_share(self) -> float:
        """Return the minimum over the nominal cooling power, e.g. 1300 W / 3500 W = 0.37."""
        return self.minimum_cooling_power_in_watt / self.nominal_cooling_power_in_watt

    @property
    def cooling_efficiency_ratio_at_minimum_power(self) -> float:
        """Return the cooling efficiency at minimum over that at nominal power, e.g. 4.48 / 3.27 = 1.37 for 3.5 kW."""
        minimum = self.minimum_cooling_power_in_watt / self.minimum_electrical_power_for_cooling_in_watt
        return minimum / (self.nominal_cooling_power_in_watt / self.nominal_electrical_power_for_cooling_in_watt)

    @property
    def heating_efficiency_ratio_at_minimum_power(self) -> float:
        """Return the heating efficiency at minimum over that at nominal power, e.g. 4.48 / 4.04 = 1.11 for 3.5 kW."""
        minimum = self.minimum_heating_power_in_watt / self.minimum_electrical_power_for_heating_in_watt
        return minimum / (self.nominal_heating_power_in_watt / self.nominal_electrical_power_for_heating_in_watt)


@dataclass_json
@dataclass
class AirConditionerConfig(ConfigBase):
    """Configuration of the air conditioner: its rating points, its minimum power and its kind.

    The unit is described by one or more **rating points** for cooling and, if it also heats, for heating. Between two
    points the capacity follows the straight line, beyond them it stays at the nearest point's. The efficiency follows the
    Carnot law of :class:`hisim.subcomponents.refrigerant_cycle.RefrigerantCycle`, which every point meets exactly: each
    point gives a quality grade, the share of the loss-free efficiency the unit reaches there, and the grade is interpolated
    between the points and constant beyond them. The points are taken at the indoor air temperatures of EN 14511, 27 °C for
    cooling and 20 °C for heating.

    A request with one point describes a unit as well as a catalogue row with six. The named default is
    :meth:`preset_samsung_ac120`; any other unit of the bundled catalogue is reached by naming it, and one that fits a
    building's heating load by :meth:`for_building_load`::

        AirConditionerConfig.for_device("AirConditioner", "Daikin", "FTXZ35N/RXZ35N")
        AirConditionerConfig.for_building_load("AirConditioner", 11430.0, -7.0)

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
    #: The six sizes of Daikin's FTXP-N + RXP-N split units, "Product flyer" ECPEN23-046 (01/2023),
    #: https://www.daikin.eu/content/dam/document-library/catalogues/ac/split/FTXP-N,%20RXP-N_Product%20flyer_ECPEN23-046_English.pdf
    SPLIT_UNIT_SIZES: ClassVar[Tuple[SplitUnitSize, ...]] = (
        SplitUnitSize(2000.0, 1300.0, 530.0, 310.0, 2500.0, 1300.0, 520.0, 250.0),
        SplitUnitSize(2500.0, 1300.0, 660.0, 310.0, 3000.0, 1300.0, 690.0, 250.0),
        SplitUnitSize(3500.0, 1300.0, 1070.0, 290.0, 4000.0, 1300.0, 990.0, 290.0),
        SplitUnitSize(5000.0, 1700.0, 1385.0, 320.0, 6000.0, 1700.0, 1579.0, 440.0),
        SplitUnitSize(6000.0, 1700.0, 1824.0, 332.0, 7000.0, 1700.0, 1928.0, 456.0),
        SplitUnitSize(7100.0, 2300.0, 2689.0, 449.0, 8200.0, 2300.0, 2571.0, 617.0),
    )
    #: Share of the building's design heating load that :meth:`for_building_load` sizes the unit's heating capacity to, at
    #: the building's heating reference temperature. Measured over a year on a house in Seville, a unit of 0.8 of the load
    #: ran at full power for 4 h in heating and 22 h in cooling, one of 0.6 for 121 h and 197 h.
    CAPACITY_SHARE_FOR_BUILDING_LOAD: ClassVar[float] = 0.8

    #: The laws of :attr:`minimum_power_share` and of the two efficiency ratios: the values of the common split unit nearest in
    #: size to the one the cooling points state.
    MINIMUM_POWER_SHARE_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.split_unit_of_points(own.value_of("cooling_points")).minimum_power_share,
        reads=(),
        fields=("cooling_points",),
        description="the smallest over the nominal power of the common split unit nearest in size to cooling_points",
    )
    COOLING_EFFICIENCY_RATIO_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.split_unit_of_points(own.value_of("cooling_points")).cooling_efficiency_ratio_at_minimum_power,
        reads=(),
        fields=("cooling_points",),
        description="the cooling efficiency at the smallest over that at the nominal power of the common split unit nearest in size to cooling_points",
    )
    HEATING_EFFICIENCY_RATIO_LAW: ClassVar[SizingLaw] = law(
        lambda _ctx, own: AirConditionerConfig.split_unit_of_points(own.value_of("cooling_points")).heating_efficiency_ratio_at_minimum_power,
        reads=(),
        fields=("cooling_points",),
        description="the heating efficiency at the smallest over that at the nominal power of the common split unit nearest in size to cooling_points",
    )

    component_id: ComponentID
    #: The unit's cooling at full power at one or more outdoor temperatures, in rising order of the temperature.
    cooling_points: List[AirConditionerRatingPoint]
    #: The smallest share of its full power at which the compressor runs without stopping, above 0 and at most 1. The same
    #: share holds for cooling and heating. Sizable: left ``AUTO`` it is computed by :data:`MINIMUM_POWER_SHARE_LAW` from the
    #: cooling points; state it for a unit whose data sheet does, and for several units simulated as one.
    minimum_power_share: Sizable[float] = sized_field(rule=MINIMUM_POWER_SHARE_LAW, unit=Units.FRACTION)
    #: The efficiency at the minimum power over that at full power, dimensionless, while cooling and while heating. In between
    #: the efficiency lies on the straight line. 1 is a unit whose efficiency does not depend on its power. Sizable like the
    #: minimum power share, from the same unit.
    cooling_efficiency_ratio_at_minimum_power: Sizable[float] = sized_field(rule=COOLING_EFFICIENCY_RATIO_LAW, unit=Units.FRACTION)
    heating_efficiency_ratio_at_minimum_power: Sizable[float] = sized_field(rule=HEATING_EFFICIENCY_RATIO_LAW, unit=Units.FRACTION)
    #: The unit's heating at full power at one or more outdoor temperatures, in rising order; empty for a unit that only cools.
    heating_points: List[AirConditionerRatingPoint] = field(default_factory=list)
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
            ValueError: If the unit has no cooling point, if the points of a list are not in strictly rising order of their
                outdoor temperature, if a capacity or an efficiency is not finite and positive, if an efficiency is above the
                Carnot limit of its point, if the minimum power share or the power share of a point is outside (0, 1], if an
                efficiency ratio is not finite and positive, or if an approach or the minimum lift is outside its domain.
        """
        if not self.cooling_points:
            raise ValueError("An air conditioner needs at least one cooling point.")
        if not is_auto(self.minimum_power_share) and not 0.0 < concrete(self.minimum_power_share) <= 1.0:
            raise ValueError(f"The minimum power share lies above 0 and is at most 1, not {self.minimum_power_share}.")
        for direction, ratio in (
            ("cooling", self.cooling_efficiency_ratio_at_minimum_power), ("heating", self.heating_efficiency_ratio_at_minimum_power)
        ):
            if not is_auto(ratio) and not (math.isfinite(concrete(ratio)) and concrete(ratio) > 0.0):
                raise ValueError(f"The {direction} efficiency ratio at minimum power must be finite and positive, not {ratio}.")
        for direction, points in (("cooling", self.cooling_points), ("heating", self.heating_points)):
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
        for direction, grades in (("cooling", self.cooling_quality_grades()), ("heating", self.heating_quality_grades())):
            if any(grade > 1.0 for grade in grades):
                raise ValueError(f"A {direction} point is more efficient than a loss-free Carnot cycle; the quality grades are {grades}.")

    @property
    def nominal_cooling_power_in_watt(self) -> float:
        """Return the size by which units are sold and priced, in W."""
        return self.nominal_cooling_power_of_points_in_watt(self.cooling_points)

    @classmethod
    def nominal_cooling_power_of_points_in_watt(cls, cooling_points: Sequence[AirConditionerRatingPoint]) -> float:
        """Return the capacity of the cooling point nearest 35 °C outdoors, in W.

        A size is always a stated one, never a value between two points. Example: 4000 W at 30 °C and 3000 W at 40 °C is a
        unit of 3000 W, because at the same distance the warmer point counts.

        Args:
            cooling_points: The unit's cooling at full power, at least one point.
        """
        rating_in_celsius = cls.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS
        return min(
            cooling_points,
            key=lambda point: (abs(point.outdoor_temperature_in_celsius - rating_in_celsius), -point.outdoor_temperature_in_celsius),
        ).capacity_in_watt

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
            for point in self.cooling_points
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
            for point in self.heating_points
        ]

    @classmethod
    def split_unit_of_size(cls, nominal_cooling_power_in_watt: float) -> SplitUnitSize:
        """Return the common split unit of the nearest size, for a unit whose own smallest power is not known.

        For example, a 3.4 kW unit takes that of the 3.5 kW size and one of 12 kW that of the largest size, 7.1 kW. Several units
        simulated as one all run at the same share, so the caller passes the size of the largest single unit, not their sum.
        Between two sizes equally near, the smaller one counts.

        Args:
            nominal_cooling_power_in_watt: The nominal cooling power of one unit, in W.
        """
        return min(cls.SPLIT_UNIT_SIZES, key=lambda size: abs(size.nominal_cooling_power_in_watt - nominal_cooling_power_in_watt))

    @classmethod
    def split_unit_of_points(cls, cooling_points: Sequence[AirConditionerRatingPoint]) -> SplitUnitSize:
        """Return the common split unit nearest in size to a unit with these cooling points.

        Args:
            cooling_points: The unit's cooling, at least one point.
        """
        return cls.split_unit_of_size(cls.nominal_cooling_power_of_points_in_watt(cooling_points))

    @preset(note='smart-devices catalogue, Samsung "AC120HBHFKH/SA - AC120HCAFKH/SA"')
    @classmethod
    def preset_samsung_ac120(cls, name: str) -> "AirConditionerConfig":
        """Return the fleet's air conditioner, Samsung's 12 kW ducted split AC120HBHFKH/SA - AC120HCAFKH/SA, at its rating.

        Args:
            name: The instance name, which becomes the configuration's component identity.
        """
        return cls.for_device(name, manufacturer="Samsung", model_name="AC120HBHFKH/SA - AC120HCAFKH/SA")

    @preset(note='Daikin FTXP20N + RXP20N, "Product flyer" ECPEN23-046, cooling only')
    @classmethod
    def preset_cooling_only_split(cls, name: str) -> "AirConditionerConfig":
        """Return a 2 kW split unit that only cools, with the nominal efficiency of 3.75 of Daikin's FTXP20N + RXP20N.

        Args:
            name: The instance name, which becomes the configuration's component identity.
        """
        point = AirConditionerRatingPoint(cls.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS, 2000.0, 3.75)
        return cls(ComponentID(name=name), cooling_points=[point])

    @constructor
    @classmethod
    def for_device(cls, name: str, manufacturer: str, model_name: str, scale_factor: float = 1.0) -> "AirConditionerConfig":
        """Return the configuration of one named unit of the bundled smart-devices catalogue.

        The catalogue row gives three cooling and three heating points; the minimum power share is that of the unit's own
        size, whatever the scale factor. The database is read here, so a misspelling fails at build time.

        Args:
            name: Instance name of the air conditioner; its ``ComponentID`` is built from it.
            manufacturer: Manufacturer as the database spells it, e.g. ``"Panasonic"``.
            model_name: Model name as the database spells it, e.g. ``"CS-TZ71WKEW + CU-TZ71WKE"``.
            scale_factor: Multiplier on every capacity. 1.0, the default, runs the unit at its catalogue rating.

        Raises:
            ValueError: If no catalogue row has that manufacturer and model name.
        """
        entries = utils.load_smart_appliance(cls.CATALOGUE_NAME)
        for entry in entries:
            if entry["Manufacturer"] == manufacturer and entry["Model"] == model_name:
                return cls.of_catalogue_entry(name, entry, scale_factor=scale_factor)
        known = ", ".join(f"{entry['Manufacturer']} / {entry['Model']}" for entry in entries)
        raise ValueError(
            f"Air conditioner model {manufacturer}/{model_name} not found in database. The smart devices database holds: {known}."
        )

    @constructor(
        note=(
            "selects the device whose heating capacity at the reference temperature is closest to "
            "CAPACITY_SHARE_FOR_BUILDING_LOAD x load, then scales it to exactly that capacity"
        )
    )
    @classmethod
    def for_building_load(
        cls, name: str, heating_load_in_watt: float, heating_reference_temperature_in_celsius: float
    ) -> "AirConditionerConfig":
        """Return the catalogue unit that fits a share of a building's heating load, scaled to exactly that share.

        The unit is to deliver :attr:`CAPACITY_SHARE_FOR_BUILDING_LOAD` of the load at the reference temperature. The
        catalogue unit whose heating capacity there comes closest is selected, ties going to the one listed first, and its
        capacities are multiplied by what is missing. For example, for a load of 11430 W at -7 °C the unit nearest to
        9144 W is taken and scaled to 9144 W there.

        Args:
            name: Instance name of the air conditioner; its ``ComponentID`` is built from it.
            heating_load_in_watt: The building's design heating load, in W.
            heating_reference_temperature_in_celsius: The outdoor temperature that load is defined at, in °C.
        """
        needed_in_watt = cls.CAPACITY_SHARE_FOR_BUILDING_LOAD * heating_load_in_watt
        entries = utils.load_smart_appliance(cls.CATALOGUE_NAME)
        capacities_in_watt = [
            RatingCurve.value_at(heating_reference_temperature_in_celsius, entry["Outdoor temperature range - heating"], entry["Heating capacity W"])
            for entry in entries
        ]
        selected = min(range(len(entries)), key=lambda index: abs(capacities_in_watt[index] - needed_in_watt))
        return cls.of_catalogue_entry(name, entries[selected], scale_factor=needed_in_watt / capacities_in_watt[selected])

    @classmethod
    def of_catalogue_entry(cls, name: str, entry: Dict[str, Any], *, scale_factor: float) -> "AirConditionerConfig":
        """Return the configuration of one row of the smart-devices catalogue.

        Args:
            name: Instance name of the air conditioner; its ``ComponentID`` is built from it.
            entry: The row, with its outdoor temperatures in °C, capacities in W and efficiencies in W/W.
            scale_factor: Multiplier on every capacity.

        Raises:
            ValueError: If the temperatures, capacities and efficiencies of a direction are not equally many.
        """

        def points(direction: str, efficiency_name: str) -> List[AirConditionerRatingPoint]:
            """Return the rating points of one direction, ``heating`` or ``cooling``, from the row's parallel lists."""
            return [
                AirConditionerRatingPoint(float(temperature), float(scale_factor * capacity), float(efficiency))
                for temperature, capacity, efficiency in zip(
                    entry[f"Outdoor temperature range - {direction}"], entry[f"{direction.capitalize()} capacity W"], entry[efficiency_name], strict=True
                )
            ]

        nominal_cooling_power_of_the_unit_in_watt = RatingCurve.value_at(
            cls.RATING_OUTDOOR_AIR_TEMPERATURE_IN_CELSIUS, entry["Outdoor temperature range - cooling"], entry["Cooling capacity W"]
        )
        split_unit = cls.split_unit_of_size(nominal_cooling_power_of_the_unit_in_watt)
        return cls(
            component_id=ComponentID(name=name),
            cooling_points=points("cooling", "EER W/W"),
            heating_points=points("heating", "COP W/W"),
            minimum_power_share=split_unit.minimum_power_share,
            cooling_efficiency_ratio_at_minimum_power=split_unit.cooling_efficiency_ratio_at_minimum_power,
            heating_efficiency_ratio_at_minimum_power=split_unit.heating_efficiency_ratio_at_minimum_power,
        )


class RatingCurve(NamedTuple):
    """The rating points of one direction as arrays over the outdoor temperature, prepared once because every pass reads them.

    The efficiency also depends on the power: at the minimum power it is that of full power times
    :attr:`efficiency_ratio_at_minimum_power`, and between the two it lies on the straight line. For example, a unit of 3.5 kW
    with a minimum share of 0.37 and a ratio of 1.37 is 1.185 times as efficient at a share of 0.685, halfway between.
    """

    #: The outdoor temperatures of the points in rising order, in °C; empty for a direction without points.
    temperatures_in_celsius: np.ndarray
    capacities_in_watt: np.ndarray
    #: The share of a loss-free Carnot cycle's efficiency the unit reaches at each outdoor temperature at full power, dimensionless.
    quality_grades: np.ndarray
    minimum_power_share: float
    efficiency_ratio_at_minimum_power: float

    @staticmethod
    def value_at(
        outdoor_temperature_in_celsius: float,
        point_temperatures_in_celsius: Union[Sequence[float], np.ndarray],
        point_values: Union[Sequence[float], np.ndarray],
    ) -> float:
        """Return a value stated at some outdoor temperatures, at any other: the straight line between, constant beyond.

        For example, a capacity of 4200 W at 23 °C and 3500 W at 35 °C is 3850 W at 29 °C, 4200 W at 15 °C and 3500 W at 40 °C.
        The capacity and the quality grade of the unit both follow it.

        Args:
            outdoor_temperature_in_celsius: The outdoor temperature asked for, in °C.
            point_temperatures_in_celsius: The temperatures the value is stated at, in °C, in rising order.
            point_values: The values, in the same order, in any unit.

        Returns:
            The value, in the unit of ``point_values``.
        """
        return float(np.interp(outdoor_temperature_in_celsius, point_temperatures_in_celsius, point_values))

    @staticmethod
    def part_load_factor(power_share: float, minimum_power_share: float, efficiency_ratio_at_minimum_power: float) -> float:
        """Return the efficiency at a power share over that at full power, dimensionless.

        A share below the minimum counts as the minimum, because the unit then runs at its minimum power for a part of the time.

        Args:
            power_share: The share of the greatest power, above 0 and at most 1.
            minimum_power_share: The smallest share the unit runs at without stopping.
            efficiency_ratio_at_minimum_power: The efficiency at that share over that at full power.
        """
        if minimum_power_share >= 1.0:
            return 1.0
        below_full_power = (1.0 - max(power_share, minimum_power_share)) / (1.0 - minimum_power_share)
        return 1.0 + (efficiency_ratio_at_minimum_power - 1.0) * below_full_power

    @classmethod
    def through(
        cls,
        points: Sequence[AirConditionerRatingPoint],
        quality_grades: Sequence[float],
        *,
        minimum_power_share: float,
        efficiency_ratio_at_minimum_power: float,
    ) -> "RatingCurve":
        """Return the curve through the points of a direction, with the quality grade of each converted to full power.

        Args:
            points: The cooling or the heating points of a configuration.
            quality_grades: The quality grade of each point at the point's own power share, in the same order.
            minimum_power_share: The smallest share of its full power the unit runs at without stopping.
            efficiency_ratio_at_minimum_power: The efficiency at that share over that at full power.
        """
        return cls(
            np.array([point.outdoor_temperature_in_celsius for point in points]),
            np.array([point.capacity_in_watt for point in points]),
            np.array(
                [
                    grade / cls.part_load_factor(point.power_share, minimum_power_share, efficiency_ratio_at_minimum_power)
                    for point, grade in zip(points, quality_grades, strict=True)
                ]
            ),
            minimum_power_share,
            efficiency_ratio_at_minimum_power,
        )

    def capacity_in_watt_at(self, outdoor_temperature_in_celsius: float) -> float:
        """Return the heat the unit moves at full power at an outdoor temperature, in W; 0 for a direction without points."""
        if not self.temperatures_in_celsius.size:
            return 0.0
        return self.value_at(outdoor_temperature_in_celsius, self.temperatures_in_celsius, self.capacities_in_watt)

    def quality_grade_at(self, outdoor_temperature_in_celsius: float, power_share: float) -> float:
        """Return the quality grade at an outdoor temperature and a power share, dimensionless, for a direction with points.

        It is at most 1, the grade of a loss-free cycle, also where the straight line over the power would lie above it.

        Args:
            outdoor_temperature_in_celsius: The outdoor temperature, in °C.
            power_share: The share of the greatest power the unit runs at, above 0 and at most 1.
        """
        at_full_power = self.value_at(outdoor_temperature_in_celsius, self.temperatures_in_celsius, self.quality_grades)
        return min(1.0, at_full_power * self.part_load_factor(power_share, self.minimum_power_share, self.efficiency_ratio_at_minimum_power))


class AirConditioner(cp.PhysicsComponent):
    """A split air conditioner that cools or heats the room air at the power its controller asks for.

    The controller sends a signed power share, positive for heating and negative for cooling, and the part of the step the
    unit runs at it. The heat is the capacity at the current outdoor temperature times both; the electricity is the heat
    divided by the efficiency of a Carnot cycle between the two air temperatures of the pass
    (:class:`AirConditionerConfig`). For example, a unit of 2000 W asked for a share of -0.65 for the whole step takes 1300 W
    from the room and, at an efficiency of 4, draws 325 W. The efficiency rises as the power share falls (:class:`RatingCurve`).

    The unit remembers nothing and calculates in every pass, a forced one included. It publishes its greatest cooling and
    heating power at the current outdoor temperature and its minimum power share, all of which its controller reads.

    Its energy ports: it consumes electricity (``ElectricalPowerConsumption``). While it heats it takes heat from the outside
    air (``HeatFromAmbientInWatt``) and delivers the sum as space heating (``HeatDeliveredInWatt``); while it cools it draws
    heat from the building (``HeatDrawnForCoolingInWatt``) and rejects that heat plus its electricity to the outside air
    (``HeatToAmbientInWatt``). Both directions of the building heat are non-negative outputs, which the building reads with an
    input each; the signed ``ThermalPowerDelivered`` carries no port.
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
    GreatestCoolingPowerInWatt: ClassVar[str] = "GreatestCoolingPowerInWatt"
    GreatestHeatingPowerInWatt: ClassVar[str] = "GreatestHeatingPowerInWatt"
    MinimumPowerShare: ClassVar[str] = "MinimumPowerShare"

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
            config.cooling_points,
            config.cooling_quality_grades(),
            minimum_power_share=concrete(config.minimum_power_share),
            efficiency_ratio_at_minimum_power=concrete(config.cooling_efficiency_ratio_at_minimum_power),
        )
        self.heating_curve = RatingCurve.through(
            config.heating_points,
            config.heating_quality_grades(),
            minimum_power_share=concrete(config.minimum_power_share),
            efficiency_ratio_at_minimum_power=concrete(config.heating_efficiency_ratio_at_minimum_power),
        )
        #: Whether the run has logged that the minimum refrigerant lift took effect; the warning comes once per run.
        self.minimal_refrigerant_lift_warning_logged: bool = False

        self.t_out_channel = self.add_input(
            self.component_name, self.OutdoorAirTemperature, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.indoor_air_temperature_channel = self.add_input(
            self.component_name, self.TemperatureIndoorAir, LoadTypes.TEMPERATURE, Units.CELSIUS, True
        )
        self.modulating_power_signal_channel = self.add_input(
            self.component_name, self.ModulatingPowerSignal, LoadTypes.ANY, Units.PERCENT, True
        )

        self.thermal_power_generation_channel = self.add_output(
            self.component_name,
            self.ThermalPowerDelivered,
            LoadTypes.HEATING,
            Units.WATT,
            output_description="Delivered thermal power",
        )
        # The two directions of the signed heat above, each >= 0, which the building reads through its input ports:
        # a port books one direction only.
        self.heat_delivered_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatDeliveredInWatt,
            LoadTypes.HEATING,
            Units.WATT,
            output_description=(
                f"Heat the device delivers to the building while it heats, in W, >= 0: {self.ThermalPowerDelivered} "
                "in a step in which it is positive, else 0."
            ),
            energy_port=EnergyPort(EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )
        self.heat_drawn_for_cooling_channel: cp.ComponentOutput = self.add_output(
            self.component_name,
            self.HeatDrawnForCoolingInWatt,
            LoadTypes.COOLING,
            Units.WATT,
            output_description=(
                f"Heat the device takes out of the building while it cools, in W, >= 0: minus {self.ThermalPowerDelivered} "
                "in a step in which that is negative, else 0. The building books it as the cooling it gives the device."
            ),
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
            output_description="Efficiency of the step: heat taken from the room, or delivered to it, over the electricity; 0 when off."
        )

        self.greatest_cooling_power_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.GreatestCoolingPowerInWatt, LoadTypes.COOLING, Units.WATT,
            output_description="Heat the device can take from the room at full power at the current outdoor temperature, in W.",
        )
        self.greatest_heating_power_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.GreatestHeatingPowerInWatt, LoadTypes.HEATING, Units.WATT,
            output_description=(
                "Heat the device can deliver to the room at full power at the current outdoor temperature, in W; 0 for a device "
                "that only cools."
            ),
        )
        self.minimum_power_share_channel: cp.ComponentOutput = self.add_output(
            self.component_name, self.MinimumPowerShare, LoadTypes.ANY, Units.FRACTION,
            output_description="The smallest share of its greatest power at which the device runs without stopping.",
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
        """Do nothing: the unit has no memory."""

    def i_restore_state(self) -> None:
        """Do nothing: the unit has no memory."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Do nothing: the energy balance checks the unit's ports."""

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Publish the heat and the electricity of the pass, and the limits the controller decides within.

        Args:
            timestep: The step.
            stsv: The values of the pass.
            force_convergence: Not read: the unit is physics and calculates in a forced pass as in any other.

        Raises:
            ValueError: If the controller asks for more than the unit's full power, or for a ratio outside [0, 1].
        """
        outdoor_in_celsius = stsv.get_input_value(self.t_out_channel)
        indoor_in_celsius = stsv.get_input_value(self.indoor_air_temperature_channel)
        signal = stsv.get_input_value(self.modulating_power_signal_channel)
        PartLoadRule.validated_ratio(abs(signal), self.modulating_power_signal_channel.fullname)
        ratio = self.part_load_command.requested_ratio(stsv)
        greatest_cooling_power_in_watt = self.cooling_curve.capacity_in_watt_at(outdoor_in_celsius)
        greatest_heating_power_in_watt = self.heating_curve.capacity_in_watt_at(outdoor_in_celsius)

        greatest_power_in_watt = greatest_heating_power_in_watt if signal > 0.0 else greatest_cooling_power_in_watt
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
        stsv.set_output_value(self.greatest_cooling_power_channel, greatest_cooling_power_in_watt)
        stsv.set_output_value(self.greatest_heating_power_channel, greatest_heating_power_in_watt)
        stsv.set_output_value(self.minimum_power_share_channel, concrete(self.config.minimum_power_share))
        self.part_load_command.publish_actual_ratio(stsv, ratio if heat_in_watt != 0.0 else 0.0)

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
    """Configuration of the air conditioner's controller: a hysteresis band, a ramp and two cycling times.

    The set temperatures belong to the room thermostat (:class:`hisim.components.room_thermostat.RoomThermostat`). A cooling
    unit starts above the effective cooling set temperature and stops :attr:`hysteresis_in_kelvin` below it; a heating unit
    starts below the effective heating set temperature and stops as far above it. With a band of 20 to 24 °C and a hysteresis
    of 1 K, cooling stops at 23 °C and heating at 21 °C.

    The unit starts and stops like this, ramps and keeps the two times in steps of up to
    :attr:`hisim.simulationparameters.SimulationParameters.part_load_above_seconds`. A longer step is about as long as the
    times are: it ignores them and the ramp, and lands the air where the starts and stops hold it on average
    (:meth:`AirConditionerController.part_load_signal_and_ratio`). The named default is :meth:`preset_standard`::

        AirConditionerControllerConfig.preset_standard("AirConditionerController")
    """

    MAIN_CLASS = "hisim.components.air_conditioner.AirConditionerController"

    component_id: ComponentID
    #: Shortest time the unit runs once it has started, in seconds; 0 means no minimum.
    minimum_runtime_s: float = field(default=1800.0, metadata={"unit": Units.SECONDS})
    #: Shortest time the unit rests once it has stopped, in seconds; 0 means no minimum.
    minimum_idle_time_s: float = field(default=900.0, metadata={"unit": Units.SECONDS})
    #: How far beyond the set temperature the air must get before a running unit stops, in K. In a heated house whose occupants
    #: open windows it may not exceed the 1 K above the set temperature they air down to, or the unit heats against them.
    hysteresis_in_kelvin: float = field(default=1.0, metadata={"unit": Units.KELVIN})
    #: The time in which the power share rises from 0 to 1 while the air stays one kelvin on the wrong side of the set
    #: temperature, in seconds. Two kelvin ramp twice as fast; on the right side the share falls the same way.
    ramp_time_to_full_power_at_one_kelvin_s: float = field(default=1800.0, metadata={"unit": Units.SECONDS})

    def __post_init__(self) -> None:
        """Refuse a value the control law has no meaning for.

        Raises:
            ValueError: If the hysteresis or the ramp time is not finite and positive, or a minimum time is not finite or
                negative.
        """
        for name in ("hysteresis_in_kelvin", "ramp_time_to_full_power_at_one_kelvin_s"):
            if not math.isfinite(getattr(self, name)) or getattr(self, name) <= 0.0:
                raise ValueError(f"The air conditioner's controller needs a finite {name} above 0, not {getattr(self, name)!r}.")
        for name in ("minimum_runtime_s", "minimum_idle_time_s"):
            if not math.isfinite(getattr(self, name)) or getattr(self, name) < 0.0:
                raise ValueError(f"The air conditioner's controller needs a finite {name} of at least 0 s, not {getattr(self, name)!r}.")

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "AirConditionerControllerConfig":
        """Return the fleet's controller: 1 K of hysteresis, 30 minutes of ramp per kelvin and of running, 15 of rest.

        Args:
            name: Instance name of the controller in the simulation.
        """
        return cls(component_id=ComponentID(name=name))


class AirConditionerControllerMode(str, Enum):
    """What the controller asks of the air conditioner: heat, cool or stay off."""

    HEATING = "heating"
    COOLING = "cooling"
    OFF = "off"


class RoomReaction(NamedTuple):
    """What the controller has learned about the room by trying: how far a watt of the unit moves the air within one step.

    Each pass reads the heat the unit gave in the pass before and the air temperature this led to. Two such pairs of one step
    tell how far a watt moves the air. For example, 26.0 °C with the unit off and 25.2 °C while it takes 1000 W from the room
    make 0.0008 K/W. The value is kept for the next step, whose first passes start from it.
    """

    #: How far one watt given to the room warms the air within a step, in K/W; a watt taken from it cools the air as far.
    warming_in_kelvin_per_watt: float
    #: The step the last pass belongs to.
    timestep: int
    #: The air temperature the last pass read, in °C, and the heat the unit gave to the room for it, in W, negative while it
    #: cooled; ``None`` in the first pass of a step, which reads the values of the step before.
    air_and_heat: Optional[Tuple[float, float]]

    def seen(self, *, timestep: int, air_in_celsius: float, heat_in_watt: float, least_difference_in_watt: float) -> "RoomReaction":
        """Return what is known once a pass has read the air temperature and the heat that led to it.

        Args:
            timestep: The step of the pass.
            air_in_celsius: The air temperature the pass reads, in °C.
            heat_in_watt: The heat the unit gave to the room for it, in W, negative while it cooled.
            least_difference_in_watt: How far the heat of two passes must differ to learn from them, in W. Below it the other
                changes from pass to pass decide the temperature.
        """
        if timestep != self.timestep:
            return self._replace(timestep=timestep, air_and_heat=None)
        warming_in_kelvin_per_watt = self.warming_in_kelvin_per_watt
        if self.air_and_heat is not None:
            air_before_in_celsius, heat_before_in_watt = self.air_and_heat
            difference_in_watt = heat_in_watt - heat_before_in_watt
            if abs(difference_in_watt) > least_difference_in_watt:
                learned_in_kelvin_per_watt = (air_in_celsius - air_before_in_celsius) / difference_in_watt
                if learned_in_kelvin_per_watt > 0.0:  # a room that warms while it is cooled was moved by something else
                    warming_in_kelvin_per_watt = learned_in_kelvin_per_watt
        return self._replace(warming_in_kelvin_per_watt=warming_in_kelvin_per_watt, air_and_heat=(air_in_celsius, heat_in_watt))


class AirConditionerControllerState(NamedTuple):
    """Everything the controller remembers from one time step to the next, and everything it publishes."""

    #: Whether the unit heats, cools or is off.
    mode: AirConditionerControllerMode
    #: The share of its greatest power the unit runs at, from its minimum share to 1; 0 when off.
    power_share: float
    #: The part of the step the unit runs at that share, from 0 to 1; 1 in steps short enough for the ramp, 0 when off.
    part_load_ratio: float
    #: The time from the start of the step in which the mode last changed to the end of this one, in seconds.
    seconds_since_change: float
    #: What the passes have taught about the room.
    room: RoomReaction


class AirConditionerController(ExplicitStateController[AirConditionerControllerState], cp.L1ControllerComponent):
    """Holds the room air at its heating or cooling set temperature with an air conditioner.

    The controller decides on the room of the current step. All it sees of the room is the air temperature. The passes of a
    step show it what the power of the pass before led to, and from that it learns how far the unit moves the air
    (:class:`RoomReaction`). It then works with the air the step would end with if the unit did nothing: 25.2 °C with the unit
    at half of a power that takes 1.6 K off are 26.0 °C without it. That temperature is the same whether or not the unit runs
    in the pass, so the passes of a step agree on one result.

    The unit cools only outside the heating season and heats only inside it, at every step length, so a unit that cools when
    the season starts stops cooling at once. In a short step it then rests for its idle time before it heats; a long step has
    no idle time and heats at once if the room needs it.

    Both directions follow the same two rules, stated in the *excess*, how far the air without the unit lies on the wrong side
    of the set temperature:

    * in steps of up to ``part_load_above_seconds`` the unit runs like a real one, with a minimum power, a ramp, a minimum run
      time and a minimum idle time (:meth:`next_power_share`);
    * in longer steps, which are about as long as those times, it runs the share of the step that brings the air to where the
      short steps hold it on average (:meth:`part_load_signal_and_ratio`).

    For example, with 24 °C as the cooling set temperature, 26.6 °C without the unit and a full power that takes 1.66 K off,
    the excess is 2.6 K and a long step runs at full power.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    TemperatureIndoorAir: ClassVar[str] = "TemperatureIndoorAir"
    #: The heat the unit gives to the room, in W, negative while it cools.
    ThermalPowerDelivered: ClassVar[str] = "ThermalPowerDelivered"
    GreatestCoolingPowerInWatt: ClassVar[str] = "GreatestCoolingPowerInWatt"
    GreatestHeatingPowerInWatt: ClassVar[str] = "GreatestHeatingPowerInWatt"
    MinimumPowerShare: ClassVar[str] = "MinimumPowerShare"
    EffectiveSetHeatingTemperatureInCelsius: ClassVar[str] = "EffectiveSetHeatingTemperatureInCelsius"
    EffectiveSetCoolingTemperatureInCelsius: ClassVar[str] = "EffectiveSetCoolingTemperatureInCelsius"
    #: 1 on a day of the heating season, 0 otherwise, as the heating curve publishes it.
    HeatingSeason: ClassVar[str] = "HeatingSeason"

    #: How far a watt warms the air within a step before the controller has learned it. Any value above 0 does: the passes of the
    #: first step in which the unit runs correct it.
    FIRST_GUESS_IN_KELVIN_PER_WATT: ClassVar[float] = 0.0005
    #: How close to the hysteresis the air counts as having reached it, in K; it only covers rounding.
    AIR_TOLERANCE_IN_KELVIN: ClassVar[float] = 1e-6
    #: The least difference of the heat of two passes to learn from, as a part of the greatest power.
    LEAST_DIFFERENCE_OF_POWER: ClassVar[float] = 0.002

    # Outputs
    ModulatingPowerSignal: ClassVar[str] = "ModulatingPowerSignal"
    RequestedPartLoadRatio: ClassVar[str] = "RequestedPartLoadRatio"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: AirConditionerControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initialize the controller with a unit that is off and has rested long enough to start."""
        self.my_simulation_parameters = my_simulation_parameters
        self.config: AirConditionerControllerConfig = config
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
        self.thermal_power_delivered_channel = self.add_input(
            self.component_name, self.ThermalPowerDelivered, LoadTypes.HEATING, Units.WATT, True
        )
        self.greatest_cooling_power_channel = self.add_input(
            self.component_name, self.GreatestCoolingPowerInWatt, LoadTypes.COOLING, Units.WATT, True
        )
        self.greatest_heating_power_channel = self.add_input(
            self.component_name, self.GreatestHeatingPowerInWatt, LoadTypes.HEATING, Units.WATT, True
        )
        self.minimum_power_share_channel = self.add_input(
            self.component_name, self.MinimumPowerShare, LoadTypes.ANY, Units.FRACTION, True
        )
        self.heating_season_channel = self.add_input(
            self.component_name, self.HeatingSeason, LoadTypes.ANY, Units.BINARY, True
        )
        self.operation_modulating_signal_channel = self.add_output(
            self.component_name, self.ModulatingPowerSignal, LoadTypes.ANY, Units.PERCENT,
            output_description=(
                "The share of its greatest power the air conditioner runs at, from -1 to 1: positive while it heats, negative "
                "while it cools, 0 when off."
            ),
        )
        self.requested_part_load_ratio_channel = self.add_output(
            self.component_name, self.RequestedPartLoadRatio, LoadTypes.ANY, Units.FRACTION,
            output_description="The part of the step the air conditioner is to run at that share, from 0 to 1; 0 when off.",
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
        """Return the connections of the unit's heat, its greatest powers and its minimum power share."""
        return [
            cp.ComponentConnection(name, "AirConditioner", name)
            for name in (cls.ThermalPowerDelivered, cls.GreatestCoolingPowerInWatt, cls.GreatestHeatingPowerInWatt, cls.MinimumPowerShare)
        ]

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
        excess_without_unit_in_kelvin: float,
        full_power_effect_in_kelvin: float,
        minimum_power_share: float,
        power_share_before: float,
        seconds_since_change: float,
        minimum_runtime_in_seconds: float,
        minimum_idle_time_in_seconds: float,
        hysteresis_in_kelvin: float,
        share_change_per_kelvin: float,
    ) -> float:
        """Return the power share of a step in which the unit runs like a real one, 0 when it is off.

        * A unit that is off starts at its minimum share once it has rested long enough and the air without it would end the
          step on the wrong side of the set temperature.
        * A running unit stops once it has run long enough, is down at its minimum share and would even there take the air
          to the hysteresis or beyond it. Reaching it is enough, because occupants who open the windows of a heated room can
          hold its air at just that temperature.
        * Any other running unit ramps: the share changes by ``share_change_per_kelvin`` for each kelvin by which the air
          misses the set temperature at the *end* of the step. That air follows from the share itself, excess minus share
          times full-power effect, so the ramp is solved for the share, which keeps it stable at any step length.

        For example, with an excess of 1 K, an effect of 1.66 K, a share of 0.65 before and a change of 1/30 per kelvin, the
        share becomes (0.65 + 1/30) / (1 + 1.66/30) = 0.6475, and with a minimum of 0.65 it stays at 0.65.

        Args:
            excess_without_unit_in_kelvin: How far the air would end the step on the wrong side of the set temperature without
                the unit, in K: above it for a cooling unit, below it for a heating one. Negative on the right side.
            full_power_effect_in_kelvin: How far the unit moves the air at full power within the step, in K.
            minimum_power_share: The smallest share the unit runs at.
            power_share_before: The share of the step before; 0 when the unit was off.
            seconds_since_change: The time since the unit last started or stopped, in seconds.
            minimum_runtime_in_seconds: The shortest time the unit runs.
            minimum_idle_time_in_seconds: The shortest time the unit rests.
            hysteresis_in_kelvin: How far beyond the set temperature a running unit stops, in K.
            share_change_per_kelvin: The step length over the ramp time, the change of the share per kelvin.

        Returns:
            The share, 0 or from the minimum share to 1.
        """
        if power_share_before <= 0.0:
            may_start = seconds_since_change >= minimum_idle_time_in_seconds and excess_without_unit_in_kelvin > 0.0
            return minimum_power_share if may_start else 0.0
        if (
            seconds_since_change >= minimum_runtime_in_seconds
            and power_share_before <= minimum_power_share
            and excess_without_unit_in_kelvin - minimum_power_share * full_power_effect_in_kelvin
            <= AirConditionerController.AIR_TOLERANCE_IN_KELVIN - hysteresis_in_kelvin
        ):
            return 0.0
        share = (power_share_before + share_change_per_kelvin * excess_without_unit_in_kelvin) / (
            1.0 + share_change_per_kelvin * full_power_effect_in_kelvin
        )
        # the share comes first in both, so one that is not a number stays visible instead of becoming a limit
        return min(max(share, minimum_power_share), 1.0)

    @staticmethod
    def part_load_signal_and_ratio(
        *,
        excess_without_unit_in_kelvin: float,
        full_power_effect_in_kelvin: float,
        minimum_power_share: float,
        hysteresis_in_kelvin: float,
    ) -> Tuple[float, float]:
        """Return the power share and the part of the step in which a unit in a long step runs at it; (0, 0) when it is off.

        The step ends where the short steps (:meth:`next_power_share`) hold the air on average, and that depends on whether
        the unit modulates or cycles:

        * If the share that ends the step at the set temperature is at least the minimum share, the unit modulates and holds
          the set temperature.
        * Below it the unit cycles at its minimum share. The air swings between the set temperature, where the unit starts, and
          the point where it stops: the hysteresis beyond the set temperature, or further if the minimum power alone takes the
          room further, because the unit has to run for its minimum time. The step ends in the middle of that swing, or short of
          it if the minimum share for the whole step does not reach it.

        For example, with a hysteresis of 1 K, 1.66 K at full power and a minimum share of 0.35, an excess of 0.83 K gives a
        share of 0.5 and the air ends at the set temperature. An excess of -0.2 K asks for (-0.2 + 0.5) / 1.66 = 0.18 of full
        power, so the unit runs at 0.35 for half of the step.

        Args:
            excess_without_unit_in_kelvin: How far the air would end the step on the wrong side of the set temperature without
                the unit, in K; negative on the right side.
            full_power_effect_in_kelvin: How far the unit moves the air at full power within the step, in K, above 0.
            minimum_power_share: The smallest share the unit runs at.
            hysteresis_in_kelvin: How far beyond the set temperature a running unit stops, in K.
        """
        swing_in_kelvin = max(hysteresis_in_kelvin, minimum_power_share * full_power_effect_in_kelvin)
        modulating_share = excess_without_unit_in_kelvin / full_power_effect_in_kelvin
        cycling_share = (excess_without_unit_in_kelvin + 0.5 * swing_in_kelvin) / full_power_effect_in_kelvin
        landing_share = max(modulating_share, min(minimum_power_share, cycling_share))
        if landing_share <= 0.0:
            return 0.0, 0.0
        return StartOfStepPartLoadRule.signal_and_ratio(landing_signal_step=landing_share, minimal_signal=minimum_power_share)

    def initial_state(self) -> AirConditionerControllerState:
        """Return a unit that is off and has rested long enough to start."""
        return AirConditionerControllerState(
            AirConditionerControllerMode.OFF, 0.0, 0.0, math.inf, RoomReaction(self.FIRST_GUESS_IN_KELVIN_PER_WATT, -1, None)
        )

    def decide(
        self, *, timestep: int, stsv: cp.SingleTimeStepValues, state: AirConditionerControllerState
    ) -> AirConditionerControllerState:
        """Return the mode, the power share and the part of the step for the room of this pass.

        The first pass of a step reads the air of the step before. Its decision is a guess that the next passes correct.

        Args:
            timestep: The step.
            stsv: The values of the pass.
            state: The state at the end of the step before.
        """
        air_in_celsius = stsv.get_input_value(self.indoor_air_temperature_channel)
        greatest_heating_power_in_watt = stsv.get_input_value(self.greatest_heating_power_channel)
        greatest_cooling_power_in_watt = stsv.get_input_value(self.greatest_cooling_power_channel)
        heat_in_watt = stsv.get_input_value(self.thermal_power_delivered_channel)
        room = self.state_of_last_free_pass.room.seen(
            timestep=timestep,
            air_in_celsius=air_in_celsius,
            heat_in_watt=heat_in_watt,
            least_difference_in_watt=self.LEAST_DIFFERENCE_OF_POWER * max(greatest_heating_power_in_watt, greatest_cooling_power_in_watt),
        )
        air_without_unit_in_celsius = air_in_celsius - heat_in_watt * room.warming_in_kelvin_per_watt
        if stsv.get_input_value(self.heating_season_channel) > 0.5:
            mode = AirConditionerControllerMode.HEATING
            excess_in_kelvin = stsv.get_input_value(self.effective_set_heating_temperature_channel) - air_without_unit_in_celsius
            greatest_power_in_watt = greatest_heating_power_in_watt
        else:
            mode = AirConditionerControllerMode.COOLING
            excess_in_kelvin = air_without_unit_in_celsius - stsv.get_input_value(self.effective_set_cooling_temperature_channel)
            greatest_power_in_watt = greatest_cooling_power_in_watt
        full_power_effect_in_kelvin = greatest_power_in_watt * room.warming_in_kelvin_per_watt
        minimum_power_share = stsv.get_input_value(self.minimum_power_share_channel)

        share, ratio = 0.0, 0.0
        # No power: the unit does not work in this direction, or no pass of the run has told its power yet.
        if greatest_power_in_watt != 0.0:
            if self.my_simulation_parameters.runs_part_load():
                share, ratio = self.part_load_signal_and_ratio(
                    excess_without_unit_in_kelvin=excess_in_kelvin,
                    full_power_effect_in_kelvin=full_power_effect_in_kelvin,
                    minimum_power_share=minimum_power_share,
                    hysteresis_in_kelvin=self.config.hysteresis_in_kelvin,
                )
            elif state.mode in (mode, AirConditionerControllerMode.OFF):
                share = self.next_power_share(
                    excess_without_unit_in_kelvin=excess_in_kelvin,
                    full_power_effect_in_kelvin=full_power_effect_in_kelvin,
                    minimum_power_share=minimum_power_share,
                    power_share_before=state.power_share,
                    seconds_since_change=state.seconds_since_change,
                    minimum_runtime_in_seconds=self.config.minimum_runtime_s,
                    minimum_idle_time_in_seconds=self.config.minimum_idle_time_s,
                    hysteresis_in_kelvin=self.config.hysteresis_in_kelvin,
                    share_change_per_kelvin=(
                        self.my_simulation_parameters.seconds_per_timestep / self.config.ramp_time_to_full_power_at_one_kelvin_s
                    ),
                )
                ratio = 1.0 if share > 0.0 else 0.0
        if share <= 0.0:
            mode = AirConditionerControllerMode.OFF
        seconds_before_step = state.seconds_since_change if mode == state.mode else 0.0
        return AirConditionerControllerState(
            mode=mode,
            power_share=share,
            part_load_ratio=ratio,
            seconds_since_change=seconds_before_step + self.my_simulation_parameters.seconds_per_timestep,
            room=room,
        )

    def publish(self, *, stsv: cp.SingleTimeStepValues, state: AirConditionerControllerState) -> None:
        """Write the signed power share and the part of the step of a state.

        Args:
            stsv: The values of the pass.
            state: The state whose outputs are written.
        """
        stsv.set_output_value(self.operation_modulating_signal_channel, self.signed_power_share(state))
        stsv.set_output_value(self.requested_part_load_ratio_channel, state.part_load_ratio)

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
