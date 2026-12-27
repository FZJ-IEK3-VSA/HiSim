"""Discounting and aggregation: from the finished timeline to the KPIs.

It filters, discounts and pivots the allocated timeline and never creates cash flows: scoping to one actor's flows, NPV
and EAC (NPV times the annuity factor), pivots by category, component and payer, the nominal liquidity view and year-1
monthly figure, the levelized cost of heat (heat costs only, `calculators/heat_cost.py`), and the per-subject
breakdowns. The discounting arithmetic lives on
`CashFlowTimeline`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict, FrozenSet, List, Optional, Tuple

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.port_energies import MeterEnergy, PortEnergies, PortEnergy
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.annualization import annualize
from hisim.economics.calculators.categories import EngineCategoryRules
from hisim.economics.calculators.heat_cost import HeatCostAttribution, HeatCostBasis
from hisim.economics.calculators.subsidy_application import nominal_support_from_entries
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope
from hisim.economics.results import AnnualEnergyQuantities, ComponentCostBreakdown, LifecycleCo2Result
from hisim.economics.timeline import Actor, CashFlowTimeline, CostCategory, SubjectKind


@dataclass
class TimelineAggregation:
    """The KPIs derived from one perspective's timeline, copied onto `LifecycleCostResult`.

    Units: `total_npv_in_euro` and every `npv_by_*` value are euro bands discounted to year 0, cost-positive (a
    negative NPV means the variant earns money). `equivalent_annual_cost_in_euro` is the NPV times the VDI 2067-1
    annuity factor, in euro per year; `monthly_equivalent_cost_in_euro` is that over twelve.
    `annual_cost_series_nominal_in_euro` is undiscounted nominal euro per year 0..T (the liquidity view) and
    `monthly_cost_year1_in_euro` its year-1 element over twelve. `heat_cost_npv_in_euro` is the NPV of the heat costs
    alone (`HeatCostAttribution`) and `levelized_cost_of_heat_in_euro_per_kwh` that NPV times the annuity factor over
    the annual heat, in euro per kWh; both None when the heat or the port-derived attribution is unknown. All are scoped
    to `scope_payer` except `npv_by_payer`, which covers every payer for the zero-sum check.
    """

    #: Months per year: the one divisor behind every monthly figure the engine publishes — the
    #: "monthly cost" display figures, the monthly burden view and the warm-rent change.
    #: The engine has no intra-year resolution, so this is a unit conversion of an annual figure
    #: and never a statement about seasonal profiles.
    MONTHS_PER_YEAR: ClassVar[float] = 12.0

    scope_payer: Actor
    total_npv_in_euro: UncertainValue
    equivalent_annual_cost_in_euro: UncertainValue
    monthly_equivalent_cost_in_euro: UncertainValue
    npv_by_category: Dict[CostCategory, UncertainValue]
    npv_by_component: Dict[str, UncertainValue]
    npv_by_payer: Dict[Actor, UncertainValue]
    component_breakdowns: Dict[str, ComponentCostBreakdown]
    annual_cost_series_nominal_in_euro: List[UncertainValue]
    monthly_cost_year1_in_euro: Optional[UncertainValue]
    heat_cost_npv_in_euro: Optional[UncertainValue]
    levelized_cost_of_heat_in_euro_per_kwh: Optional[UncertainValue]
    heat_cost_subjects: Tuple[str, ...] = ()
    heat_subjects: FrozenSet[str] = frozenset()


class DeliveredHeatRecords:
    """The ledger record of the heat the levelized cost of heat divides by.

    The figure is `NPV x annuity / annual heat`; its inputs are the cash-flow entries of the NPV, the discounting
    parameters and this one record. The heat is what `EvaluationInputs.annual_heat_demand` picks: a demand the setup
    declared in the economic context, recorded with the origin its builder states (else as the setup's statement), or
    the useful heat the simulation delivered (rooms plus hot water at the taps), annualized, a SIMULATION_OUTPUT.

    Example: 2400 kWh delivered over a quarter year is ``simulation.useful_heat_delivered`` = 9600.0 kWh/a,
    SIMULATION_OUTPUT, "the heat the rooms received plus the hot water drawn at the taps, annualized from simulated
    fraction 0.2500".
    """

    #: The field of the economic context (`EvaluationInputs`) that declares the heat, and the key of its stated origin.
    DECLARED_FIELD: ClassVar[str] = "annual_heat_demand_in_kwh"
    #: The record's parameter for a declared demand.
    DECLARED_PARAMETER: ClassVar[str] = "economic_context.annual_heat_demand_in_kwh"
    #: The record's parameter for the simulated heat.
    SIMULATED_PARAMETER: ClassVar[str] = "simulation.useful_heat_delivered"
    #: What the simulated record says beside its value.
    SIMULATED_DETAIL: ClassVar[str] = (
        "the heat the rooms received plus the hot water drawn at the taps, annualized from simulated fraction {fraction:.4f}"
    )
    #: The unit of both records: heat per year.
    UNIT: ClassVar[str] = "kWh/a"

    @staticmethod
    def record_of(
        declared_heat_in_kwh: Optional[float],
        annual_heat_in_kwh: Optional[float],
        fraction: float,
        stated: Optional[StatedProvenance] = None,
    ) -> Optional[ParameterProvenance]:
        """Return the record of the heat the figure divides by, or None when no figure is computed.

        Example: ``record_of(None, 9600.0, 0.25)`` is the SIMULATION_OUTPUT record of the class example;
        ``record_of(12000.0, 12000.0, 1.0)`` is ``economic_context.annual_heat_demand_in_kwh`` = 12000.0 kWh/a,
        CONFIG_OVERRIDE "stated in the economic context (annual_heat_demand_in_kwh)".

        Args:
            declared_heat_in_kwh: The demand the setup declared (`EvaluationInputs.annual_heat_demand_in_kwh`), or
                None.
            annual_heat_in_kwh: The heat the figure divides by (`EvaluationInputs.annual_heat_demand()`), in kWh/a.
            fraction: The simulated period fraction the simulated heat was annualized with.
            stated: The origin the builder of the inputs states for a declared demand, or None.

        Returns:
            The record, not yet interned; None when the heat is None or zero, which suppresses the figure.
        """
        if not annual_heat_in_kwh:
            return None
        if declared_heat_in_kwh is not None:
            statement = stated or StatedProvenance(
                ParameterOrigin.CONFIG_OVERRIDE, source_text=f"stated in the economic context ({DeliveredHeatRecords.DECLARED_FIELD})"
            )
            return statement.record(DeliveredHeatRecords.DECLARED_PARAMETER, float(annual_heat_in_kwh), DeliveredHeatRecords.UNIT)
        return ParameterProvenance(
            parameter=DeliveredHeatRecords.SIMULATED_PARAMETER,
            value=float(annual_heat_in_kwh),
            origin=ParameterOrigin.SIMULATION_OUTPUT,
            detail=DeliveredHeatRecords.SIMULATED_DETAIL.format(fraction=fraction),
            unit=DeliveredHeatRecords.UNIT,
        )


def annual_energy_quantities(
    billing: List[BillingDeterminants], simulated_period_fraction: float
) -> Dict[str, AnnualEnergyQuantities]:
    """Return the annualized energy volumes per carrier, for the result object.

    The plausibility panel and the report divide euros by these kWh to show effective prices, which exposes unit
    mix-ups. Volumes of the same carrier billed by several meters add up, as every other reading of those records does.
    The division uses the `guard_zero` divisor of `calculators/annualization.py`.

    Args:
        billing: The run's billing determinants per carrier over the simulated period.
        simulated_period_fraction: Simulated share of a year, dimensionless.

    Returns:
        Volumes in kWh per year keyed by `EnergyCarrier.value` (the carrier's timeline subject name); the same for
            every
        perspective.
    """
    quantities: Dict[str, AnnualEnergyQuantities] = {}
    for determinants in billing:
        carried = quantities.get(determinants.carrier.value)
        quantities[determinants.carrier.value] = AnnualEnergyQuantities(
            bought_in_kwh=(carried.bought_in_kwh if carried is not None else 0.0)
            + annualize(
                determinants.energy_bought_in_kwh, simulated_period_fraction, guard_zero=True
            ),
            sold_in_kwh=(carried.sold_in_kwh if carried is not None else 0.0)
            + annualize(
                determinants.energy_sold_in_kwh, simulated_period_fraction, guard_zero=True
            ),
        )
    return quantities


def annual_port_energies(
    port_energies: Optional[PortEnergies], simulated_period_fraction: float
) -> Optional[PortEnergies]:
    """Return the port record with every port and meter energy scaled to kWh per year, or None.

    The household electricity balance compares device ports and meter exchanges against the billed carrier
    quantities, so both use the identical annualization divisor (`guard_zero` of `calculators/annualization.py`).
    Per-step series stay out of the annualized record.

    Args:
        port_energies: Declared ports, fluid-loop tags and meter exchanges over the simulated period, or None.
        simulated_period_fraction: Simulated share of a year, dimensionless.

    Returns:
        A `PortEnergies` record in kWh per year, or None when `port_energies` is None.
    """
    if port_energies is None:
        return None
    return PortEnergies(
        ports=tuple(
            PortEnergy(
                subject=port.subject,
                port=port.port,
                role=port.role,
                carrier=port.carrier,
                environment=port.environment,
                peer=port.peer,
                peer_kind=port.peer_kind,
                energy_of_simulated_period_in_kwh=annualize(
                    port.energy_of_simulated_period_in_kwh, simulated_period_fraction, guard_zero=True
                ),
                energy_per_step_in_kwh=None,
                heat_energy_of_simulated_period_in_kwh=(
                    None
                    if port.heat_energy_of_simulated_period_in_kwh is None
                    else annualize(
                        port.heat_energy_of_simulated_period_in_kwh, simulated_period_fraction, guard_zero=True
                    )
                ),
            )
            for port in port_energies.ports
        ),
        loop_tags=port_energies.loop_tags,
        meters=tuple(
            MeterEnergy(
                meter=meter.meter,
                carrier=meter.carrier,
                import_output=meter.import_output,
                export_output=meter.export_output,
                import_of_simulated_period_in_kwh=annualize(
                    meter.import_of_simulated_period_in_kwh, simulated_period_fraction, guard_zero=True
                ),
                export_of_simulated_period_in_kwh=annualize(
                    meter.export_of_simulated_period_in_kwh, simulated_period_fraction, guard_zero=True
                ),
                agrees=meter.agrees,
            )
            for meter in port_energies.meters
        ),
    )


def build_breakdowns(
    scoped: CashFlowTimeline,
    facts_by_subject: Dict[str, ComponentCostFacts],
    co2_result: LifecycleCo2Result,
    interest: float,
    annuity: float,
    horizon: int,
) -> Dict[str, ComponentCostBreakdown]:
    """Return one `ComponentCostBreakdown` per subject, pivoted from the scoped timeline.

    Every breakdown filters the same timeline, so the per-subject NPVs sum exactly to the perspective's total and
    stacked bars add up. `investment_gross_in_euro` is the year-0 cost before support; `subsidies_nominal_in_euro` sums
    the subject's SUBSIDY entries undiscounted and `subsidies_npv_in_euro` discounts them. Carriers are subjects too: a
    carrier gets operational CO2, a component only embodied CO2.

    Args:
        scoped: The timeline filtered to the perspective's payer scope.
        facts_by_subject: Declared cost facts per component subject, for the asset class and KPI tag; carriers get
            None.
        co2_result: Finished CO2 accounting, for each subject's lifecycle mass in kg.
        interest: Nominal discount rate as a fraction.
        annuity: The VDI 2067-1 annuity factor for this horizon and rate, in 1/a.
        horizon: Observation period T in years; the nominal annual series has T + 1 entries.

    Returns:
        The breakdowns keyed by subject name, in the timeline's first-appearance order so charts and CSV rows are
            stable.
    """
    breakdowns: Dict[str, ComponentCostBreakdown] = {}
    for subject in scoped.subjects():
        subject_timeline = scoped.filtered(lambda entry, _subject=subject: entry.subject == _subject)
        npv_by_category = dict(subject_timeline.npv_by(interest, lambda entry: entry.category))
        total = subject_timeline.npv(interest)
        facts = facts_by_subject.get(subject)
        kind = SubjectKind.COMPONENT
        for entry in subject_timeline.entries:
            kind = entry.subject_kind
            break
        investment_gross = UncertainValue.sum(
            entry.amount_in_euro
            for entry in subject_timeline.entries
            if entry.year == 0 and entry.category in EngineCategoryRules.BREAKDOWN_INVESTMENT_GROSS_CATEGORIES
        )
        subsidies_nominal = nominal_support_from_entries(subject_timeline.entries)
        subsidies_npv = npv_by_category.get(CostCategory.SUBSIDY, UncertainValue.exact(0.0)).as_revenue()
        operational_co2 = (
            co2_result.operational_co2_by_carrier_in_kg.get(subject, 0.0) if kind == SubjectKind.CARRIER else 0.0
        )
        breakdowns[subject] = ComponentCostBreakdown(
            subject=subject,
            subject_kind=kind,
            asset_class=facts.asset_class if facts else None,
            kpi_tag=facts.kpi_tag if facts else None,
            npv_by_category=npv_by_category,
            total_npv_in_euro=total,
            equivalent_annual_cost_in_euro=total.scale(annuity),
            investment_gross_in_euro=investment_gross,
            subsidies_nominal_in_euro=subsidies_nominal,
            subsidies_npv_in_euro=subsidies_npv,
            annual_cost_series_nominal_in_euro=subject_timeline.nominal_annual_series(horizon),
            lifecycle_co2_in_kg=co2_result.embodied_by_subject_in_kg.get(subject, 0.0) + operational_co2,
        )
    return breakdowns


def aggregate_timeline(
    timeline: CashFlowTimeline,
    actor_scope: ActorScope,
    facts_by_subject: Dict[str, ComponentCostFacts],
    co2_result: LifecycleCo2Result,
    parameters: EconomicParameters,
    heat: HeatCostBasis,
) -> TimelineAggregation:
    """Derive the perspective's KPIs from the allocated timeline.

    The last step of an evaluation and the only evaluation step that discounts the timeline into KPIs. `npv_by_payer` is
    taken on the full timeline, so both sides of the landlord/tenant split are visible; everything else on the timeline
    scoped with `CashFlowTimeline.scoped_to`, the same scoping `explain` uses. The levelized cost of heat is
    `heat_cost_npv * annuity / annual heat`, counting heat costs only (`HeatCostAttribution`).

    Args:
        timeline: The finished, payer-allocated timeline.
        actor_scope: Whose flows the perspective reports; SYSTEM means all.
        facts_by_subject: Declared cost facts per component subject, passed to :func:`build_breakdowns`.
        co2_result: Finished CO2 accounting, passed to :func:`build_breakdowns`.
        parameters: Economic parameters; supply the interest rate, the horizon and the annuity factor.
        heat: The delivered heat and port-derived heat-cost attribution (`HeatCostBasis`); unknown attribution or zero
            heat suppresses the LCOH figure.

    Returns:
        A `TimelineAggregation`.
    """
    interest = parameters.interest_rate
    horizon = parameters.observation_period_in_years
    npv_by_payer = dict(timeline.npv_by(interest, lambda entry: entry.payer))

    # The perspective reports the scope actor's flows (SYSTEM = everything). One definition of
    # scoping, on the timeline itself, so `explain` cannot disagree with the KPI.
    scope_actor = actor_scope.to_actor()
    scoped = timeline.scoped_to(scope_actor)

    total_npv = scoped.npv(interest)
    annuity = parameters.annuity_factor()
    npv_by_category = dict(scoped.npv_by(interest, lambda entry: entry.category))
    npv_by_component = dict(scoped.npv_by(interest, lambda entry: entry.subject))
    annual_series = scoped.nominal_annual_series(horizon)
    monthly_year1 = (
        annual_series[1].scale(1.0 / TimelineAggregation.MONTHS_PER_YEAR) if len(annual_series) > 1 else None
    )

    equivalent_annual_cost = total_npv.scale(annuity)

    heat_cost_npv: Optional[UncertainValue] = None
    heat_cost_subjects: Tuple[str, ...] = ()
    levelized: Optional[UncertainValue] = None
    if heat.is_known:
        heat_result = HeatCostAttribution.heat_cost_npv(scoped, heat, interest)
        heat_cost_npv = heat_result.heat_cost_npv_in_euro
        heat_cost_subjects = heat_result.counted_subjects
        if heat.annual_heat_demand_in_kwh:
            levelized = heat_cost_npv.scale(annuity / heat.annual_heat_demand_in_kwh)

    return TimelineAggregation(
        scope_payer=scope_actor,
        total_npv_in_euro=total_npv,
        equivalent_annual_cost_in_euro=equivalent_annual_cost,
        monthly_equivalent_cost_in_euro=equivalent_annual_cost.scale(1.0 / TimelineAggregation.MONTHS_PER_YEAR),
        npv_by_category=npv_by_category,
        npv_by_component=npv_by_component,
        npv_by_payer=npv_by_payer,
        component_breakdowns=build_breakdowns(
            scoped, facts_by_subject, co2_result, interest, annuity, horizon
        ),
        annual_cost_series_nominal_in_euro=annual_series,
        monthly_cost_year1_in_euro=monthly_year1,
        heat_cost_npv_in_euro=heat_cost_npv,
        levelized_cost_of_heat_in_euro_per_kwh=levelized,
        heat_cost_subjects=heat_cost_subjects,
        heat_subjects=heat.heat_subjects,
    )
