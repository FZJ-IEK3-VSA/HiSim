"""Which cash flows are heat costs: the numerator of the levelized cost of heat (LCOH), read from energy ports.

The LCOH is the net present value of an evaluation's heat costs, annualized and divided by its annual heat (rooms plus
hot water). Which cash flow is a heat cost, and with which share, follows from what the components declare on their
energy ports; no component, asset class or device is named here:

- **Heat subjects** (`heat_flows.heat_subjects`: heat generators, storages, emitters) count with all their own cash
  flows. A device that also has another useful output, a combined heat and power unit (CHP) its electricity and a
  reversible heat pump its cooling, counts with the heat in its useful output, ``H / (H + O)``.
- **Carriers** count with the share of their consumption that heat subjects have. In a house whose heat pump takes
  4,000 of 6,000 kWh of electricity, two thirds of the net electricity bill, standing charge included, is a heat cost.
  The bill is net of the self-consumed PV electricity, so a PV system lowers the cost of heat of a heat pump and leaves
  that of a gas boiler as it is.
- **Nothing else** counts: appliances, cars, cooling-only devices, PV, batteries, the revenue of the electricity fed
  in, the building envelope, meters, loans, the replacement reserve and the macroeconomic CO2 damage.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from hisim import loadtypes as lt
from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.port_energies import PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import heat_flows
from hisim.economics.database import CostDatabase
from hisim.economics.heat_flows import HeatFlowRules
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind


@dataclass(frozen=True)
class StageHeatAttribution:
    """The heat shares of one simulated state of the house.

    Example: a house with a heat pump taking 4,000 of 6,000 kWh of electricity has the subject weights
    ``{"HeatPump": 1.0}`` and the electricity share 0.667.

    Attributes:
        subject_weights: Heat subject -> the share of its own cash flows that is a heat cost, 0 to 1. A component that
            is no heat subject is absent.
        carrier_shares: The timeline subject of a bought carrier (``EnergyCarrier.value``) -> the share of its bill
            that is a heat cost, 0 to 1. Every bought carrier is present, with 0 when no heat subject consumes it.

    Raises:
        ValueError: If a share lies outside 0 to 1.
    """

    subject_weights: Mapping[str, float]
    carrier_shares: Mapping[str, float]

    def __post_init__(self) -> None:
        """Refuse a share outside 0 to 1, NaN included."""
        for name, share in (*self.subject_weights.items(), *self.carrier_shares.items()):
            if not 0.0 <= share <= 1.0:
                raise ValueError(f"The heat share of {name} is {share!r}; a share lies between 0 and 1.")


@dataclass(frozen=True)
class HeatCostBasis:
    """What the levelized cost of heat of one evaluation needs besides its timeline.

    A staged plan has the shares of every stage, and each cash flow counts with those of the stage that booked it. For
    example, a CHP with a heat share of 0.7 in stage 0 is enlarged by stage 1, in which its share is 0.3: the
    enlargement counts with 0.3 although the house still runs as stage 0 in the year it is bought, and the maintenance of that
    year, which stage 0 books, with 0.7. The residual value of a purchase counts with the share of the purchase.

    Attributes:
        annual_heat_demand_in_kwh: The annual heat the figure divides by, in kWh; for a staged plan the equivalent
            annual heat of its horizon. None or zero suppresses the figure.
        stages: The heat shares of every stage, one for an ordinary evaluation. None when they are unknown, because a
            stage has no port record or nothing in it makes heat, which suppresses the figure.
        stage_by_entry: The stage that booked each entry of the timeline, in timeline order; empty when there is only
            one stage.
    """

    annual_heat_demand_in_kwh: Optional[float]
    stages: Optional[Tuple[StageHeatAttribution, ...]]
    stage_by_entry: Tuple[int, ...] = ()

    @classmethod
    def for_single_stage(cls, annual_heat_demand_in_kwh: Optional[float], port_energies: Optional[PortEnergies]) -> "HeatCostBasis":
        """Return the basis of an evaluation of one simulated state of the house.

        Args:
            annual_heat_demand_in_kwh: The annual heat the figure divides by, in kWh.
            port_energies: The run's port record, or None for inputs stored without one.
        """
        attribution = HeatCostAttribution.of_stage(port_energies)
        return cls(annual_heat_demand_in_kwh, None if attribution is None else (attribution,))

    @classmethod
    def for_staged_plan(
        cls,
        annual_heat_demand_in_kwh: Optional[float],
        port_energies_by_stage: Sequence[Optional[PortEnergies]],
        stage_by_entry: Sequence[int],
        increment_bases: Mapping[str, str] = MappingProxyType({}),
    ) -> "HeatCostBasis":
        """Return the basis of a staged plan, whose shares are unknown as soon as those of one stage are.

        Args:
            annual_heat_demand_in_kwh: The equivalent annual heat of the plan, in kWh.
            port_energies_by_stage: The port record of every stage that starts within the horizon.
            stage_by_entry: The stage that booked each entry of the plan's timeline.
            increment_bases: The subject an enlargement is bought as -> the subject it enlarges, whose share it takes,
                since the simulation knows only the enlarged device.
        """
        stages: List[StageHeatAttribution] = []
        for port_energies in port_energies_by_stage:
            attribution = HeatCostAttribution.of_stage(port_energies)
            if attribution is None:
                return cls(annual_heat_demand_in_kwh, None)
            weights = attribution.subject_weights
            increments = {name: weights[base] for name, base in increment_bases.items() if base in weights}
            stages.append(replace(attribution, subject_weights={**weights, **increments}))
        return cls(annual_heat_demand_in_kwh, tuple(stages), tuple(stage_by_entry))

    @property
    def heat_subjects(self) -> FrozenSet[str]:
        """Return the components whose cash flows are heat costs in some stage, wholly or in part."""
        return frozenset(subject for stage in self.stages or () for subject, weight in stage.subject_weights.items() if weight > 0.0)

    def marked(self, timeline: CashFlowTimeline) -> CashFlowTimeline:
        """Return the timeline with every entry's share that is a heat cost (`CashFlowEntry.heat_cost_share`).

        Args:
            timeline: The full timeline of the evaluation, in the order `stage_by_entry` was made for.

        Returns:
            A copy; its shares are None when the heat shares are unknown.

        Raises:
            ValueError: If the timeline has another length than `stage_by_entry`, or bills a carrier without a share.
        """
        if self.stages is None:
            return replace(timeline, entries=[replace(entry, heat_cost_share=None) for entry in timeline.entries])
        stage_by_entry = self.stage_by_entry or (0,) * len(timeline.entries)
        return replace(
            timeline,
            entries=[
                replace(entry, heat_cost_share=self._share_of(entry, self.stages, stage))
                for entry, stage in zip(timeline.entries, stage_by_entry, strict=True)
            ],
        )

    @staticmethod
    def _share_of(entry: CashFlowEntry, stages: Sequence[StageHeatAttribution], stage: int) -> float:
        """Return the share of one entry that is a heat cost, by the shares of the stage that booked it.

        A component the stage did not simulate, such as a boiler removed before, counts with the share of the last
        stage that did; one that no stage knows as a heat subject counts with 0, as does the feed-in revenue.
        """
        if entry.category is CostCategory.FEED_IN_REVENUE:
            return 0.0
        if entry.subject_kind is SubjectKind.CARRIER:
            if entry.subject not in stages[stage].carrier_shares:
                raise ValueError(f"The timeline bills the carrier {entry.subject!r}, for which no heat share is known.")
            return stages[stage].carrier_shares[entry.subject]
        for attribution in (stages[stage], *reversed(stages)):
            if entry.subject in attribution.subject_weights:
                return attribution.subject_weights[entry.subject]
        return 0.0


class HeatCosts:
    """Selects and weighs the marked entries of a timeline that the levelized cost of heat is made of.

    The figure, its explanation, the published list of its inputs and the report's caption all read them here.
    """

    @staticmethod
    def entries(timeline: CashFlowTimeline) -> List[CashFlowEntry]:
        """Return the entries with a `heat_cost_share` above 0, in timeline order."""
        return [entry for entry in timeline.entries if entry.heat_cost_share]

    @classmethod
    def npv(cls, timeline: CashFlowTimeline, interest_rate: float) -> UncertainValue:
        """Return the net present value of the heat costs: every entry times its share, discounted as `CashFlowTimeline.npv` does.

        Example: a heat pump of 16,000 euro in year 0 and an electricity bill of 1,200 euro in year 1, two thirds of it
        for the heat pump, give 16,800 euro without interest.

        Args:
            timeline: A timeline marked by `HeatCostBasis.marked`, scoped to the payer the figure is stated for.
            interest_rate: Nominal discount rate as a fraction.
        """
        return CashFlowTimeline(entries=[entry.scaled(entry.heat_cost_share or 0.0) for entry in cls.entries(timeline)]).npv(interest_rate)


class HeatCostAttribution:
    """The rules that read the heat shares of a simulated house from its port record."""

    #: The load types of the bought carriers that are no fuel; `CostDatabase.FUEL_LOAD_TYPES` has those of the fuels.
    LOAD_TYPES_OF_OTHER_CARRIERS: ClassVar[Mapping[EnergyCarrier, lt.LoadTypes]] = MappingProxyType(
        {
            EnergyCarrier.ELECTRICITY: lt.LoadTypes.ELECTRICITY,
            EnergyCarrier.DISTRICT_HEATING: lt.LoadTypes.DISTRICTHEATING,
        }
    )

    @classmethod
    def balance_carriers(cls) -> Dict[EnergyCarrier, lt.EnergyBalanceCarrier]:
        """Return, for every bought carrier, the carrier its consumers declare on their energy ports.

        Example: natural gas and LPG are both burned by the simulated gas boiler, whose port states ``NATURAL_GAS``, so
        both map to it. Only the feed-in is absent, which is sold and not bought.
        """
        load_types = {**CostDatabase.FUEL_LOAD_TYPES, **cls.LOAD_TYPES_OF_OTHER_CARRIERS}
        return {carrier: EnergyPort.carrier_of_fuel(load_type) for carrier, load_type in load_types.items()}

    @staticmethod
    def completeness_problems(port_energies: PortEnergies) -> Tuple[Tuple[str, str], ...]:
        """Return ``(meter, reason)`` for every meter whose reading is not what the declared ports consumed.

        Then a consumer or producer is missing on the ports and no share of the carrier can be known, so the bridge
        records each as an unresolved subject and the cost run fails.
        """
        return tuple(
            (
                meter.meter,
                f"The meter {meter.meter} read another amount of {meter.carrier.name} than the components declare on their "
                "energy ports. A consumer or producer is not declared, so the share of the carrier that goes into heating, "
                "and with it the levelized cost of heat, cannot be known.",
            )
            for meter in port_energies.meters
            if meter.carrier in EnergyPort.METERED_CARRIERS and not meter.agrees
        )

    @staticmethod
    def _ports_by_subject(port_energies: PortEnergies) -> Dict[str, List[PortEnergy]]:
        """Return the ports of every component that declares some."""
        ports: Dict[str, List[PortEnergy]] = {}
        for port in port_energies.ports:
            ports.setdefault(port.subject, []).append(port)
        return ports

    @staticmethod
    def _useful_outputs(ports: Sequence[PortEnergy]) -> Tuple[List[PortEnergy], List[PortEnergy]]:
        """Return a heat subject's ports that give out useful heat, and those of its other useful output.

        The other output is the electricity it produces or the cooling it does, which is the heat it takes up.
        """
        heat = [port for port in ports if port.role is lt.EnergyRole.PRODUCTION and port.carrier in HeatFlowRules.HEAT_CARRIERS]
        other = [
            port for port in ports
            if (port.role, port.carrier) in (
                (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY), (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.COOLING),
            )
        ]
        return heat, other

    @classmethod
    def heat_share_of_useful_output(cls, ports: Sequence[PortEnergy]) -> float:
        """Return the heat in a heat subject's useful output over the simulated period, ``H / (H + O)``.

        Example: a CHP that gave out 7,000 kWh of heat and 3,000 kWh of electricity has 0.7. A device without another
        useful output has 1, and so has one that never ran.

        Args:
            ports: The heat subject's ports.
        """
        heat_in_kwh, other_in_kwh = (
            sum(max(0.0, port.energy_of_simulated_period_in_kwh) for port in output) for output in cls._useful_outputs(ports)
        )
        return heat_in_kwh / (heat_in_kwh + other_in_kwh) if other_in_kwh > 0.0 else 1.0

    @classmethod
    def _heat_share_per_step(cls, ports: Sequence[PortEnergy], share_of_period: float) -> Optional[np.ndarray]:
        """Return the heat in a heat subject's useful output of every step, or None if a port has no energy per step.

        A step without useful output (standby) takes the share of the whole period.
        """
        heat_ports, other_ports = cls._useful_outputs(ports)
        if any(port.energy_per_step_in_kwh is None for port in (*heat_ports, *other_ports)):
            return None
        heat = np.sum([np.maximum(0.0, port.energy_per_step_in_kwh) for port in heat_ports if port.energy_per_step_in_kwh is not None], axis=0)
        other = np.sum([np.maximum(0.0, port.energy_per_step_in_kwh) for port in other_ports if port.energy_per_step_in_kwh is not None], axis=0)
        useful = heat + other
        share: np.ndarray = np.divide(heat, useful, out=np.full_like(useful, share_of_period), where=useful > 0.0)
        return share

    @classmethod
    def with_heat_attribution(cls, port_energies: PortEnergies) -> PortEnergies:
        """Return the record with the energy that went into heating on the ports of devices with two useful outputs.

        Such a device does not take its electricity or fuel in proportion to its output of the year. For example, an air
        conditioner that heats with 10 kWh in winter and cools with 5 kWh in summer gave out as much heat as cooling,
        but took 10 of 15 kWh for the heat. So its consumption is split step by step while the run is in memory;
        ``economic_inputs.json`` keeps only the result.

        Args:
            port_energies: The run's record with its energy per step.

        Returns:
            The record with `PortEnergy.heat_energy_of_simulated_period_in_kwh` filled; a record without such
                a device, or without energy per step, is returned as it is.
        """
        share_per_step: Dict[str, np.ndarray] = {}
        ports_by_subject = cls._ports_by_subject(port_energies)
        for subject in heat_flows.heat_subjects(port_energies):
            ports = ports_by_subject.get(subject, [])
            share_of_period = cls.heat_share_of_useful_output(ports)
            if 0.0 < share_of_period < 1.0:
                share = cls._heat_share_per_step(ports, share_of_period)
                if share is not None:
                    share_per_step[subject] = share
        if not share_per_step:
            return port_energies
        return replace(
            port_energies,
            ports=tuple(
                replace(port, heat_energy_of_simulated_period_in_kwh=float(np.sum(share_per_step[port.subject] * port.energy_per_step_in_kwh)))
                if port.subject in share_per_step
                and port.role is lt.EnergyRole.CONSUMPTION
                and port.carrier in EnergyPort.METERED_CARRIERS
                and port.energy_per_step_in_kwh is not None
                else port
                for port in port_energies.ports
            ),
        )

    @staticmethod
    def _energy_for_heat_in_kwh(port: PortEnergy, share_of_period: float) -> float:
        """Return how much of a heat subject's consumption at one port went into heating, in kWh.

        Raises:
            CostDataError: If the device has two useful outputs and the record does not say what went into the heat.
        """
        if share_of_period in (0.0, 1.0):
            return share_of_period * port.energy_of_simulated_period_in_kwh
        if port.heat_energy_of_simulated_period_in_kwh is None:
            raise CostDataError(
                f"{port.subject} has two useful outputs, and its port record does not state how much of the {port.carrier.name} "
                f"at {port.port!r} went into heating, so no levelized cost of heat can be computed. Simulate the house again."
            )
        return port.heat_energy_of_simulated_period_in_kwh

    @classmethod
    def of_stage(cls, port_energies: Optional[PortEnergies]) -> Optional[StageHeatAttribution]:
        """Return the heat shares of one simulated state of the house.

        A component consumes a carrier with what it takes minus what it gives back, so a home battery consumes its
        losses, a car battery all it is charged with, and a PV system nothing.

        Args:
            port_energies: The run's port record, or None for inputs stored without one.

        Returns:
            The shares, or None when there is no record or nothing in the house makes heat.

        Raises:
            CostDataError: If a meter read another amount than the ports declare (`completeness_problems`), or the
                record does not say how a device with two useful outputs used its energy.
        """
        if port_energies is None:
            return None
        problems = cls.completeness_problems(port_energies)
        if problems:
            raise CostDataError(" ".join(reason for _meter, reason in problems))
        ports_by_subject = cls._ports_by_subject(port_energies)
        subject_weights = {
            subject: cls.heat_share_of_useful_output(ports_by_subject.get(subject, ()))
            for subject in sorted(heat_flows.heat_subjects(port_energies))
        }
        if not subject_weights:
            return None
        consumed_in_kwh: Dict[lt.EnergyBalanceCarrier, float] = dict.fromkeys(EnergyPort.METERED_CARRIERS, 0.0)
        for_heat_in_kwh: Dict[lt.EnergyBalanceCarrier, float] = dict.fromkeys(EnergyPort.METERED_CARRIERS, 0.0)
        for subject, ports in ports_by_subject.items():
            for carrier in {port.carrier for port in ports} & EnergyPort.METERED_CARRIERS:
                taken = [port for port in ports if port.carrier is carrier and port.role is lt.EnergyRole.CONSUMPTION]
                given = [port for port in ports if port.carrier is carrier and port.role is lt.EnergyRole.PRODUCTION]
                net_in_kwh = sum(port.energy_of_simulated_period_in_kwh for port in taken) - sum(port.energy_of_simulated_period_in_kwh for port in given)
                if net_in_kwh <= 0.0:
                    continue
                consumed_in_kwh[carrier] += net_in_kwh
                if subject in subject_weights:
                    into_heat_in_kwh = sum(cls._energy_for_heat_in_kwh(port, subject_weights[subject]) for port in taken)
                    for_heat_in_kwh[carrier] += min(net_in_kwh, into_heat_in_kwh)
        return StageHeatAttribution(
            subject_weights=subject_weights,
            carrier_shares={
                carrier.value: for_heat_in_kwh[balance_carrier] / consumed_in_kwh[balance_carrier] if consumed_in_kwh[balance_carrier] > 0.0 else 0.0
                for carrier, balance_carrier in cls.balance_carriers().items()
            },
        )
