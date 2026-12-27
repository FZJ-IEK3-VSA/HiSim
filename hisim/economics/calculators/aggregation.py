"""Discounting and aggregation: from the finished timeline to the KPIs.

It filters, discounts and pivots the allocated timeline and never creates cash flows: per-subject breakdowns, the
heat-cost NPV and levelized cost of heat (`calculators/heat_cost.py`), annualized carrier and port energy context, and
the delivered-heat provenance record. `LifecycleCostResult` exposes the KPIs as cached properties backed by the pure
functions here and the discounting arithmetic on `CashFlowTimeline`.
"""

from __future__ import annotations

from typing import ClassVar, Dict, List, Mapping, Optional

from hisim.contracts.port_energies import MeterEnergy, PortEnergies, PortEnergy
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.annualization import annualize
from hisim.economics.calculators.categories import EngineCategoryRules, nominal_support_from_entries
from hisim.economics.calculators.heat_cost import HeatCostAttribution, HeatCostBasis, HeatCostNpvResult
from hisim.economics.facts import BillingDeterminants
from hisim.economics.result_records import (
    AnnualEnergyQuantities,
    ComponentCostBreakdown,
    LifecycleCo2Result,
    SubjectMetadata,
)
from hisim.economics.timeline import CashFlowTimeline, CostCategory, SubjectKind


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
            every perspective.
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
    subject_metadata: Mapping[str, SubjectMetadata],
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
        subject_metadata: Per-subject asset class and KPI tag metadata; carriers and synthetic subjects are absent.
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
        metadata = subject_metadata.get(subject)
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
            asset_class=metadata.asset_class if metadata else None,
            kpi_tag=metadata.kpi_tag if metadata else None,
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


def derive_heat_cost(
    scoped: CashFlowTimeline,
    heat: HeatCostBasis,
    interest: float,
) -> Optional[HeatCostNpvResult]:
    """Return the discounted heat-cost NPV and counted subjects for a scoped timeline, or None when attribution is unknown.

    Args:
        scoped: The perspective's scoped timeline.
        heat: Port-derived heat-cost attribution basis.
        interest: Nominal discount rate as a fraction.

    Returns:
        A `HeatCostNpvResult` when `heat.is_known`, else None.
    """
    if not heat.is_known:
        return None
    return HeatCostAttribution.heat_cost_npv(scoped, heat, interest)


def levelized_cost_of_heat(
    heat_cost_npv_in_euro: Optional[UncertainValue],
    annual_heat_demand_in_kwh: Optional[float],
    annuity: float,
) -> Optional[UncertainValue]:
    """Return the levelized cost of heat in EUR/kWh, or None when heat cost or annual heat demand is absent.

    Args:
        heat_cost_npv_in_euro: Discounted net present value of heat costs in EUR, or None.
        annual_heat_demand_in_kwh: Annual useful heat delivered in kWh/a, or None/zero.
        annuity: The VDI 2067-1 annuity factor in 1/a.

    Returns:
        `heat_cost_npv_in_euro * (annuity / annual_heat_demand_in_kwh)` in EUR/kWh, or None.
    """
    if heat_cost_npv_in_euro is None or not annual_heat_demand_in_kwh:
        return None
    return heat_cost_npv_in_euro.scale(annuity / annual_heat_demand_in_kwh)
