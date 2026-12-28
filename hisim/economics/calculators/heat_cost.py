"""Which cash flows are heat costs: the numerator of the levelized cost of heat (LCOH), read from energy ports.

The LCOH is the net present value of an evaluation's heat costs, annualized and divided by its annual heat: the demand
the setup declares, else the heat delivered (rooms plus hot water). Which cash flow is a heat cost, and with which share,
follows from what the components declare on their energy ports; no component, asset class or device is named here:

- **Heat subjects** (`heat_flows.heat_subjects`: heat generators, storages, emitters) count with all their own cash
  flows. A device that also has another useful output, a combined heat and power unit (CHP) its electricity and a
  reversible heat pump its cooling, counts with the heat in its useful output, ``H / (H + O)``. Cooling is useful as far
  as it reaches the rooms.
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
            that is a heat cost, 0 to 1; 0 when no heat subject takes it. A carrier whose share the ports do not tell is
            absent (`HeatCostAttribution.carrier_share`).
    """

    subject_weights: Mapping[str, float]
    carrier_shares: Mapping[str, float]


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
        increment_bases: The subject an enlargement is bought as -> the subject it enlarges, whose share it takes, since
            the simulation knows only the enlarged device.
    """

    annual_heat_demand_in_kwh: Optional[float]
    stages: Optional[Tuple[StageHeatAttribution, ...]]
    stage_by_entry: Tuple[int, ...] = ()
    increment_bases: Mapping[str, str] = MappingProxyType({})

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
        increment_bases: Mapping[str, str],
    ) -> "HeatCostBasis":
        """Return the basis of a staged plan, whose shares are unknown as soon as those of one stage are, or without a stage.

        Args:
            annual_heat_demand_in_kwh: The equivalent annual heat of the plan, in kWh.
            port_energies_by_stage: The port record of every stage that starts within the horizon.
            stage_by_entry: The stage that booked each entry of the plan's timeline.
            increment_bases: The subject an enlargement is bought as -> the subject it enlarges; empty for a plan that
                enlarges nothing.
        """
        stages: List[StageHeatAttribution] = []
        for port_energies in port_energies_by_stage:
            attribution = HeatCostAttribution.of_stage(port_energies)
            if attribution is None:
                return cls(annual_heat_demand_in_kwh, None)
            stages.append(attribution)
        return cls(annual_heat_demand_in_kwh, tuple(stages) or None, tuple(stage_by_entry), increment_bases)

    @property
    def heat_subjects(self) -> FrozenSet[str]:
        """Return the components whose cash flows are heat costs in some stage, wholly or in part, enlargements included."""
        simulated = frozenset(subject for stage in self.stages or () for subject, weight in stage.subject_weights.items() if weight > 0.0)
        return simulated.union(name for name, base in self.increment_bases.items() if base in simulated)

    def marked(self, timeline: CashFlowTimeline) -> CashFlowTimeline:
        """Return the timeline with every entry's share that is a heat cost (`CashFlowEntry.heat_cost_share`).

        Args:
            timeline: The full timeline of the evaluation, in the order `stage_by_entry` was made for.

        Returns:
            A copy; its shares are None when the heat shares are unknown.

        Raises:
            ValueError: If the plan has several stages and the timeline another length than `stage_by_entry`.
            CostDataError: If the timeline bills a carrier whose share is not known.
        """
        if self.stages is None:
            return replace(timeline, entries=[replace(entry, heat_cost_share=None) for entry in timeline.entries])
        stage_by_entry = self.stage_by_entry
        if len(self.stages) == 1 and not stage_by_entry:
            stage_by_entry = (0,) * len(timeline.entries)
        if len(stage_by_entry) != len(timeline.entries):
            raise ValueError(f"The timeline has {len(timeline.entries)} entries, but the booking stage of {len(stage_by_entry)} is given.")
        return replace(
            timeline,
            entries=[
                replace(entry, heat_cost_share=self._share_of(entry, self.stages[: stage + 1]))
                for entry, stage in zip(timeline.entries, stage_by_entry, strict=True)
            ],
        )

    def _share_of(self, entry: CashFlowEntry, stages: Sequence[StageHeatAttribution]) -> float:
        """Return the share of one entry that is a heat cost, by the shares of the stage that booked it.

        A component the stage did not simulate, such as a boiler it removes, counts with the share of the last stage
        before it that did. A later stage never decides, since what it changes is not yet there. A component that no
        stage so far knows as a heat subject counts with 0, as does the feed-in revenue.

        Args:
            entry: The cash flow.
            stages: The shares of the stages up to the one that booked the entry, which is the last.
        """
        if entry.category is CostCategory.FEED_IN_REVENUE:
            return 0.0
        if entry.subject_kind is SubjectKind.CARRIER:
            if entry.subject not in stages[-1].carrier_shares:
                raise CostDataError(
                    f"The house is billed for {entry.subject}, but its energy ports do not tell which share of it goes into heating: nothing "
                    "took any in the simulated period, and either no component declares that it takes it, or heating devices and others do. So "
                    "no levelized cost of heat can be computed. Simulate a period in which it is used, or declare the port of its consumer."
                )
            return stages[-1].carrier_shares[entry.subject]
        subject = self.increment_bases.get(entry.subject, entry.subject)
        for attribution in reversed(stages):
            if subject in attribution.subject_weights:
                return attribution.subject_weights[subject]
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
    def subjects(cls, timeline: CashFlowTimeline) -> Tuple[str, ...]:
        """Return the components and carriers with a heat cost, in timeline order."""
        return tuple(CashFlowTimeline(entries=cls.entries(timeline)).subjects())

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

    #: The role and carrier of a port at which a component cools: it takes up the heat it removes.
    COOLING_DONE: ClassVar[Tuple[lt.EnergyRole, lt.EnergyBalanceCarrier]] = (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.COOLING)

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

    @classmethod
    def _ports_of_heat_subjects(cls, port_energies: PortEnergies) -> Dict[str, List[PortEnergy]]:
        """Return the ports of every heat subject, with its cooling reduced to the part that reaches the rooms.

        Example: a heat pump defrosts during a hot-water charge and draws 0.2 kWh out of the heating buffer. The record
        has this as cooling the heat pump does, but no room gets cooler, so the port is returned with 0 kWh.
        """
        ports: Dict[str, List[PortEnergy]] = {subject: [] for subject in heat_flows.heat_subjects(port_energies)}
        cooling = [port for port in port_energies.ports if (port.role, port.carrier) == cls.COOLING_DONE]
        for port in port_energies.ports:
            if port.subject not in ports:
                continue
            if (port.role, port.carrier) != cls.COOLING_DONE:
                ports[port.subject].append(port)
                continue
            share = cls._share_from_the_rooms(port.peer, cooling, frozenset(ports))
            per_step = port.energy_per_step_in_kwh
            ports[port.subject].append(
                replace(
                    port,
                    energy_of_simulated_period_in_kwh=share * port.energy_of_simulated_period_in_kwh,
                    energy_per_step_in_kwh=None if per_step is None else share * per_step,
                )
            )
        return ports

    @classmethod
    def _share_from_the_rooms(
        cls, giver: str, cooling: Sequence[PortEnergy], heat_subjects: FrozenSet[str], passed: FrozenSet[str] = frozenset()
    ) -> float:
        """Return how much of the heat that cooling devices take from a component came out of the rooms, 0 to 1.

        A component that is no heat subject, such as the building, gives the heat of its rooms. A buffer or a
        distribution system in between passes on what it took out of the rooms itself. For example, a buffer that took
        82 kWh from the distribution system in summer and gave the heat pump 84 kWh has 0.98; one that took nothing
        gave heat of the heating water and has 0. The whole period counts, because a buffer passes the heat on later.

        Args:
            giver: The component the heat is taken from.
            cooling: Every port of the record at which a component takes heat up as cooling.
            heat_subjects: The heat subjects of the record.
            passed: The components between the cooling device and `giver`. Heat that comes back to one of them is not from
                the rooms.
        """
        if giver not in heat_subjects:
            return 1.0
        if giver in passed:
            return 0.0
        given_in_kwh = sum(max(0.0, port.energy_of_simulated_period_in_kwh) for port in cooling if port.peer == giver)
        from_rooms_in_kwh = sum(
            max(0.0, port.energy_of_simulated_period_in_kwh) * cls._share_from_the_rooms(port.peer, cooling, heat_subjects, passed | {giver})
            for port in cooling
            if port.subject == giver
        )
        return min(1.0, from_rooms_in_kwh / given_in_kwh) if given_in_kwh > 0.0 else 0.0

    @classmethod
    def _useful_outputs(cls, ports: Sequence[PortEnergy]) -> Tuple[List[PortEnergy], List[PortEnergy]]:
        """Return a heat subject's ports that give out useful heat, and those of its other useful output.

        The other output is the electricity it produces or the cooling it does, which is the heat it takes up.
        """
        heat = [port for port in ports if port.role is lt.EnergyRole.PRODUCTION and port.carrier in HeatFlowRules.HEAT_CARRIERS]
        other = [
            port for port in ports
            if (port.role, port.carrier) in ((lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY), cls.COOLING_DONE)
        ]
        return heat, other

    @classmethod
    def heat_share_of_useful_output(cls, ports: Sequence[PortEnergy]) -> float:
        """Return the heat in a heat subject's useful output over the simulated period, ``H / (H + O)``.

        Example: a CHP that gave out 7,000 kWh of heat and 3,000 kWh of electricity has 0.7. A device without another
        useful output has 1, and so has one that never ran (but see `heat_subject_weights`).

        Args:
            ports: The heat subject's ports, its cooling reduced to what reaches the rooms.
        """
        heat_in_kwh, other_in_kwh = (
            sum(max(0.0, port.energy_of_simulated_period_in_kwh) for port in output) for output in cls._useful_outputs(ports)
        )
        return heat_in_kwh / (heat_in_kwh + other_in_kwh) if other_in_kwh > 0.0 else 1.0

    @staticmethod
    def _heat_carriers_made(ports: Sequence[PortEnergy], receives_heat: bool) -> FrozenSet[lt.EnergyBalanceCarrier]:
        """Return the heat carriers a component makes, by its declared ports; none for one that only passes heat on.

        Args:
            ports: The component's ports.
            receives_heat: Whether it is the receiving end of a heat loop, as a buffer or a distribution system is.
        """
        if receives_heat or any(port.role is lt.EnergyRole.CONSUMPTION and port.carrier in HeatFlowRules.HEAT_CARRIERS for port in ports):
            return frozenset()
        return frozenset(port.carrier for port in ports if port.role is lt.EnergyRole.PRODUCTION and port.carrier in HeatFlowRules.HEAT_CARRIERS)

    @classmethod
    def heat_subject_weights(cls, port_energies: PortEnergies) -> Dict[str, float]:
        """Return the share of every heat subject's own cash flows that is a heat cost, by name.

        It is the heat in its useful output (`heat_share_of_useful_output`). A device that gave out nothing in the
        simulated period has no such share. It counts fully, because a boiler that does not run in a simulated summer
        week still heats the house. The exception is a device that can cool and stood still while something else is
        there to make its heat, for example an air conditioner nobody uses in a house with a gas boiler: it counts with
        0. Something else is a component that makes the same heat and either cannot cool or gave some out.

        Args:
            port_energies: The run's record.
        """
        ports_by_subject = cls._ports_of_heat_subjects(port_energies)
        receivers = {tag.subject for tag in port_energies.loop_tags if tag.carrier in HeatFlowRules.HEAT_CARRIERS and not tag.supplies}
        made = {subject: cls._heat_carriers_made(ports, subject in receivers) for subject, ports in ports_by_subject.items()}
        can_cool = {subject for subject, ports in ports_by_subject.items() if any((port.role, port.carrier) == cls.COOLING_DONE for port in ports)}
        ran = {
            subject for subject, ports in ports_by_subject.items()
            if any(port.energy_of_simulated_period_in_kwh > 0.0 for output in cls._useful_outputs(ports) for port in output)
        }
        made_by_others = {
            subject: frozenset(carrier for other in made if other != subject and (other in ran or other not in can_cool) for carrier in made[other])
            for subject in can_cool - ran
        }
        return {
            subject: 0.0 if made[subject] & made_by_others.get(subject, frozenset()) else cls.heat_share_of_useful_output(ports_by_subject[subject])
            for subject in sorted(ports_by_subject)
        }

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
            The record with `PortEnergy.heat_energy_of_simulated_period_in_kwh` filled. A record without such a device, or
                without energy per step, is returned as it is.
        """
        share_per_step: Dict[str, np.ndarray] = {}
        ports_by_subject = cls._ports_of_heat_subjects(port_energies)
        for subject, share_of_period in cls.heat_subject_weights(port_energies).items():
            if 0.0 < share_of_period < 1.0:
                share = cls._heat_share_per_step(ports_by_subject[subject], share_of_period)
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
                record has neither the heat part of a device with two useful outputs nor the energy per step to split it by.
        """
        if port_energies is None:
            return None
        problems = cls.completeness_problems(port_energies)
        if problems:
            raise CostDataError(" ".join(reason for _meter, reason in problems))
        subject_weights = cls.heat_subject_weights(port_energies)
        if not any(weight > 0.0 for weight in subject_weights.values()):
            return None
        port_energies = cls.with_heat_attribution(port_energies)
        carrier_shares = {carrier: cls.carrier_share(port_energies.ports, of_ports, subject_weights) for carrier, of_ports in cls.balance_carriers().items()}
        return StageHeatAttribution(
            subject_weights=subject_weights,
            carrier_shares={carrier.value: share for carrier, share in carrier_shares.items() if share is not None},
        )

    @classmethod
    def carrier_share(cls, ports: Sequence[PortEnergy], carrier: lt.EnergyBalanceCarrier, subject_weights: Mapping[str, float]) -> Optional[float]:
        """Return the share of one bought carrier that went into heating, 0 to 1, or None if the ports do not tell.

        A component consumes what it takes minus what it gives back, and one that gives back more than it takes is no
        consumer. Of a device with two useful outputs the part of its net consumption counts that its heat had in what it
        took. For example, a CHP that takes 100 kWh of electricity, 90 of them for its heat, and produces 50 has
        consumed 50 kWh, 45 of them for heat.

        A carrier nobody took in the simulated period has no such share, but its standing charge is billed all the same.
        Then the components that declare to take it decide: gas for a boiler that did not run has the boiler's weight.

        Args:
            ports: The ports of the record, with the heat part of devices with two useful outputs.
            carrier: The carrier as the ports name it.
            subject_weights: Heat subject -> the share of its own cash flows that is a heat cost.

        Returns:
            The share. None when nobody took any and either no component declares to take it, or components of different
                weights do.
        """
        taken: Dict[str, List[PortEnergy]] = {}
        given_in_kwh: Dict[str, float] = {}
        for port in ports:
            if port.carrier is carrier and port.role is lt.EnergyRole.CONSUMPTION:
                taken.setdefault(port.subject, []).append(port)
            elif port.carrier is carrier and port.role is lt.EnergyRole.PRODUCTION:
                given_in_kwh[port.subject] = given_in_kwh.get(port.subject, 0.0) + port.energy_of_simulated_period_in_kwh
        consumed_in_kwh = for_heat_in_kwh = 0.0
        for subject, of_subject in taken.items():
            taken_in_kwh = sum(port.energy_of_simulated_period_in_kwh for port in of_subject)
            net_in_kwh = taken_in_kwh - given_in_kwh.get(subject, 0.0)
            if net_in_kwh <= 0.0 or taken_in_kwh <= 0.0:
                continue
            consumed_in_kwh += net_in_kwh
            into_heat_in_kwh = sum(cls._energy_for_heat_in_kwh(port, subject_weights.get(subject, 0.0)) for port in of_subject)
            for_heat_in_kwh += net_in_kwh * into_heat_in_kwh / taken_in_kwh
        if consumed_in_kwh > 0.0:
            return min(1.0, for_heat_in_kwh / consumed_in_kwh)
        weights = {subject_weights.get(subject, 0.0) for subject in taken}
        return weights.pop() if len(weights) == 1 else None
