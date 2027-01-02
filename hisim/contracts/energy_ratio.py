"""The energy efficiency of a device over a period: what it delivers over what it takes, never a mean of the steps.

A device publishes the efficiency of each step, such as its COP, and 0 while it stands still. A mean of these values over
a month counts the idle steps as 0 and a step with little heat as much as one with much. A component therefore says from
which of its powers the ratio is formed (:meth:`hisim.component.Component.energy_ratios`), and the monthly result table
divides their sums.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

import pandas as pd


@enum.unique
class EnergyRatioName(str, enum.Enum):
    """What a ratio is the efficiency of; the value is its name in the header of its column in the monthly result table."""

    #: Heat for the rooms over the electricity for it.
    SPACE_HEATING = "PerformanceFactorSpaceHeating"
    #: Heat for the hot water over the electricity for it.
    HOT_WATER = "PerformanceFactorHotWater"
    #: Heat taken out of the rooms over the electricity for it.
    COOLING = "PerformanceFactorCooling"
    #: Energy a converter delivers over the energy it takes, a fuel by its lower heating value.
    CONVERSION = "ConversionEfficiency"


@dataclass(frozen=True)
class EnergyRatio:
    """The two powers a ratio is formed from, step by step.

    Attributes:
        delivered_power_in_watt: What the device delivers, indexed by time.
        used_power_in_watt: What it takes for it, with the same index.
    """

    delivered_power_in_watt: pd.Series
    used_power_in_watt: pd.Series

    def by_month(self) -> pd.Series:
        """Return the delivered over the used energy of each month, NaN for a month without an efficiency.

        Example: a heat pump that delivers 4000 W for 1000 W in one step of a month and 1000 W for 500 W in another, and
        stands still in all others, has 5000 / 1500 = 3.33. A month in which a device only stands by has 0. There is no
        efficiency in a month in which the device takes nothing, or in which more flows back than it delivers: a heat
        pump that heats no room but defrosts with heat from the rooms' circuit.

        Returns:
            The ratios, indexed by the last day of each month.
        """
        delivered = self.delivered_power_in_watt.resample("ME").sum()
        used = self.used_power_in_watt.resample("ME").sum()
        return delivered / used.where((used > 0.0) & (delivered >= 0.0))
