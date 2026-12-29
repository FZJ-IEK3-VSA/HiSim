"""Scale quantities from a partially simulated year up to a full year.

Everything the engine projects over the horizon is a per-year figure, so simulated quantities are extrapolated linearly
by the simulated period fraction (simulated seconds divided by the seconds of a full year, in (0, 1]). Example: 120 kWh
over a quarter year becomes 480 kWh/a. The energy bills of `calculators/energy.py` annualize without a guard, after
`check_simulated_period_fraction` has rejected a non-positive fraction; the sold energy per-kWh subsidies are paid on
(`annual_energy_sold`) and the KPI figures of `calculators/aggregation.py` pass ``guard_zero=True``, which clamps the
fraction to a tiny floor first.
"""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar, Dict, Iterable, Optional

from hisim import log
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDataError
from hisim.economics.facts import BillingDeterminants


class AnnualizationConstants:
    """Numeric bounds of the annualization rules.

    `ZERO_GUARD` is a floor on the divisor used by the subsidy call site, not a meaningful fraction.
    """

    #: Lower bound the subsidy call site clamps the fraction to before dividing (see module docstring).
    ZERO_GUARD = 1e-9


class PricedPeriod:
    """How long a run with lifecycle costs may simulate: one year at most, a leap year included.

    The limit counts days, not calendar years. The cost model takes 365 days as a full year and books a run of 366 days
    as one year too, without scaling it down.
    """

    _LONGEST: ClassVar[timedelta] = timedelta(days=366)

    @classmethod
    def require(cls, duration: timedelta) -> None:
        """Refuse a run longer than a year.

        The cost model takes the energy of the run as the energy of one year and scales a shorter run up to it. It has
        no rule for a second simulated year. For example, 730 days are refused, 366 days are not. ``SimulationParameters``
        refuses every window beyond one calendar year, so only a caller with parameters of its own gets here with more.

        Args:
            duration: The time the run simulates.

        Raises:
            CostDataError: If the run simulates more than 366 days.
        """
        if duration > cls._LONGEST:
            # 15 digits, because a run one second over the limit must not read as "366 days".
            raise CostDataError(
                f"The run simulates {duration / timedelta(days=1):.15g} days and asks for lifecycle costs, which are computed from the energy of "
                f"one year ({cls._LONGEST.days} days at most). Shorten the simulated time to one calendar year at most."
            )


class SimulatedEnergyRecords:
    """The ledger records of the energy a carrier bought and sold in the simulation, annualized, and of its billed peak.

    A bill, a feed-in revenue and a per-kWh (OPERATIONAL) subsidy are computed from the annualized energy, so each cites
    its record; built in one place, the records of the same energy intern to one id. Example: 2500 kWh sold over a
    whole year is ``simulation.ELECTRICITY.energy_sold`` = 2500.0 kWh/a, SIMULATION_OUTPUT, "annualized from simulated
    fraction 1.0000". A capacity charge is priced on a peak power, which is not annualized (`billed_peak`).
    """

    #: What every record says beside its value: the fraction it was annualized with.
    DETAIL: ClassVar[str] = "annualized from simulated fraction {fraction:.4f}"
    #: The unit of every record: energy per year, as it is annualized.
    UNIT: ClassVar[str] = "kWh/a"

    @staticmethod
    def bought(carrier: EnergyCarrier, annual_energy_in_kwh: float, fraction: float) -> ParameterProvenance:
        """Return the record of the energy a carrier bought a year, ``simulation.<carrier>.energy_bought`` in kWh/a."""
        return SimulatedEnergyRecords._record(carrier, "energy_bought", annual_energy_in_kwh, fraction)

    @staticmethod
    def sold(carrier: EnergyCarrier, annual_energy_in_kwh: float, fraction: float) -> ParameterProvenance:
        """Return the record of the energy a carrier sold a year, ``simulation.<carrier>.energy_sold`` in kWh/a."""
        return SimulatedEnergyRecords._record(carrier, "energy_sold", annual_energy_in_kwh, fraction)

    #: The unit of the billed peak, a power.
    PEAK_UNIT: ClassVar[str] = "kW"
    #: What the record of a billed peak says beside its value.
    PEAK_DETAIL: ClassVar[str] = "the peak power the capacity charge ({kind}) bills, means over {interval} min, not annualized"

    @staticmethod
    def billed_peak(carrier: EnergyCarrier, peak_in_kw: float, capacity_kind: str, billing_interval_in_minutes: int) -> ParameterProvenance:
        """Return the record of the peak a carrier's capacity charge is priced on, ``simulation.<carrier>.billed_peak``.

        Example: an annual peak of 9.5 kW under 15-minute billing is ``simulation.ELECTRICITY.billed_peak`` = 9.5 kW,
        SIMULATION_OUTPUT, "the peak power the capacity charge (ANNUAL_PEAK) bills, means over 15 min, not annualized".

        Args:
            carrier: The billed carrier.
            peak_in_kw: The billed peak (`CapacityCharge.billed_peak_in_kw`), in kW.
            capacity_kind: The charge's kind (`CapacityChargeKind.value`), which says which peaks were summed.
            billing_interval_in_minutes: The interval the peaks are means over.

        Returns:
            The record, not yet interned.
        """
        return ParameterProvenance(
            parameter=f"simulation.{carrier.value}.billed_peak",
            value=float(peak_in_kw),
            origin=ParameterOrigin.SIMULATION_OUTPUT,
            detail=SimulatedEnergyRecords.PEAK_DETAIL.format(kind=capacity_kind, interval=billing_interval_in_minutes),
            unit=SimulatedEnergyRecords.PEAK_UNIT,
        )

    @staticmethod
    def _record(carrier: EnergyCarrier, quantity: str, annual_energy_in_kwh: float, fraction: float) -> ParameterProvenance:
        """Return the SIMULATION_OUTPUT record of one annualized energy quantity of a carrier."""
        return ParameterProvenance(
            parameter=f"simulation.{carrier.value}.{quantity}",
            value=annual_energy_in_kwh,
            origin=ParameterOrigin.SIMULATION_OUTPUT,
            detail=SimulatedEnergyRecords.DETAIL.format(fraction=fraction),
            unit=SimulatedEnergyRecords.UNIT,
        )


