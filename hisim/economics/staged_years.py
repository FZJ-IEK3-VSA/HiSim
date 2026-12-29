"""Which stage of a staged plan each year of the horizon belongs to: the one installed and the one the house is run in.

A stage is paid for in its start year and saves energy from the year after, as a purchase of year 0 saves from year 1.
In its start year the house still runs as the stage before, but the parts of the new stage are bought already.

Example: a baseline, insulation in year 0 and a heat pump in year 4. The heat pump is installed from year 4 on, so a gas
boiler that would fall due in year 4 is not renewed any more. The heating bill of year 4 is still that of the insulated
house with the boiler, and the first bill with the heat pump is that of year 5.
"""

from dataclasses import dataclass
from typing import Sequence, Tuple


@dataclass(frozen=True)
class StageYears:
    """The stage of each year 0..T of a plan, by the two questions the splice asks.

    Attributes:
        installed: The last stage paid for by the end of the year. It decides what is renewed and what is in the house in
            the last year of the horizon.
        active: The stage the house is run in during the year. It decides energy, maintenance, fees, CO2 and heat.
    """

    installed: Tuple[int, ...]
    active: Tuple[int, ...]

    @classmethod
    def of_plan(cls, from_years: Sequence[int], horizon: int) -> "StageYears":
        """Return the stages of the years of a plan.

        Example: stages of the years 0, 0 and 2 with a horizon of 4 give `installed` (1, 1, 2, 2, 2) and `active`
        (1, 1, 1, 2, 2). Year 0 has no operation; it belongs to the last stage that starts in it. A stage of the last
        year of the horizon is installed but never active, and one that starts later is neither.

        Args:
            from_years: The start year of each stage, ascending, the first one 0.
            horizon: The last year index T of the horizon.

        Returns:
            Both answers, one stage index per year 0..T.
        """
        installed = tuple(cls._last_started(from_years, year) for year in range(horizon + 1))
        return cls(installed=installed, active=installed[:1] + installed[:-1])

    @staticmethod
    def number_in_period(from_years: Sequence[int], horizon: int) -> int:
        """Return how many stages of a plan count: those that start by the last year of the observation period.

        A plan may end with stages of the first year after it. Nothing of them happens within the period, so they enter no
        figure. The start years ascend, so the stages that count are the first ones and keep their indices.

        Example: stages of the years 0, 4, 20 and 21 with a horizon of 20 give 3.

        Args:
            from_years: The start year of each stage, ascending, the first one 0.
            horizon: The last year index T of the horizon.
        """
        return sum(1 for from_year in from_years if from_year <= horizon)

    @staticmethod
    def _last_started(from_years: Sequence[int], year: int) -> int:
        """Return the index of the last stage that starts by the end of a year."""
        return max(index for index, from_year in enumerate(from_years) if from_year <= year)
