"""What the figures of `economics_result.json` are grouped under, and which of them an unknown price withholds.

Two rules of the staged document live here, beside the document builder (:mod:`hisim.economics.staged_document`)
that applies them:

* :class:`CostGroups` -- the one of the eight groups every engine cost category's money is shown under;
* :class:`UnpricedInvestment` -- a plan that buys a subject whose price is unknown states `null` in every figure the
  investment enters, and the top-level `unpriced_investment` says why.

Example::

    UnpricedInvestment.subjects([{"subject": "windows", "measure_id": "windows", "unpriced": True}], True)
    # ["windows"]
"""

from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence

from hisim.economics.timeline import CategorySpecs, CostCategory, CostGroup


class CostGroups:
    """The table mapping every engine cost category onto one of the document's eight groups.

    Derived from `timeline.CategorySpecs.BY_CATEGORY`, where every `CostCategory` declares its `document_cost_group`, so the
    groups sum to the total by construction.

    Example::

        CostGroups.of(CostCategory.FEED_IN_REVENUE) is CostGroup.ENERGY
    """

    #: Category -> the group its money is shown under. Exhaustive over ``CostCategory``.
    BY_CATEGORY: ClassVar[Dict[CostCategory, CostGroup]] = {
        category: spec.document_cost_group for category, spec in CategorySpecs.BY_CATEGORY.items()
    }

    @classmethod
    def of(cls, category: CostCategory) -> CostGroup:
        """Return the group one cost category is shown under.

        Args:
            category: An engine cost category.

        Returns:
            Its group.
        """
        return cls.BY_CATEGORY[category]


