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


class SplitUnitSizes:
    """The sizes of a common split unit, from which a unit takes what its own data sheet does not state."""

    #: The six sizes of Daikin's FTXP-N + RXP-N split units, "Product flyer" ECPEN23-046 (01/2023),
    #: https://www.daikin.eu/content/dam/document-library/catalogues/ac/split/FTXP-N,%20RXP-N_Product%20flyer_ECPEN23-046_English.pdf
    ALL: ClassVar[Tuple[SplitUnitSize, ...]] = (
        SplitUnitSize(2000.0, 1300.0, 530.0, 310.0, 2500.0, 1300.0, 520.0, 250.0),
        SplitUnitSize(2500.0, 1300.0, 660.0, 310.0, 3000.0, 1300.0, 690.0, 250.0),
        SplitUnitSize(3500.0, 1300.0, 1070.0, 290.0, 4000.0, 1300.0, 990.0, 290.0),
        SplitUnitSize(5000.0, 1700.0, 1385.0, 320.0, 6000.0, 1700.0, 1579.0, 440.0),
        SplitUnitSize(6000.0, 1700.0, 1824.0, 332.0, 7000.0, 1700.0, 1928.0, 456.0),
        SplitUnitSize(7100.0, 2300.0, 2689.0, 449.0, 8200.0, 2300.0, 2571.0, 617.0),
    )

    @classmethod
    def nearest_to(cls, nominal_cooling_power_in_watt: float) -> SplitUnitSize:
        """Return the common split unit of the nearest size, for a unit whose own smallest power is not known.

        For example, a 3.4 kW unit takes that of the 3.5 kW size and one of 12 kW that of the largest size, 7.1 kW. Several units
        simulated as one all run at the same share, so the caller passes the size of the largest single unit, not their sum.
        Between two sizes equally near, the smaller one counts.

        Args:
            nominal_cooling_power_in_watt: The nominal cooling power of one unit, in W.
        """
        return min(cls.ALL, key=lambda size: abs(size.nominal_cooling_power_in_watt - nominal_cooling_power_in_watt))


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
