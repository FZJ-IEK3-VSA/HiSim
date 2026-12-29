"""Computes whether each component's energy balance closes (hisim-energy-sankeys-9uoo.2).

Per component and timestep, vectorised over the run:
``residual = sum(CONSUMPTION) - sum(PRODUCTION) - sum(LOSS) - sum(STORED_CHANGE)`` over all its declared ports. The balance is
the component's, not a carrier's: a converter turns one carrier into another, so only its total is
conserved; the per-carrier totals are reported beside it.

The tolerance is the owner's (decision 6 of hisim-energy-sankeys-9uoo): the residual of every step and that of the run
are at most ``max(1e-6 kWh, 0.001 * throughput)``, each with its own throughput. A step's throughput is the larger of what enters the component
(``CONSUMPTION``, energy taken from its store, and any port running backwards) and what leaves it; the run's is the sum
over its steps.

Beside the balances, two more things are computed (owner, 2026-10-02: always fail hard): every declared port that
is not finite in some step, and every transfer between two declared components
(:meth:`~.ports.DeclaredPorts.declared_links`) with whether it is booked by both sides -- a sender's ``PRODUCTION`` port
and its receiver's ``CONSUMPTION`` port -- and the two totals agree within the run's tolerance, relative to the larger
of the two. A transfer only one of two declared components books does not close; one toward a component that
declares no ports at all, a meter, a boundary node or nobody is no link. The setup rules after the run
(``hisim/setup_rules/results.py``: ``AR-03`` to ``AR-05``) judge what this computes, in every simulation, and fail the
run with :class:`~hisim.setup_rules.results.EnergyBalanceError`. A run in which no component
declares a port has no balance to fail; whether its undeclared components may run at all is ``AR-10``'s decision.
The meters, what they publish against what they read, are :mod:`.meters`'s.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import ClassVar, Dict, List, Optional

import numpy as np

from hisim import loadtypes as lt
from hisim.postprocessing.energy_balance.ports import DeclaredPorts, PortSeries


@dataclass(frozen=True, kw_only=True)
class Tolerance:
    """When a balance counts as closed (owner decision 6 of hisim-energy-sankeys-9uoo).

    Example: over two summer days the heating pipes carry 3.4e-12 kWh, which is all rounding error. The share of the
    throughput alone would refuse that run, so the fixed amount holds for the run as well as for a step.

    Attributes:
        annual_relative: The share of the run's throughput that may be missing over the run.
        step_relative: The share of a step's throughput that may be missing in the step.
        absolute_in_kilowatt_hour: What may be missing in any case, in a step and over the run.
    """

    annual_relative: float = 1e-3
    step_relative: float = 1e-3
    absolute_in_kilowatt_hour: float = 1e-6

    def __post_init__(self) -> None:
        """Refuse non-finite, boolean, or negative tolerance settings.

        Raises:
            ValueError: If any tolerance field is a boolean, not finite, or negative.
        """
        for name in ("annual_relative", "step_relative", "absolute_in_kilowatt_hour"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0.0:
                raise ValueError(f"Tolerance.{name} must be a finite non-negative number, got {value!r}")

    def closes_over_the_run(self, residual_in_kilowatt_hour: float, throughput_in_kilowatt_hour: float) -> bool:
        """Whether what is missing over the run is within the larger of the fixed amount and the share of the throughput."""
        if not (math.isfinite(residual_in_kilowatt_hour) and math.isfinite(throughput_in_kilowatt_hour)):
            return False
        limit_in_kilowatt_hour = max(self.absolute_in_kilowatt_hour, self.annual_relative * throughput_in_kilowatt_hour)
        return abs(residual_in_kilowatt_hour) <= limit_in_kilowatt_hour

    def steps_that_fail(self, residual_in_kilowatt_hour: np.ndarray, throughput_in_kilowatt_hour: np.ndarray) -> np.ndarray:
        """For each step whether more is missing than the larger of the fixed amount and the share of the step's throughput."""
        finite = np.isfinite(residual_in_kilowatt_hour) & np.isfinite(throughput_in_kilowatt_hour)
        limit_in_kilowatt_hour = np.maximum(self.absolute_in_kilowatt_hour, self.step_relative * throughput_in_kilowatt_hour)
        return np.asarray(~finite | (np.abs(residual_in_kilowatt_hour) > limit_in_kilowatt_hour))

    def as_dict(self) -> Dict[str, float]:
        """The tolerance as the report states it."""
        return {
            "annual_relative": self.annual_relative,
            "step_relative": self.step_relative,
            "absolute_kwh": self.absolute_in_kilowatt_hour,
        }

    def describe(self) -> str:
        """The tolerance in one phrase, for an error message."""
        return (
            f"max({self.absolute_in_kilowatt_hour:g} kWh, {100 * self.annual_relative:g} % of throughput) over the run "
            f"and max({self.absolute_in_kilowatt_hour:g} kWh, {100 * self.step_relative:g} % of step throughput) per step"
        )


