"""What a data sheet states about an air conditioner, and the capacity and the efficiency between the stated points."""

from dataclasses import dataclass
from typing import ClassVar, NamedTuple, Sequence, Tuple, Union

import numpy as np


@dataclass
class AirConditionerRatingPoint:
    """What a unit delivers at one outdoor temperature, as a data sheet states it.

    For example, a unit rated at 3.5 kW of cooling with an efficiency of 3.27 at 35 °C is
    ``AirConditionerRatingPoint(35.0, 3500.0, 3.27)``. A data sheet for the EU states part load at the other temperatures: a unit
    that cools with up to 2.5 kW, and with 1.1 kW, a share of 0.44, at an efficiency of 12.7 at 25 °C, is
    ``AirConditionerRatingPoint(25.0, 2500.0, 12.7, 0.44)``.
    """

    #: Outdoor dry-bulb temperature of the measurement, in °C.
    outdoor_temperature_in_celsius: float
    #: The heat the unit takes from the room while cooling, or delivers to it while heating, at full power, in W.
    capacity_in_watt: float
    #: The heat at :attr:`power_share` divided by the electrical power there, dimensionless: the EER of a cooling, the COP of a
    #: heating point.
    efficiency: float
    #: The share of the capacity at which the efficiency was measured, above 0 and at most 1.
    power_share: float = 1.0


class TypicalValue(NamedTuple):
    """What the data sheets of one size class state about a quantity, dimensionless."""

    median: float
    lowest: float
    highest: float
    #: How many makers' data sheets state the quantity.
    number_of_makers: int


class TypicalSplitUnits:
    """What is usual among wall split units, for a unit whose own data sheet does not state it.

    The values are the medians of ``hisim/inputs/split_unit_data_sheets.csv``, which holds one unit of each maker per size class with
    its source; ``tests/test_split_unit_data_sheets.py`` fails when the two differ. LG and Mitsubishi Electric, and Mitsubishi Heavy
    Industries for 7.1 kW, state no electrical power at the smallest power, so fewer makers stand behind the two ratios of efficiencies.

    A median of so few units gives the order of size of a usual one and says little about a particular one: a unit's efficiency at full
    power lies up to 22 % beside the median of its class, and its ratio of efficiencies between half and twice of it. The makers count
    alike, however much they sell. No multi-split and no VRF system is among them.
    """

    #: The nominal cooling powers of the size classes, in W. Each table below has one value per class.
    SIZES_IN_WATT: ClassVar[Tuple[float, ...]] = (2500.0, 3500.0, 5000.0, 7100.0)
    NUMBER_OF_UNITS: ClassVar[int] = 32
    NUMBER_OF_MAKERS: ClassVar[int] = 8
    #: Whose medians the values are, for reports.
    SOURCE: ClassVar[str] = f"{NUMBER_OF_UNITS} split units of {NUMBER_OF_MAKERS} makers"

    #: The smallest power at which the compressor runs without stopping, over the nominal power.
    MINIMUM_COOLING_POWER_SHARE: ClassVar[Tuple[TypicalValue, ...]] = (
        TypicalValue(0.360, 0.340, 0.520, 8),
        TypicalValue(0.261, 0.243, 0.371, 8),
        TypicalValue(0.250, 0.173, 0.340, 8),
        TypicalValue(0.229, 0.127, 0.324, 8),
    )
    MINIMUM_HEATING_POWER_SHARE: ClassVar[Tuple[TypicalValue, ...]] = (
        TypicalValue(0.281, 0.235, 0.433, 8),
        TypicalValue(0.232, 0.200, 0.325, 8),
        TypicalValue(0.200, 0.143, 0.283, 8),
        TypicalValue(0.187, 0.113, 0.280, 8),
    )
    #: Heat over electrical power at nominal power, at 35 °C outdoors for cooling and 7 °C for heating.
    COOLING_EFFICIENCY: ClassVar[Tuple[TypicalValue, ...]] = (
        TypicalValue(4.099, 3.571, 4.808, 8),
        TypicalValue(3.694, 2.869, 4.070, 8),
        TypicalValue(3.572, 3.201, 3.741, 8),
        TypicalValue(3.303, 2.640, 3.679, 8),
    )
    HEATING_EFFICIENCY: ClassVar[Tuple[TypicalValue, ...]] = (
        TypicalValue(4.424, 3.810, 4.789, 8),
        TypicalValue(4.069, 3.723, 4.348, 8),
        TypicalValue(3.746, 3.529, 4.038, 8),
        TypicalValue(3.532, 3.149, 4.188, 8),
    )
    #: The efficiency at the smallest over that at the nominal power, at the same outdoor temperature.
    COOLING_EFFICIENCY_RATIO_AT_MINIMUM_POWER: ClassVar[Tuple[TypicalValue, ...]] = (
        TypicalValue(1.059, 0.737, 1.200, 6),
        TypicalValue(1.187, 0.870, 1.494, 6),
        TypicalValue(1.300, 0.974, 2.673, 6),
        TypicalValue(1.400, 0.713, 1.940, 5),
    )
    HEATING_EFFICIENCY_RATIO_AT_MINIMUM_POWER: ClassVar[Tuple[TypicalValue, ...]] = (
        TypicalValue(1.111, 0.797, 1.230, 6),
        TypicalValue(1.111, 0.864, 1.286, 6),
        TypicalValue(1.265, 0.716, 2.476, 6),
        TypicalValue(1.411, 0.669, 1.722, 5),
    )
    #: How many of the makers stand behind the two ratios above, the fewest and the most of a size class.
    MAKERS_BEHIND_THE_RATIOS: ClassVar[Tuple[int, int]] = (
        min(value.number_of_makers for value in (*COOLING_EFFICIENCY_RATIO_AT_MINIMUM_POWER, *HEATING_EFFICIENCY_RATIO_AT_MINIMUM_POWER)),
        max(value.number_of_makers for value in (*COOLING_EFFICIENCY_RATIO_AT_MINIMUM_POWER, *HEATING_EFFICIENCY_RATIO_AT_MINIMUM_POWER)),
    )
    #: The nominal heating over the nominal cooling power.
    HEATING_OVER_COOLING_POWER: ClassVar[Tuple[TypicalValue, ...]] = (
        TypicalValue(1.280, 1.120, 1.360, 8),
        TypicalValue(1.143, 1.000, 1.200, 8),
        TypicalValue(1.180, 1.160, 1.212, 8),
        TypicalValue(1.137, 1.127, 1.211, 8),
    )

    @classmethod
    def at(cls, values: Sequence[TypicalValue], nominal_cooling_power_in_watt: float) -> float:
        """Return the median for a unit of any size: on the straight line between two size classes, that of the outer class beyond them.

        For example, the smallest cooling share is 0.261 at 3.5 kW, 0.250 at 5 kW and 0.2555 at 4.25 kW; it is 0.360 for a unit of 2 kW,
        like at 2.5 kW, and 0.229 for one of 12 kW, like at 7.1 kW.

        Args:
            values: One of the tables of this class.
            nominal_cooling_power_in_watt: The nominal cooling power of the simulated unit, in W. Several small units simulated as one
                have the larger smallest share of a small unit, which their configuration has to state.
        """
        return float(np.interp(nominal_cooling_power_in_watt, cls.SIZES_IN_WATT, [value.median for value in values]))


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