class UnpricedInvestment:
    """The rule that withholds every figure containing the investment of a subject whose price is unknown.

    An unpriced subject -- an envelope measure without a cost block, a measure HiSim holds no price for -- is booked at
    a placeholder zero. A sum over it would state part of the investment as the whole, so an evaluation that buys
    such a subject states `null` in every figure its investment enters: the headline totals but the written-off sunk
    cost, the NPV's split by group, category and payer (but the energy and CO2 groups), the annual and cumulative
    series, the loans, and every difference to the reference but the CO2 and year-1 energy-bill differences. There is no
    lower bound. The `by_subject` rows, the year-1 energy bill, the CO2 masses and the subsidy rows stay: they do not depend on the unknown price. The
    document's top-level `unpriced_investment` names the subjects, once for every figure withheld.

    The subjects are read off an evaluation's `by_subject` rows, so the reason names exactly the rows that say
    `unpriced: true`; a row a reader's quote priced is not one of them. Only subjects the evaluation buys count: rows
    that carry a `measure_id`. A kept envelope element (`envelope_<element>`) is unpriced as well, but it belongs to the
    house as it was and is renewed alike in the reference and in every stage that keeps it; it carries no measure and
    withholds nothing. A document built without a measure map cannot tell the two apart, so there every unpriced row
    withholds.

    Example::

        rows = [{"subject": "windows", "measure_id": "windows", "unpriced": True}]
        UnpricedInvestment.subjects(rows, has_measure_map=True)  # ["windows"]
    """

    #: The `code` of the reason: the evaluation buys subjects whose price is unknown.
    CODE: ClassVar[str] = "unpriced_subjects"

    #: The sentence the reason carries.
    NOTE: ClassVar[str] = (
        "the plan buys {subjects}, whose price is unknown, not zero, so its investment is unknown: every figure the "
        "investment enters (the totals, the NPV and its split, the annual and cumulative series, the loans, the "
        "differences to the reference and the payback year) is null, with no lower bound"
    )

    #: The payback band of a plan that states none.
    NO_PAYBACK_YEAR: ClassVar[Dict[str, None]] = {"min": None, "best": None, "max": None}

    #: The cost groups no investment enters: the energy bill and the carbon price are priced from the simulated energy
    #: and its carriers, whatever the equipment cost.
    PRICE_FREE_GROUPS: ClassVar[FrozenSet[CostGroup]] = frozenset({CostGroup.ENERGY, CostGroup.CO2})

    #: The `totals` an unknown investment leaves stated: the book value of the reference's equipment written off.
    PRICE_FREE_TOTALS: ClassVar[FrozenSet[str]] = frozenset({"sunk_cost_written_off_in_euro"})

    #: The `totals` figure that counts heat costs only and stays stated unless an unpriced subject is a heat subject.
    HEAT_COST_TOTAL: ClassVar[str] = "levelized_cost_of_heat_in_euro_per_kwh"

    #: The `comparison` figures an unknown investment leaves stated: differences of quantities priced without it.
    PRICE_FREE_DIFFERENCES: ClassVar[FrozenSet[str]] = frozenset(
        {"lifecycle_co2_delta_in_kg", "energy_bill_year1_delta_in_euro"}
    )

    #: The `comparison` figure that is a series of difference rows, each withheld in its money.
    CUMULATIVE_DIFFERENCE: ClassVar[str] = "cumulative_delta"

    #: The `comparison` figure that is a year band, withheld as `NO_PAYBACK_YEAR`.
    PAYBACK_YEAR: ClassVar[str] = "discounted_payback_year"

    @staticmethod
    def subjects(by_subject: Sequence[Mapping[str, Any]], has_measure_map: bool) -> List[str]:
        """Return the unpriced subjects an evaluation buys, sorted, from its `by_subject` rows.

        Args:
            by_subject: The evaluation's `by_subject` rows, as the document writes them.
            has_measure_map: Whether the document was built with the mapping report's measure map; without one every
                unpriced row counts, because a measure's row cannot be told from a kept element's.

        Returns:
            The subjects of the rows with `unpriced: true` and a `measure_id` (any unpriced row without a measure map),
                sorted and distinct; empty when the evaluation buys nothing unpriced.
        """
        return sorted(
            {
                str(row["subject"])
                for row in by_subject
                if row["unpriced"] and (row["measure_id"] is not None or not has_measure_map)
            }
        )

    @classmethod
    def reason(cls, by_subject: Sequence[Mapping[str, Any]], subjects: Sequence[str]) -> Optional[Dict[str, Any]]:
        """Return the document's `unpriced_investment` for the given unpriced subjects, or None.

        Args:
            by_subject: The `by_subject` rows of the reference and the plan, for the measures of the subjects.
            subjects: The unpriced subjects bought, from :meth:`subjects`.

        Returns:
            None when there are none; otherwise `{"code", "unpriced_subjects", "measure_ids", "note"}`, with the
                subjects as given and the distinct measures of their rows, sorted.
        """
        if not subjects:
            return None
        wanted = set(subjects)
        measure_ids = sorted(
            {str(row["measure_id"]) for row in by_subject if row["subject"] in wanted and row["measure_id"] is not None}
        )
        return {
            "code": cls.CODE,
            "unpriced_subjects": list(subjects),
            "measure_ids": measure_ids,
            "note": cls.NOTE.format(subjects=", ".join(subjects)),
        }

    @classmethod
    def withheld_groups(cls, by_group: Mapping[str, Any]) -> Dict[str, Any]:
        """Return a group stack with every group an investment enters set to None.

        Example: `{"Energy": band, "Replacements": band}` becomes `{"Energy": band, "Replacements": None}`.

        Args:
            by_group: Group name -> band, as `by_group` and each `annual[].by_group` write it.

        Returns:
            The stack in the same key order, the `PRICE_FREE_GROUPS` kept.

        Raises:
            ValueError: If a key is not a `CostGroup` name.
        """
        return {
            group: band if CostGroup(group) in cls.PRICE_FREE_GROUPS else None for group, band in by_group.items()
        }

    @classmethod
    def kept_totals(cls, unpriced_subjects: Sequence[str], heat_subjects: FrozenSet[str]) -> FrozenSet[str]:
        """Return the keys of `totals` an unknown investment does not withhold.

        `sunk_cost_written_off_in_euro` always stays; `levelized_cost_of_heat_in_euro_per_kwh` counts heat costs only,
        so it stays unless one of `unpriced_subjects` is in `heat_subjects`.

        Args:
            unpriced_subjects: The unpriced subjects the evaluation buys (:meth:`subjects`).
            heat_subjects: The evaluation's port-derived heat subjects (`LifecycleCostResult.heat_subjects`).

        Returns:
            The keys of `totals` to leave un-withheld.
        """
        if any(subject in heat_subjects for subject in unpriced_subjects):
            return cls.PRICE_FREE_TOTALS
        return cls.PRICE_FREE_TOTALS | {cls.HEAT_COST_TOTAL}

    @classmethod
    def withheld_evaluation(
        cls, evaluation: Mapping[str, Any], kept_totals: Optional[FrozenSet[str]] = None
    ) -> Dict[str, Any]:
        """Return an evaluation block with every figure its investment enters set to None.

        Withheld: the `totals` not in `kept_totals` (defaulting to `PRICE_FREE_TOTALS`); the `by_group` stack and each
        year's stack but `PRICE_FREE_GROUPS`; the `by_category` entries of the other groups; every `by_payer` entry;
        each year's `total_nominal_in_euro` and `total_discounted_in_euro`; every `cumulative` row's money; each loan's
        principal and debt service. Kept: `by_subject`, `energy_year1`, `co2`, `subsidies`, the events and the years.

        Args:
            evaluation: The `reference` or `plan` block as `StagedDocument` builds it.
            kept_totals: The keys of `totals` the unknown investment does not enter; defaults to `PRICE_FREE_TOTALS`.

        Returns:
            A new block; the one given is not changed.
        """
        kept = cls.PRICE_FREE_TOTALS if kept_totals is None else kept_totals
        withheld = dict(evaluation)
        withheld["totals"] = {
            key: value if key in kept else None for key, value in evaluation["totals"].items()
        }
        withheld["by_group"] = cls.withheld_groups(evaluation["by_group"])
        withheld["by_category"] = {
            category: band if CostGroups.of(CostCategory(category)) in cls.PRICE_FREE_GROUPS else None
            for category, band in evaluation["by_category"].items()
        }
        withheld["by_payer"] = dict.fromkeys(evaluation["by_payer"])
        withheld["annual"] = [
            {
                **row,
                "total_nominal_in_euro": None,
                "total_discounted_in_euro": None,
                "by_group": cls.withheld_groups(row["by_group"]),
            }
            for row in evaluation["annual"]
        ]
        withheld["cumulative"] = [
            {**row, "nominal_in_euro": None, "discounted_in_euro": None} for row in evaluation["cumulative"]
        ]
        financing = evaluation["financing"]
        if financing is not None:
            withheld["financing"] = {
                "loans": [
                    {
                        **loan,
                        "principal_in_euro": None,
                        "debt_service_by_year_in_euro": [None] * len(loan["debt_service_by_year_in_euro"]),
                    }
                    for loan in financing["loans"]
                ]
            }
        return withheld

    @classmethod
    def withheld_comparison(cls, comparison: Mapping[str, Any]) -> Dict[str, Any]:
        """Return a comparison block with every difference an investment enters set to None.

        Kept: `PRICE_FREE_DIFFERENCES`. The payback year becomes `NO_PAYBACK_YEAR`, each `cumulative_delta` row keeps
        its year and loses its money, and every other figure is None, so a difference added later is withheld unless it
        is declared price-free.

        Args:
            comparison: The `comparison` block as `StagedDocument` builds it.

        Returns:
            A new block in the same key order; the one given is not changed.
        """
        withheld: Dict[str, Any] = {}
        for key, value in comparison.items():
            if key in cls.PRICE_FREE_DIFFERENCES:
                withheld[key] = value
            elif key == cls.PAYBACK_YEAR:
                withheld[key] = dict(cls.NO_PAYBACK_YEAR)
            elif key == cls.CUMULATIVE_DIFFERENCE:
                withheld[key] = [{**row, "nominal_in_euro": None, "discounted_in_euro": None} for row in value]
            else:
                withheld[key] = None
        return withheld