@dataclass
class RoleTotals:
    """Totals over the run of the four roles, in kWh."""

    consumption_in_kilowatt_hour: float = 0.0
    production_in_kilowatt_hour: float = 0.0
    loss_in_kilowatt_hour: float = 0.0
    stored_change_in_kilowatt_hour: float = 0.0

    def add(self, role: lt.EnergyRole, kilowatt_hours: float) -> None:
        """Add one port's total to its role.

        Raises:
            ValueError: For a role that is not one of the four.
        """
        if role == lt.EnergyRole.CONSUMPTION:
            self.consumption_in_kilowatt_hour += kilowatt_hours
        elif role == lt.EnergyRole.PRODUCTION:
            self.production_in_kilowatt_hour += kilowatt_hours
        elif role == lt.EnergyRole.LOSS:
            self.loss_in_kilowatt_hour += kilowatt_hours
        elif role == lt.EnergyRole.STORED_CHANGE:
            self.stored_change_in_kilowatt_hour += kilowatt_hours
        else:
            raise ValueError(f"{role!r} is not an energy role this balance knows.")

    @property
    def residual_in_kilowatt_hour(self) -> float:
        """Consumption minus production, loss and storage change, in kWh."""
        return (
            self.consumption_in_kilowatt_hour
            - self.production_in_kilowatt_hour
            - self.loss_in_kilowatt_hour
            - self.stored_change_in_kilowatt_hour
        )

    def as_dict(self) -> Dict[str, float]:
        """The totals as the report states them."""
        return {
            "consumption_kwh": self.consumption_in_kilowatt_hour,
            "production_kwh": self.production_in_kilowatt_hour,
            "loss_kwh": self.loss_in_kilowatt_hour,
            "stored_change_kwh": self.stored_change_in_kilowatt_hour,
            "residual_kwh": self.residual_in_kilowatt_hour,
        }


@dataclass
class ComponentBalance:
    """The balance of one component over the run."""

    component: str
    class_name: str
    ports: List[PortSeries]
    totals: RoleTotals
    carriers: Dict[str, RoleTotals]
    residual_per_step: np.ndarray
    throughput_per_step: np.ndarray
    step_failures: np.ndarray
    closes: bool
    #: The step with the largest residual, for a balance that does not close; None for one that closes.
    worst_step: Optional[int] = field(default=None)

    @property
    def throughput(self) -> float:
        """The component's throughput over the run, in kWh."""
        return float(self.throughput_per_step.sum())

    @property
    def residual(self) -> float:
        """The residual over the run, in kWh."""
        return float(self.residual_per_step.sum())

    @property
    def residual_percent(self) -> float:
        """The residual over the run in percent of the throughput (0 for a component nothing passed)."""
        return 100.0 * self.residual / self.throughput if self.throughput > 0 else 0.0

    @property
    def single_carrier(self) -> Optional[str]:
        """The carrier of all ports, when there is one; the Sankey draws the residual in that carrier's diagram."""
        carriers = set(self.carriers)
        return carriers.pop() if len(carriers) == 1 else None