def annualization_divisor(fraction: float, guard_zero: bool = False) -> float:
    """Return the divisor that turns a simulated-period quantity into a per-year one.

    Args:
        fraction: Simulated share of a year, dimensionless, normally in (0, 1].
        guard_zero: Clamp the fraction to ``ZERO_GUARD`` first, as the subsidy call site does; only changes the result
            for fractions below that floor.

    Returns:
        The divisor, dimensionless.
    """
    return max(fraction, AnnualizationConstants.ZERO_GUARD) if guard_zero else fraction


def annualize(value: float, fraction: float, guard_zero: bool = False) -> float:
    """Scale a simulated-period quantity up to a full year by linear extrapolation.

    Use it on extensive quantities only (energy volumes, integrated cost or revenue), never on prices, peaks or rates.
    :func:`check_simulated_period_fraction` warns about the extrapolation.

    Args:
        value: The quantity over the simulated period (kWh or euro).
        fraction: Simulated share of a year, dimensionless.
        guard_zero: See :func:`annualization_divisor`.

    Returns:
        The same quantity per year (kWh/a, EUR/a).
    """
    return value / annualization_divisor(fraction, guard_zero)


def annual_energy_sold(billing: Iterable[BillingDeterminants], fraction: float) -> Dict[EnergyCarrier, float]:
    """Return carrier -> the energy the installation sells a year, in kWh/a; a carrier that sells nothing is absent.

    Example: 625 kWh of electricity sold over a quarter year gives ``{EnergyCarrier.ELECTRICITY: 2500.0}``. A fraction of
    zero is clamped (:func:`annualization_divisor`).

    Args:
        billing: The billing determinants of every carrier.
        fraction: Simulated share of a year, dimensionless.
    """
    return {
        determinants.carrier: annualize(determinants.energy_sold_in_kwh, fraction, guard_zero=True)
        for determinants in billing
        if determinants.energy_sold_in_kwh
    }


def annualize_optional(value: Optional[float], fraction: float, guard_zero: bool = False) -> Optional[float]:
    """`annualize` for figures that may be absent, such as integrated cost or revenue.

    `BillingDeterminants.cost_integrated_in_euro` and `revenue_integrated_in_euro` are None unless a meter integrated a
    price signal, and None must stay None: a zero would read as "the meter measured no cost".

    Returns:
        None when `value` is None, otherwise the annualized figure per year.
    """
    return None if value is None else annualize(value, fraction, guard_zero)


def check_simulated_period_fraction(fraction: float) -> None:
    """Reject a simulated period fraction outside (0, 1] and warn when a partial year is extrapolated.

    Called once by `calculators/energy.build_energy_flows` before any bill is annualized. For example, 2.0 in a
    hand-written inputs file states two simulated years, which the cost model does not price; a leap year is stated as 1.0.

    Args:
        fraction: Simulated share of a year, dimensionless.

    Raises:
        ValueError: If `fraction` is zero, negative or above 1.
    """
    if fraction <= 0:
        raise ValueError("simulated_period_fraction must be > 0.")
    if fraction > 1:
        raise ValueError(f"simulated_period_fraction must be at most 1, one simulated year, not {fraction}.")
    if fraction < 0.999:
        log.warning(
            f"Simulated period covers {fraction:.2%} of a year; energy flows are annualized "
            "by linear extrapolation (§3.6)."
        )


def annualize_billing_determinants(
    determinants: BillingDeterminants, fraction: float
) -> BillingDeterminants:
    """Return a copy of the billing determinants with every extensive quantity scaled to a full year.

    Billing determinants are the measured quantities a tariff is applied to (kWh bought and sold, peaks, spot prices).
    Energy volumes and integrated cost or revenue are scaled; prices, peaks and mean spot prices stay as measured.
    Everything downstream assumes annual quantities. A copy is returned because the same input is
    evaluated once per perspective.

    Args:
        determinants: One carrier's billing determinants over the simulated period.
        fraction: Simulated share of a year; divided by unguarded, so the caller must have checked it with
            :func:`check_simulated_period_fraction`.

    Returns:
        A new `BillingDeterminants` for the same carrier with per-year volumes and euro figures.
    """
    return BillingDeterminants(
        carrier=determinants.carrier,
        energy_bought_in_kwh=annualize(determinants.energy_bought_in_kwh, fraction),
        energy_sold_in_kwh=annualize(determinants.energy_sold_in_kwh, fraction),
        energy_bought_per_band_in_kwh={
            band: annualize(energy, fraction)
            for band, energy in determinants.energy_bought_per_band_in_kwh.items()
        },
        cost_integrated_in_euro=annualize_optional(determinants.cost_integrated_in_euro, fraction),
        revenue_integrated_in_euro=annualize_optional(determinants.revenue_integrated_in_euro, fraction),
        peak_per_billing_period_in_kw=determinants.peak_per_billing_period_in_kw,
        annual_peak_in_kw=determinants.annual_peak_in_kw,
        mean_spot_price_in_euro_per_kwh=determinants.mean_spot_price_in_euro_per_kwh,
    )
