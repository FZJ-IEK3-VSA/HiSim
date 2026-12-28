"""The lifecycle costs of a house, summed the way one overview chart shows them.

The cost engine fills a :class:`CostOverview` and the overview charts draw it. Neither imports the other: the engine
decides which costs belong together, how they are called and coloured and what they sum to, the chart only draws. Every amount
is a best estimate; only the total has a range, because the chart shows no other.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from hisim.contracts.uncertainty import UncertainValue


@dataclass(frozen=True)
class CostPart:
    """The costs of one kind, for example the energy.

    Attributes:
        name: How the cost reports call them.
        color: Their colour in the cost reports, for example ``"#2a78d6"``.
        npv_in_euro: The best estimate of their net present value in €; an income is negative.
    """

    name: str
    color: str
    npv_in_euro: float


@dataclass(frozen=True)
class DeviceCosts:
    """The costs of one device or building part.

    Attributes:
        name: Its name, for example ``"Rooftop PV"``.
        investment_npv_in_euro: Its share of the costs that :attr:`CostOverview.investment_name` names, in €.
        further_npv_in_euro: The net present value of all its other costs less its income, in €, without the energy it uses
            and feeds in. It is negative for a device whose subsidy and residual value are more than its maintenance and
            replacement.
    """

    name: str
    investment_npv_in_euro: float
    further_npv_in_euro: float

    @property
    def npv_in_euro(self) -> float:
        """Return the net present value of all costs of the device, in €."""
        return self.investment_npv_in_euro + self.further_npv_in_euro


@dataclass(frozen=True)
class CostOverview:
    """The lifecycle costs of a house in one perspective, by kind and by device.

    Attributes:
        perspective: The id of the perspective, for example ``"greenfield_net"``.
        price_basis_year: The year whose prices are used.
        observation_period_in_years: Over how many years the costs are summed.
        parts: The costs by kind, in the order of the cost reports; they sum to the best estimate of the total. A kind that is
            0 without a range is left out.
        npv_in_euro: The net present value the cost engine states for the house, in €, with its lowest and highest value.
        investment_name: How the cost reports call the part that holds the investment.
        devices: The costs by device or building part, only those that cost or bring in something. They do not sum to the
            total: energy, feed-in, a loan, a replacement reserve, CO2 damage and a modernization levy belong to no device.
    """

    perspective: str
    price_basis_year: int
    observation_period_in_years: int
    parts: Tuple[CostPart, ...]
    npv_in_euro: UncertainValue
    investment_name: str
    devices: Tuple[DeviceCosts, ...]
