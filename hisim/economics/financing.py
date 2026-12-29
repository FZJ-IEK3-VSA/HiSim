"""Annuity loan model, optionally subsidized.

A loan barely changes the net present cost but changes the liquidity profile completely, replacing one year-0 outflow
with years of payments; that monthly figure is what the `owner_monthly` perspective shows. This module holds the
plan description, the one rule that sizes the principal and the pure schedule mathematics. The subsidy solver uses
that same principal rule to value a repayment grant; repayment grants and timeline entries are decided in
`calculators/financing_application.py`; soft-loan overrides come from the subsidy package.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import ClassVar, Dict, List, Optional, Tuple

from hisim.contracts.provenance import StatedProvenance
from hisim.contracts.uncertainty import UncertainValue


class LoanType(str, enum.Enum):
    """Repayment shape of a loan.

    `ANNUITY` (German Annuitätendarlehen) pays a constant total whose interest share shrinks over the term; it is the
    default. `INTEREST_ONLY_WITH_BULLET` (endfälliges Darlehen) pays interest only and repays the whole principal at
    the end. Both produce LOAN_INTEREST and LOAN_PRINCIPAL entries, so only `loan_flows` branches on the type.
    """

    ANNUITY = "ANNUITY"
    INTEREST_ONLY_WITH_BULLET = "INTEREST_ONLY_WITH_BULLET"


@dataclass
class FinancingPlan:
    """How the year-0 investment is financed, attached to a `Perspective` (None there means a cash purchase).

    It is a plan, not a schedule: how much is borrowed, at what rate, over how long and in what shape; `loan_flows`
    turns it into cash flows. Only the year-0 investment is financed; replacements inside the horizon are paid in cash
    or from the reserve.

    Attributes:
        financed_share: Share of the year-0 investment net of upfront grants that is borrowed, in [0, 1].
        nominal_interest_rate: Annual loan rate as a fraction; zero is allowed.
        term_in_years: Loan term in years, at least 1.
        type: The repayment shape.
        subsidized_by_scheme_id: A SOFT_LOAN subsidy scheme that may override rate and term, or None.
        repayment_grant_share: Repayment grant (Tilgungszuschuss) as a share of the principal, set by a SOFT_LOAN
            scheme.
        stated_origins: Where the builder of the plan took a term from, by field name (`STATABLE_FIELDS`), e.g. the
            staged command's `--parameters` block for the interest rate it states (cost provenance spec D20). A term
            without one is recorded by comparing it with the default plan's (`LoanTermRecords.plan_record`).
    """

    financed_share: float = 1.0  # of net investment after upfront subsidies
    nominal_interest_rate: float = 0.04
    term_in_years: int = 20
    type: LoanType = LoanType.ANNUITY
    # A subsidized-loan scheme (§5.3 SoftLoan) can override rate/term and add a repayment grant.
    subsidized_by_scheme_id: Optional[str] = None
    # Repayment grant (Tilgungszuschuss) share of the principal, set by a SOFT_LOAN scheme.
    repayment_grant_share: float = 0.0
    stated_origins: Dict[str, StatedProvenance] = field(default_factory=dict)

    #: The bounds of the share and the term; the staged command's parameter block refuses a value outside them as well.
    SMALLEST_FINANCED_SHARE: ClassVar[float] = 0.0
    LARGEST_FINANCED_SHARE: ClassVar[float] = 1.0
    SHORTEST_TERM_IN_YEARS: ClassVar[int] = 1

    #: The terms `stated_origins` may name: those the ledger records with a value.
    STATABLE_FIELDS: ClassVar[Tuple[str, ...]] = ("financed_share", "nominal_interest_rate", "term_in_years", "type", "repayment_grant_share")

    def __post_init__(self) -> None:
        """Check the share, the term and the stated origins.

        The interest rate is not constrained, since zero-interest subsidized loans exist.

        Raises:
            ValueError: If `financed_share` is outside [0, 1], `term_in_years` is below 1, or `stated_origins` names a
                field outside `STATABLE_FIELDS` or holds something other than a `StatedProvenance`.
        """
        if not self.SMALLEST_FINANCED_SHARE <= self.financed_share <= self.LARGEST_FINANCED_SHARE:
            raise ValueError(f"financed_share must be within [{self.SMALLEST_FINANCED_SHARE:g}, {self.LARGEST_FINANCED_SHARE:g}].")
        if self.term_in_years < self.SHORTEST_TERM_IN_YEARS:
            raise ValueError(f"term_in_years must be >= {self.SHORTEST_TERM_IN_YEARS}.")
        unknown = sorted(set(self.stated_origins) - set(self.STATABLE_FIELDS))
        if unknown:
            raise ValueError(f"FinancingPlan.stated_origins names {unknown}; it may name {list(self.STATABLE_FIELDS)}.")
        if not all(isinstance(statement, StatedProvenance) for statement in self.stated_origins.values()):
            raise ValueError("FinancingPlan.stated_origins must map each term to a StatedProvenance.")


def loan_principal_in_euro(year0_net_investment: UncertainValue, financed_share: float) -> UncertainValue:
    """Return the loan principal per band slot: the financed share of the year-0 investment net of upfront grants.

    The net investment is the signed sum of the year-0 INVESTMENT, PLANNING, REMOVAL and SUBSIDY entries, so a slot
    whose grants exceed its investment finances nothing. Clamping per slot keeps the band ordered. For example,
    30,000 EUR with a 10,000 EUR upfront grant and a 60 % financed share give a 12,000 EUR principal; a 20 %
    repayment grant on it is 2,400 EUR. Both financing application and the subsidy solver call this function, so for a
    single-measure financed perspective using that loan scheme the grant the solver values matches what financing
    books.

    Args:
        year0_net_investment: Signed year-0 investment net of upfront support as a band in euro; a negative slot
            means support covers the investment in that world.
        financed_share: Share of the net investment that is borrowed, in [0, 1].

    Returns:
        The principal as a cost-positive, non-negative band in euro.

    Raises:
        ValueError: If `financed_share` is outside [0, 1] (including NaN).
    """
    if not FinancingPlan.SMALLEST_FINANCED_SHARE <= financed_share <= FinancingPlan.LARGEST_FINANCED_SHARE:
        raise ValueError(f"financed_share must be within [{FinancingPlan.SMALLEST_FINANCED_SHARE:g}, {FinancingPlan.LARGEST_FINANCED_SHARE:g}], got {financed_share!r}.")
    financed_basis = UncertainValue(
        best_estimate=max(0.0, year0_net_investment.best_estimate),
        minimum=max(0.0, year0_net_investment.minimum),
        maximum=max(0.0, year0_net_investment.maximum),
    )
    return financed_basis.scale(financed_share)


def loan_flows(
    plan: FinancingPlan,
    principal: UncertainValue,
) -> Tuple[UncertainValue, List[Tuple[int, UncertainValue, UncertainValue]]]:
    """Return the disbursement and the yearly interest and repayment of a loan on `principal`.

    INTEREST_ONLY_WITH_BULLET pays `principal * rate` every year and the whole principal in the last year. ANNUITY pays
    a constant `principal * i(1+i)^n / ((1+i)^n - 1)`, split into interest on the outstanding debt and repayment; at a
    zero rate the principal is spread evenly. Everything is computed per band slot (minimum, best estimate, maximum):
    the loan follows the investment band, so the expensive world also has the large loan. Signs, categories and horizon
    truncation are left to `calculators/financing_application.py`.

    Args:
        plan: The financing plan, already resolved against any soft-loan override.
        principal: The amount borrowed, as a band.

    Returns:
        The disbursement (equal to the principal, positive) and `(year, interest, principal_repayment)` triples for
            years
        1..term.
    """
    schedule: List[Tuple[int, UncertainValue, UncertainValue]] = []
    rate = plan.nominal_interest_rate
    term = plan.term_in_years
    if plan.type == LoanType.INTEREST_ONLY_WITH_BULLET:
        for year in range(1, term + 1):
            interest = principal.scale(rate)
            repayment = principal if year == term else UncertainValue.exact(0.0)
            schedule.append((year, interest, repayment))
        return principal, schedule

    # Annuity loan: constant annuity, split into interest and principal per year.
    if rate == 0.0:
        annuity = principal.scale(1.0 / term)
        for year in range(1, term + 1):
            schedule.append((year, UncertainValue.exact(0.0), annuity))
        return principal, schedule

    annuity_factor = rate * (1.0 + rate) ** term / ((1.0 + rate) ** term - 1.0)
    annuity = principal.scale(annuity_factor)
    remaining = principal
    for year in range(1, term + 1):
        interest = remaining.scale(rate)
        repayment = annuity - interest
        # Guard against slot-wise rounding pushing the last repayment past the remaining debt.
        if year == term:
            repayment = remaining
        remaining = remaining - repayment
        schedule.append((year, interest, repayment))
    return principal, schedule