@dataclass(frozen=True)
class LinkBalance:
    """One transfer between two declared components: what the sender books as sent and the receiver as received.

    A side that books nothing of the transfer is None: a one-sided booking, which never closes.
    """

    sender: str
    receiver: str
    carrier: str
    sent: Optional[float]
    received: Optional[float]
    closes: bool

    @property
    def one_sided(self) -> bool:
        """Whether only one of the two declared components books the transfer."""
        return self.sent is None or self.received is None

    @property
    def difference(self) -> float:
        """Sent minus received, in kWh; a side that books nothing counts as 0."""
        return (self.sent or 0.0) - (self.received or 0.0)

    @property
    def difference_percent(self) -> float:
        """The difference in percent of the larger total (0 when both are 0)."""
        larger = max(abs(self.sent or 0.0), abs(self.received or 0.0))
        return 100.0 * self.difference / larger if larger > 0 else 0.0

    @property
    def reason(self) -> Optional[str]:
        """Why the link fails, in one sentence; None for a link that closes."""
        if self.received is None:
            return (
                f"{self.sender} sends {self.sent:.6g} kWh of {self.carrier} to {self.receiver}, "
                f"but {self.receiver} declares nothing received from {self.sender}"
            )
        if self.sent is None:
            return (
                f"{self.receiver} books {self.received:.6g} kWh of {self.carrier} from {self.sender}, "
                f"but {self.sender} declares nothing sent to {self.receiver}"
            )
        if self.closes:
            return None
        return (
            f"{self.sender} sends {self.sent:.6g} kWh, {self.receiver} receives {self.received:.6g} kWh "
            f"({self.difference_percent:.4g} % of the larger)"
        )

    def as_dict(self) -> Dict[str, object]:
        """The link as the balance report lists it; a side that books nothing is null."""
        return {
            "sender": self.sender,
            "receiver": self.receiver,
            "carrier": self.carrier,
            "sent_kwh": self.sent,
            "received_kwh": self.received,
            "difference_kwh": self.difference,
            "difference_percent": self.difference_percent,
            "verdict": "closes" if self.closes else ("one_sided" if self.one_sided else "does_not_close"),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class NonFinitePort:
    """A declared port that is NaN or infinite in at least one step."""

    series: PortSeries
    first_step: int
    steps: int

    @property
    def name(self) -> str:
        """``component.output``."""
        return f"{self.series.component}.{self.series.channel}"


class BalanceCheck:
    """Computes every declared component's balance, every link between declared components and every port not finite."""

    SIGN_OF_ROLE: ClassVar[Dict[lt.EnergyRole, float]] = {
        lt.EnergyRole.CONSUMPTION: 1.0,
        lt.EnergyRole.PRODUCTION: -1.0,
        lt.EnergyRole.LOSS: -1.0,
        lt.EnergyRole.STORED_CHANGE: -1.0,
    }

    def __init__(self, tolerance: Tolerance = Tolerance()) -> None:
        """Check against ``tolerance``."""
        self.tolerance = tolerance

    def run(self, declared: DeclaredPorts) -> List[ComponentBalance]:
        """The balance of every declared component, in the order the run declared them."""
        return [
            self.balance(component, declared.class_names.get(component, ""), ports)
            for component, ports in declared.by_component.items()
        ]

    def links(self, declared: DeclaredPorts) -> List[LinkBalance]:
        """Every transfer between declared components, with whether it closes.

        A pair closes when its two totals agree within the run's tolerance, relative to the larger; a one-sided
        booking never closes.
        """
        return [
            LinkBalance(
                sender=sender,
                receiver=receiver,
                carrier=carrier,
                sent=sent,
                received=received,
                closes=sent is not None
                and received is not None
                and self.tolerance.closes_over_the_run(sent - received, max(abs(sent), abs(received))),
            )
            for (sender, receiver, carrier), (sent, received) in declared.declared_links().items()
        ]

    @staticmethod
    def nonfinite(declared: DeclaredPorts) -> List[NonFinitePort]:
        """Every declared port that is NaN or infinite in some step, with its first such step."""
        found: List[NonFinitePort] = []
        for series in declared.all_series():
            bad = ~np.isfinite(series.kilowatt_hours)
            if bad.any():
                found.append(NonFinitePort(series, int(np.argmax(bad)), int(bad.sum())))
        return found

    def balance(self, component: str, class_name: str, ports: List[PortSeries]) -> ComponentBalance:
        """One component's balance."""
        steps = len(ports[0].kilowatt_hours)
        residual = np.zeros(steps)
        gains = np.zeros(steps)
        uses = np.zeros(steps)
        totals = RoleTotals()
        carriers: Dict[str, RoleTotals] = {}
        for port in ports:
            signed = self.SIGN_OF_ROLE[port.port.role] * port.kilowatt_hours
            residual += signed
            gains += np.maximum(signed, 0.0)
            uses += np.maximum(-signed, 0.0)
            totals.add(port.port.role, port.annual_kilowatt_hours)
            carriers.setdefault(port.port.carrier.value, RoleTotals()).add(
                port.port.role, port.annual_kilowatt_hours
            )
        throughput = np.maximum(gains, uses)
        step_failures = self.tolerance.steps_that_fail(residual, throughput)
        annual_closes = self.tolerance.closes_over_the_run(float(residual.sum()), float(throughput.sum()))
        closes = annual_closes and not bool(step_failures.any())
        worst_step = int(np.argmax(np.abs(residual))) if steps and not closes else None
        return ComponentBalance(
            component=component,
            class_name=class_name,
            ports=ports,
            totals=totals,
            carriers=carriers,
            residual_per_step=residual,
            throughput_per_step=throughput,
            step_failures=step_failures,
            closes=closes,
            worst_step=worst_step,
        )
