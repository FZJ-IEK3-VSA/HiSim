"""Which cash flows are heat costs: the numerator of the levelized cost of heat (LCOH), read from energy ports.

The LCOH is the net present value of an evaluation's heat costs, annualized and divided by its annual delivered heat
(rooms plus hot water). It counts heat costs only, by owner decisions of 2026-11-13, 2026-11-25 (D1, D3 of
``roadmap/economics_on_energy_ports_spec.md``) and 2026-12-26 (Option B on ``hisim-lcoh-heat-costs-only-9f07``):

- **Heat subjects**: components that declare a ``PRODUCTION`` or ``STORED_CHANGE`` port of a heat carrier
  (``SPACE_HEATING_HEAT`` or ``DOMESTIC_HOT_WATER_HEAT``) or tag a heat fluid loop. Pure heat subjects count at 1.0;
  multi-output devices (CHP producing heat + electricity; reversible heat pumps / air conditioners heating + cooling)
  count by their stage useful-output heat share ``H / (H + O)`` (D3).
- **Priced carriers**: each priced carrier's charges (working, standing, capacity and CO2 price, excluding feed-in
  revenue) count by the carrier's heat share: heat subjects' net consumption of the carrier divided by all consumers'
  net consumption. For electricity, this allocates the net electricity bill after PV self-consumption and the
  electricity standing charge proportionally by ``heating_electricity_kwh / total_electricity_consumption_kwh`` so PV
  visibly improves heat-pump LCOH while leaving a gas-boiler house's LCOH unchanged (Option B).
- **Excluded**: appliance electricity, EV charging, cooling-only devices, PV, batteries, feed-in revenue, building
  envelope, meters, loan flows, replacement reserve and macroeconomic CO2 damage.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from hisim import loadtypes as lt
from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.port_energies import MeterEnergy, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import heat_flows
from hisim.economics.heat_flows import HeatFlowRules
from hisim.economics.timeline import CashFlowTimeline, CostCategory, SubjectKind, discount_factor


@dataclass(frozen=True)
class StageHeatAttribution:
    """One simulation stage's port-derived heat attribution: heat subjects and per-carrier heat shares.

    Attributes:
        subject_weights: Heat subject name -> share of its own cash flows that is heat cost, dimensionless in [0, 1].
            Pure heat subjects have weight 1.0; multi-output heat devices (CHP, reversible heat pump / air conditioner)
            have their stage useful-output heat share ``H / (H + O)`` (D3). Non-heat subjects are absent.
        carrier_shares: Timeline carrier subject name (``EnergyCarrier.value``) -> share of that carrier's bill that is
            heat cost, dimensionless in [0, 1]. Export revenue subjects are absent (weight 0).
    """

    subject_weights: Mapping[str, float]
    carrier_shares: Mapping[str, float]


@dataclass(frozen=True)
class HeatCostBasis:
    """What the levelized cost of heat of one evaluation needs besides its timeline.

    Attributes:
        annual_heat_demand_in_kwh: Annual useful heat the figure divides by, in kWh/a; for a staged plan the
            equivalent annual heat of its horizon. None or zero suppresses the figure.
        subject_weights_by_year: For each year 0..T, heat subject name -> weight in [0, 1]. None when the attribution
            is unknown (no port record or a meter disagrees with its ports), which suppresses the figure.
        carrier_shares_by_year: For each year 0..T, timeline carrier subject name -> heat share in [0, 1]. None when
            unknown.
        fallback_subject_weights: Union of heat subject weights across the evaluation's stage(s) (G8), used when a heat
            subject books a flow in a year whose active stage did not simulate it (e.g. a reference boiler removed or
            replaced in a later stage).
    """

    annual_heat_demand_in_kwh: Optional[float]
    subject_weights_by_year: Optional[Tuple[Mapping[str, float], ...]]
    carrier_shares_by_year: Optional[Tuple[Mapping[str, float], ...]]
    fallback_subject_weights: Mapping[str, float] = field(default_factory=dict)

    @property
    def heat_subjects(self) -> FrozenSet[str]:
        """Return every component subject recognized as a heat subject across the evaluation."""
        subjects = set(self.fallback_subject_weights)
        if self.subject_weights_by_year is not None:
            for by_subject in self.subject_weights_by_year:
                subjects.update(by_subject)
        return frozenset(subjects)

    @property
    def is_known(self) -> bool:
        """Whether the heat-cost attribution is known (port records were complete)."""
        return self.subject_weights_by_year is not None and self.carrier_shares_by_year is not None

    @classmethod
    def unknown(cls, annual_heat_demand_in_kwh: Optional[float] = None) -> "HeatCostBasis":
        """Return a heat-cost basis with unknown port-derived attribution, which suppresses LCOH."""
        return cls(
            annual_heat_demand_in_kwh=annual_heat_demand_in_kwh,
            subject_weights_by_year=None,
            carrier_shares_by_year=None,
        )

    def to_json(self) -> Dict[str, Any]:
        """Serialize the heat-cost basis for ``lifecycle_costs.json`` so LCOH recomputes identically on reload."""
        return {
            "annual_heat_demand_in_kwh": self.annual_heat_demand_in_kwh,
            "subject_weights_by_year": (
                None if self.subject_weights_by_year is None else [dict(year) for year in self.subject_weights_by_year]
            ),
            "carrier_shares_by_year": (
                None if self.carrier_shares_by_year is None else [dict(year) for year in self.carrier_shares_by_year]
            ),
            "fallback_subject_weights": dict(self.fallback_subject_weights),
        }

    @classmethod
    def from_json(cls, raw: Optional[Mapping[str, Any]]) -> "HeatCostBasis":
        """Rebuild a `HeatCostBasis` from its stored JSON form; None yields an unknown basis."""
        if raw is None:
            return cls.unknown()
        demand = raw.get("annual_heat_demand_in_kwh")
        raw_subjects = raw.get("subject_weights_by_year")
        raw_carriers = raw.get("carrier_shares_by_year")
        raw_fallback = raw.get("fallback_subject_weights") or {}
        return cls(
            annual_heat_demand_in_kwh=None if demand is None else float(demand),
            subject_weights_by_year=(
                None
                if raw_subjects is None
                else tuple({str(subject): float(weight) for subject, weight in year.items()} for year in raw_subjects)
            ),
            carrier_shares_by_year=(
                None
                if raw_carriers is None
                else tuple({str(carrier): float(share) for carrier, share in year.items()} for year in raw_carriers)
            ),
            fallback_subject_weights={str(subject): float(weight) for subject, weight in raw_fallback.items()},
        )

    @classmethod
    def for_single_stage(
        cls,
        annual_heat_demand_in_kwh: Optional[float],
        port_energies: Optional[PortEnergies],
        horizon: int,
    ) -> "HeatCostBasis":
        """Build the heat-cost basis for a single-stage evaluation over years 0..horizon."""
        attribution = HeatCostAttribution.of_stage(port_energies)
        if attribution is None:
            return cls(
                annual_heat_demand_in_kwh=annual_heat_demand_in_kwh,
                subject_weights_by_year=None,
                carrier_shares_by_year=None,
            )
        years = horizon + 1
        return cls(
            annual_heat_demand_in_kwh=annual_heat_demand_in_kwh,
            subject_weights_by_year=(attribution.subject_weights,) * years,
            carrier_shares_by_year=(attribution.carrier_shares,) * years,
            fallback_subject_weights=attribution.subject_weights,
        )

    @classmethod
    def for_staged_plan(
        cls,
        annual_heat_demand_in_kwh: Optional[float],
        stage_port_energies: Sequence[Optional[PortEnergies]],
        active_by_year: Sequence[int],
        installed_by_year: Sequence[int],
        in_period_indices: Sequence[int],
        increment_bases: Mapping[str, str] = MappingProxyType({}),
    ) -> "HeatCostBasis":
        """Build the heat-cost basis for a staged plan across its horizon years 0..T.

        Heat subjects are united across every stage starting within the horizon (G8). In each year ``y``, carrier
        shares come from the active stage ``active_by_year[y]``; component weights prefer ``active_by_year[y]``, then
        ``installed_by_year[y]``, then the union fallback. Any increment subject inherits its base subject's weight.
        """
        by_stage: Dict[int, StageHeatAttribution] = {}
        for index in in_period_indices:
            attribution = HeatCostAttribution.of_stage(stage_port_energies[index])
            if attribution is None:
                return cls(
                    annual_heat_demand_in_kwh=annual_heat_demand_in_kwh,
                    subject_weights_by_year=None,
                    carrier_shares_by_year=None,
                )
            by_stage[index] = attribution

        fallback: Dict[str, float] = {}
        for index in in_period_indices:
            fallback.update(by_stage[index].subject_weights)
        for increment, base in increment_bases.items():
            if base in fallback:
                fallback[increment] = fallback[base]

        subject_weights_by_year: List[Mapping[str, float]] = []
        carrier_shares_by_year: List[Mapping[str, float]] = []
        for active_index, installed_index in zip(active_by_year, installed_by_year, strict=True):
            active_attr = by_stage[active_index]
            installed_attr = by_stage[installed_index]
            merged_subjects: Dict[str, float] = {**installed_attr.subject_weights, **active_attr.subject_weights}
            for increment, base in increment_bases.items():
                if base in merged_subjects:
                    merged_subjects[increment] = merged_subjects[base]
            subject_weights_by_year.append(merged_subjects)
            carrier_shares_by_year.append(active_attr.carrier_shares)

        return cls(
            annual_heat_demand_in_kwh=annual_heat_demand_in_kwh,
            subject_weights_by_year=tuple(subject_weights_by_year),
            carrier_shares_by_year=tuple(carrier_shares_by_year),
            fallback_subject_weights=fallback,
        )


@dataclass(frozen=True)
class HeatCostNpvResult:
    """The heat-cost NPV and the subjects whose entries entered it with non-zero weight."""

    heat_cost_npv_in_euro: UncertainValue
    counted_subjects: Tuple[str, ...]


class HeatCostAttribution:
    """Port-based rules deciding which cash flows are heat costs and with what weight."""

    #: Mapping from every priced balance carrier (``EnergyPort.METERED_CARRIERS``) to its timeline carrier subject
    #: (``EnergyCarrier.value``). Bridges the spelling difference ``DISTRICT_HEAT`` vs ``DISTRICT_HEATING`` until
    #: ``hisim-economics-ports-25a0.5`` merges the enums.
    CARRIER_TIMELINE_SUBJECT: ClassVar[Mapping[lt.EnergyBalanceCarrier, str]] = MappingProxyType(
        {
            lt.EnergyBalanceCarrier.ELECTRICITY: EnergyCarrier.ELECTRICITY.value,
            lt.EnergyBalanceCarrier.NATURAL_GAS: EnergyCarrier.NATURAL_GAS.value,
            lt.EnergyBalanceCarrier.HEATING_OIL: EnergyCarrier.HEATING_OIL.value,
            lt.EnergyBalanceCarrier.PELLETS: EnergyCarrier.PELLETS.value,
            lt.EnergyBalanceCarrier.WOOD_CHIPS: EnergyCarrier.WOOD_CHIPS.value,
            lt.EnergyBalanceCarrier.HYDROGEN: EnergyCarrier.HYDROGEN.value,
            lt.EnergyBalanceCarrier.DIESEL: EnergyCarrier.DIESEL.value,
            lt.EnergyBalanceCarrier.DISTRICT_HEAT: EnergyCarrier.DISTRICT_HEATING.value,
        }
    )

    @staticmethod
    def disagreeing_meters(port_energies: PortEnergies) -> Tuple[MeterEnergy, ...]:
        """Return every priced-carrier meter whose published exchange disagrees with the declared ports.

        By the completeness rule (``roadmap/economics_on_energy_ports_spec.md`` §3), a disagreeing meter means an
        undeclared consumer or producer moved energy, so no carrier heat share can be known.
        """
        return tuple(
            meter
            for meter in port_energies.meters
            if meter.carrier in EnergyPort.METERED_CARRIERS and not meter.agrees
        )

    @classmethod
    def completeness_problems(cls, port_energies: PortEnergies) -> Tuple[Tuple[str, str], ...]:
        """Return ``(meter_name, reason)`` for every priced-carrier meter disagreeing with declared ports."""
        return tuple(
            (
                meter.meter,
                f"Meter {meter.meter} for {meter.carrier.name} disagrees with the declared energy ports "
                "(completeness rule): an undeclared consumer or producer moved energy, so the carrier's "
                "heat share for the levelized cost of heat cannot be known.",
            )
            for meter in cls.disagreeing_meters(port_energies)
        )

    @staticmethod
    def _is_heat_output_port(port: PortEnergy) -> bool:
        """Whether ``port`` delivers useful heat out of its component."""
        return port.role is lt.EnergyRole.PRODUCTION and port.carrier in HeatFlowRules.HEAT_CARRIERS

    @staticmethod
    def _is_other_useful_output_port(port: PortEnergy) -> bool:
        """Whether ``port`` is a non-heat useful output of a multi-output heat device (D3): electricity or cooling."""
        if port.role is lt.EnergyRole.PRODUCTION and port.carrier is lt.EnergyBalanceCarrier.ELECTRICITY:
            return True
        return port.role is lt.EnergyRole.CONSUMPTION and port.carrier is lt.EnergyBalanceCarrier.COOLING

    @classmethod
    def _useful_output_split(
        cls,
        ports_of_subject: Sequence[PortEnergy],
    ) -> Tuple[float, Optional[np.ndarray]]:
        """Return ``(stage_share, per_step_share)`` for one heat subject under D3.

        Pure heat subjects (no electricity production and no cooling moved) have ``stage_share == 1.0`` and
        ``per_step_share is None``. Multi-output devices (CHP, reversible heat pump / air conditioner) compute
        ``stage_share = H / (H + O)`` (1.0 when total useful output is 0) and, when every useful-output port carries
        its per-step array, ``s_t = H_t / (H_t + O_t)`` with standby steps (``H_t + O_t == 0``) falling back to
        ``stage_share``.
        """
        heat_ports = [port for port in ports_of_subject if cls._is_heat_output_port(port)]
        other_ports = [port for port in ports_of_subject if cls._is_other_useful_output_port(port)]
        if not other_ports:
            return 1.0, None
        other_total = sum(max(0.0, port.energy_of_simulated_period_in_kwh) for port in other_ports)
        other_has_steps = any(
            port.energy_per_step_in_kwh is not None and bool(np.any(port.energy_per_step_in_kwh > 0.0))
            for port in other_ports
        )
        if other_total <= 0.0 and not other_has_steps:
            return 1.0, None
        heat_total = sum(max(0.0, port.energy_of_simulated_period_in_kwh) for port in heat_ports)
        useful_total = heat_total + other_total
        stage_share = (heat_total / useful_total) if useful_total > 0.0 else 1.0

        useful_ports = [*heat_ports, *other_ports]
        if not all(port.energy_per_step_in_kwh is not None for port in useful_ports):
            return stage_share, None
        first_array = useful_ports[0].energy_per_step_in_kwh
        assert first_array is not None
        n_steps = len(first_array)
        heat_steps = np.zeros(n_steps, dtype=float)
        for port in heat_ports:
            assert port.energy_per_step_in_kwh is not None
            heat_steps = heat_steps + np.maximum(0.0, port.energy_per_step_in_kwh)
        other_steps = np.zeros(n_steps, dtype=float)
        for port in other_ports:
            assert port.energy_per_step_in_kwh is not None
            other_steps = other_steps + np.maximum(0.0, port.energy_per_step_in_kwh)
        useful_steps = heat_steps + other_steps
        positive = useful_steps > 0.0
        safe_denominator = np.where(positive, useful_steps, 1.0)
        per_step_share = np.where(positive, heat_steps / safe_denominator, stage_share)
        return stage_share, per_step_share

    @classmethod
    def with_heat_attribution(cls, port_energies: PortEnergies) -> PortEnergies:
        """Return ``port_energies`` with per-port heat energy populated from per-step arrays where available.

        Called at extraction (``bridge.build_evaluation_inputs``) while per-step arrays are still in memory so
        ``economic_inputs.json`` persists the per-step D3 split for re-pricing without writing full-year arrays.
        Records without per-step arrays are returned unchanged.
        """
        subjects = heat_flows.heat_subjects(port_energies)
        if not subjects:
            return port_energies
        ports_by_subject: Dict[str, List[PortEnergy]] = {}
        for port in port_energies.ports:
            ports_by_subject.setdefault(port.subject, []).append(port)

        splits: Dict[str, Tuple[float, Optional[np.ndarray]]] = {
            subject: cls._useful_output_split(ports_by_subject.get(subject, ()))
            for subject in subjects
        }
        updated_ports: List[PortEnergy] = []
        changed = False
        for port in port_energies.ports:
            if (
                port.subject in subjects
                and port.role is lt.EnergyRole.CONSUMPTION
                and port.carrier in EnergyPort.METERED_CARRIERS
                and port.heat_energy_of_simulated_period_in_kwh is None
                and port.energy_per_step_in_kwh is not None
            ):
                stage_share, per_step_share = splits[port.subject]
                if per_step_share is not None:
                    heat_kwh = float(np.sum(per_step_share * port.energy_per_step_in_kwh))
                else:
                    heat_kwh = stage_share * port.energy_of_simulated_period_in_kwh
                updated_ports.append(replace(port, heat_energy_of_simulated_period_in_kwh=heat_kwh))
                changed = True
            else:
                updated_ports.append(port)
        if not changed:
            return port_energies
        return replace(port_energies, ports=tuple(updated_ports))

    @classmethod
    def _port_heat_consumption_in_kwh(
        cls,
        port: PortEnergy,
        stage_share: float,
        per_step_share: Optional[np.ndarray],
    ) -> float:
        """Return the portion of one priced-carrier consumption port attributed to heat, in kWh."""
        if port.heat_energy_of_simulated_period_in_kwh is not None:
            return port.heat_energy_of_simulated_period_in_kwh
        if per_step_share is not None and port.energy_per_step_in_kwh is not None:
            return float(np.sum(per_step_share * port.energy_per_step_in_kwh))
        return stage_share * port.energy_of_simulated_period_in_kwh

    @classmethod
    def of_stage(cls, port_energies: Optional[PortEnergies]) -> Optional[StageHeatAttribution]:
        """Compute one stage's heat-subject weights and per-carrier heat shares from its port record.

        Returns None when ``port_energies`` is None or when any priced-carrier meter disagrees with the declared ports
        (completeness rule).
        """
        if port_energies is None:
            return None
        if cls.disagreeing_meters(port_energies):
            return None

        subjects = heat_flows.heat_subjects(port_energies)
        ports_by_subject: Dict[str, List[PortEnergy]] = {}
        for port in port_energies.ports:
            ports_by_subject.setdefault(port.subject, []).append(port)

        splits: Dict[str, Tuple[float, Optional[np.ndarray]]] = {
            subject: cls._useful_output_split(ports_by_subject.get(subject, ()))
            for subject in subjects
        }
        subject_weights: Dict[str, float] = {subject: splits[subject][0] for subject in sorted(subjects)}

        # Per priced carrier: group net consumption by subject (consumption minus production; consumers only).
        total_by_carrier: Dict[lt.EnergyBalanceCarrier, float] = {}
        heat_by_carrier: Dict[lt.EnergyBalanceCarrier, float] = {}
        for subject, subject_ports in ports_by_subject.items():
            by_carrier: Dict[lt.EnergyBalanceCarrier, List[PortEnergy]] = {}
            for port in subject_ports:
                if port.carrier in EnergyPort.METERED_CARRIERS and port.role in (
                    lt.EnergyRole.CONSUMPTION,
                    lt.EnergyRole.PRODUCTION,
                ):
                    by_carrier.setdefault(port.carrier, []).append(port)
            for carrier, carrier_ports in by_carrier.items():
                consumption_kwh = sum(
                    port.energy_of_simulated_period_in_kwh
                    for port in carrier_ports
                    if port.role is lt.EnergyRole.CONSUMPTION
                )
                production_kwh = sum(
                    port.energy_of_simulated_period_in_kwh
                    for port in carrier_ports
                    if port.role is lt.EnergyRole.PRODUCTION
                )
                net_kwh = consumption_kwh - production_kwh
                if net_kwh <= 0.0:
                    continue
                total_by_carrier[carrier] = total_by_carrier.get(carrier, 0.0) + net_kwh
                if subject in splits:
                    stage_share, per_step_share = splits[subject]
                    heat_cons_kwh = sum(
                        cls._port_heat_consumption_in_kwh(port, stage_share, per_step_share)
                        for port in carrier_ports
                        if port.role is lt.EnergyRole.CONSUMPTION
                    )
                    heat_net_kwh = max(0.0, min(net_kwh, heat_cons_kwh))
                    heat_by_carrier[carrier] = heat_by_carrier.get(carrier, 0.0) + heat_net_kwh

        carrier_shares: Dict[str, float] = {}
        for carrier, timeline_subject in cls.CARRIER_TIMELINE_SUBJECT.items():
            total_kwh = total_by_carrier.get(carrier, 0.0)
            if total_kwh > 0.0:
                carrier_shares[timeline_subject] = heat_by_carrier.get(carrier, 0.0) / total_kwh
            else:
                carrier_shares[timeline_subject] = 0.0

        return StageHeatAttribution(
            subject_weights=subject_weights,
            carrier_shares=carrier_shares,
        )

    @classmethod
    def entry_weight(
        cls,
        subject: str,
        subject_kind: SubjectKind,
        category: CostCategory,
        year: int,
        basis: HeatCostBasis,
    ) -> float:
        """Return the dimensionless weight in [0, 1] of one timeline entry in the heat-cost numerator.

        Feed-in revenue is never a heat cost (Option B: PV benefits heat via the reduced net electricity bill, not
        export revenue). Carrier charges use ``basis.carrier_shares_by_year[year]``; component cash flows use
        ``basis.subject_weights_by_year[year]`` with fallback to ``basis.fallback_subject_weights`` (G8).
        """
        if not basis.is_known:
            return 0.0
        if category is CostCategory.FEED_IN_REVENUE:
            return 0.0
        assert basis.subject_weights_by_year is not None and basis.carrier_shares_by_year is not None
        if subject_kind is SubjectKind.CARRIER:
            return basis.carrier_shares_by_year[year].get(subject, 0.0)
        year_weights = basis.subject_weights_by_year[year]
        if subject in year_weights:
            return year_weights[subject]
        return basis.fallback_subject_weights.get(subject, 0.0)

    @classmethod
    def heat_cost_npv(
        cls,
        timeline: CashFlowTimeline,
        basis: HeatCostBasis,
        interest_rate: float,
    ) -> HeatCostNpvResult:
        """Return the discounted net present value of the heat costs on a scoped timeline, and the subjects counted.

        Every entry is weighted by :meth:`entry_weight` and discounted from its year to year 0, slot by slot, as
        ``CashFlowTimeline.npv`` discounts.

        Args:
            timeline: The perspective's scoped timeline.
            basis: Known heat-cost attribution for the evaluation's horizon.
            interest_rate: Nominal discount rate as a fraction.

        Returns:
            ``HeatCostNpvResult`` with the discounted NPV band and the distinct subjects that entered with weight > 0,
            in first-appearance order.
        """
        total = UncertainValue.exact(0.0)
        counted: List[str] = []
        seen = set()
        for entry in timeline.entries:
            weight = cls.entry_weight(entry.subject, entry.subject_kind, entry.category, entry.year, basis)
            if weight <= 0.0:
                continue
            total = total + entry.amount_in_euro.scale(weight * discount_factor(interest_rate, entry.year))
            if entry.subject not in seen:
                seen.add(entry.subject)
                counted.append(entry.subject)
        return HeatCostNpvResult(heat_cost_npv_in_euro=total, counted_subjects=tuple(counted))
