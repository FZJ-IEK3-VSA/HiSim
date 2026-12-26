"""The audit layer: the input audit's size bounds (§9.5).

`hisim/economics/audit.py` is not covered by the report goldens, which render an evaluation and
never look at what was audited. It exists to catch a *wiring* mistake — a component priced from
the wrong field or a size that cannot be what the author meant — and a wiring check that silently
answers "all clear" is worse than none, because the input audit is the "review one table instead
of 46 files" deliverable.

**Error class.** A failure here never changes a published number — the audit is a diagnostic. It
means a diagnostic went blind, so read a failure as "the safety net has a hole", not as "the
costs are wrong".
"""

from typing import ClassVar, Optional

import pytest

from hisim.economics.audit import AuditThresholds, build_input_audit
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.contracts.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base

#: Pinned like the golden oracle's: the price basis year decides which device entries are read, so
#: leaving it implicit would let the default-year policy re-baseline what the audit resolves.
PARAMETERS = EconomicParameters(country="DE", price_basis_year=2024)


def _inputs(*facts: SubjectCostFacts, simulation_year: int = 2024) -> EvaluationInputs:
    """The minimal `EvaluationInputs` the audit needs: declared facts and a year.

    Deliberately not the golden oracle's rich brownfield fixture. The audit reads only the declared
    cost facts, the simulation year and the simulated-period fraction, so a fixture carrying
    tenancy, billing and a subsidy context would make these tests depend on data none of them
    exercises — and every change to that fixture would land here.

    Args:
        facts: The declared subjects, in the order the audit will report them.
        simulation_year: The year the price basis is derived from.

    Returns:
        Inputs covering a full simulated year.
    """
    return EvaluationInputs(
        simulation_year=simulation_year,
        simulated_period_fraction=1.0,
        cost_facts=list(facts),
    )


def _heat_pump(
    size: float = 10.0,
    size_unit: Units = Units.KILOWATT,
    count: int = 1,
    override_in_euro: Optional[float] = None,
    lifetime_in_years: Optional[float] = None,
) -> ComponentCostFacts:
    """One declared heat pump, with only the fields a test varies.

    The asset class is held fixed across these tests because none of them is about heat pumps: the
    audit picks its size bound from the declared `size_unit` and its price from the declared
    override or the database entry, neither of which asks what the component is.
    """
    return ComponentCostFacts(
        asset_class=ComponentType.HEAT_PUMP,
        size=size,
        size_unit=size_unit,
        count=count,
        investment_cost_override_in_euro=(
            None if override_in_euro is None else UncertainValue.exact(override_in_euro)
        ),
        lifetime_override_in_years=lifetime_in_years,
        override_source="audit unit test" if override_in_euro is not None else None,
    )


class TestImplausibleSizeBounds:
    """§9.5: the size bound is per unit, because one number is not a heuristic for five quantities."""

    #: `(size unit, the bound above which a declaration is flagged)`. Mirrors
    #: `AuditThresholds.IMPLAUSIBLE_SIZE_BY_UNIT` on purpose — a test that read the table it checks
    #: would pass for any table at all, including an empty one.
    BOUNDS: ClassVar = [
        (Units.KILOWATT, 1000.0),
        (Units.KWH, 1000.0),
        (Units.SQUARE_METER, 1000.0),
        (Units.LITER, 100000.0),
        (Units.ANY, 10000.0),
    ]

    @pytest.mark.parametrize("size_unit, bound", BOUNDS)
    def test_a_size_at_its_bound_is_not_flagged(self, size_unit, bound):
        """The bound is inclusive: a declaration exactly at it is believable and stays unflagged."""
        audit = build_input_audit(
            _inputs(SubjectCostFacts("Device", _heat_pump(size=bound, size_unit=size_unit))),
            CostDatabase(),
            PARAMETERS,
        )

        assert not [flag for flag in audit.rows[0].flags if "implausible" in flag]

    @pytest.mark.parametrize("size_unit, bound", BOUNDS)
    def test_a_size_above_its_bound_is_flagged(self, size_unit, bound):
        """Catches a unit whose bound is so loose that nothing in it can ever be flagged.

        A single flat bound of 10,000 meant a kW declaration had to be ten times an apartment
        block's heating capacity before anyone was told, while a litre declaration was flagged at a
        third of an ordinary heating-oil tank. Each unit is bounded where a residential declaration
        stops being believable, and just above that has to say so, naming the size and its unit.
        """
        audit = build_input_audit(
            _inputs(SubjectCostFacts("Device", _heat_pump(size=bound * 1.01, size_unit=size_unit))),
            CostDatabase(),
            PARAMETERS,
        )

        flags = [flag for flag in audit.rows[0].flags if "implausible" in flag]
        assert len(flags) == 1
        assert size_unit.value in flags[0]

    def test_the_5000_kw_heat_pump_of_the_spec_is_flagged(self):
        """Catches the audit missing the example §9.5 and the report use to explain what it catches.

        "A config-wiring mistake such as a 5000 kW heat pump is an implausible size in this table
        long before it is a surprising NPV" is what section 1 of the HTML report promises its
        reader. Under the old flat bound of 10,000 it was not: the promise was documentation of a
        behaviour that did not exist, which is the worst kind of safety net — one people rely on.
        """
        audit = build_input_audit(
            _inputs(SubjectCostFacts("HeatPump", _heat_pump(size=5000.0))), CostDatabase(), PARAMETERS
        )

        assert any("implausible" in flag for flag in audit.rows[0].flags)

    def test_an_unbounded_unit_falls_back_instead_of_raising(self):
        """A size unit with no bound of its own degrades to the unitless one, never to a KeyError.

        The audit's contract is that a heuristic never breaks a run: it produces flags, never
        errors. A unit added to `ComponentCostFacts.SUPPORTED_SIZE_UNITS` without a bound here must
        therefore fall back to a looser bound rather than raise halfway through writing the report.
        """
        assert AuditThresholds.implausible_size(Units.CELSIUS) == AuditThresholds.IMPLAUSIBLE_SIZE_BY_UNIT[Units.ANY]
