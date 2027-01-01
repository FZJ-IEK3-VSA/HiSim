"""The cost-category sets the engine tests membership against, derived from `timeline.CategorySpecs.BY_CATEGORY`.

A cost category is the kind of a timeline entry (INVESTMENT, SUBSIDY, LOAN_INTEREST, ...). Every per-category property
lives once in `timeline.CategorySpec`; the sets here are views over that one table:

- `INVESTMENT_CATEGORIES`: what disappears when a perspective excludes investment (OPERATING_ONLY).
- `FINANCING_YEAR0_PRINCIPAL_CATEGORIES`: what the loan principal is a share of; includes SUBSIDY because the
  principal is net of upfront grants.
- `BREAKDOWN_INVESTMENT_GROSS_CATEGORIES`: what buying a subject cost before support.
- `NEGATIVE_SIGN_CATEGORIES`: which entries are negative-signed. This differs from `REVENUE_CATEGORIES` (entries whose
  optimistic band slot is the maximum): LOAN_DISBURSEMENT is negative but follows the investment band, and
  MODERNIZATION_LEVY's sign depends on the payer, which `timeline.expected_sign` handles.

The `CategoryRules` sets are defined in `timeline.py`, next to `CostCategory`, and re-exported here to avoid an import
cycle.
"""

from __future__ import annotations

from typing import Tuple

from hisim.economics.timeline import CategoryRules, CategorySpecs, CostCategory, expected_sign

__all__ = [
    "CategoryRules",
    "EngineCategoryRules",
    "expected_sign",
]


class EngineCategoryRules:
    """The two category sets only the engine asks about, both restricted to year 0.

    Both are derived from `timeline.CategorySpecs.BY_CATEGORY`: `FINANCING_YEAR0_PRINCIPAL_CATEGORIES` sizes a loan from the
    categories marked `financing_year0_principal`, and `BREAKDOWN_INVESTMENT_GROSS_CATEGORIES` fills a subject's gross
    investment figure from those marked `investment_gross`.
    """

    #: Year-0 categories summed into the net investment the loan principal is a share of.
    #: SUBSIDY is deliberately in: its entries are negative, so the sum is *net* of upfront grants.
    FINANCING_YEAR0_PRINCIPAL_CATEGORIES: Tuple[CostCategory, ...] = tuple(
        category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.financing_year0_principal
    )

    #: Year-0 categories summed into `ComponentCostBreakdown.investment_gross_in_euro`.
    #: SUBSIDY is deliberately out: this is the figure *before* support.
    BREAKDOWN_INVESTMENT_GROSS_CATEGORIES: Tuple[CostCategory, ...] = tuple(
        category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.investment_gross
    )
