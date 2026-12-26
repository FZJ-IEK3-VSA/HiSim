"""Every figure of `economics_result.json` that an input moves lists that input (`StagedInputs`, renovisorissues #145).

The other checks of the lists (`test_staged_inputs.py`) see whether a list exists, not whether it is complete. These
change one input at a time, evaluate the plan again and compare the two documents figure by figure: a figure that moved
without listing the changed input is a figure whose reader would search for the cause in vain. Example: raising the
investment escalation rate raises a heat pump bought in year 4, so that purchase, its grant and its loan list the rate.
"""

import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Optional, Set

import pytest

from hisim.economics.database import CostDatabase
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, Perspective
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_inputs import StagedInputs
from hisim.economics.subsidies import SubsidyCatalog
from tests.economics.synthetic_stages import (
    SyntheticPlan,
    baseline_stage,
    brownfield_perspective,
    envelope_stage,
    grant_and_soft_loan_catalog,
    heat_pump_stage,
    write_database,
)
from tests.economics.test_staged_inputs import Plan

pytestmark = pytest.mark.base


class Change:
    """The changes of one input each, by the last part of the ledger parameter that records it."""

    #: Each rate or year of the assumptions with the amount it is raised by.
    PARAMETERS: ClassVar[Dict[str, float]] = {
        "interest_rate": 0.01,
        "observation_period_in_years": 10,
        "general_price_escalation_rate": 0.02,
        "investment_price_escalation_rate": 0.02,
    }
    #: Each cost fact of the heat pump with the value it is set to.
    HEAT_PUMP_FACTS: ClassVar[Dict[str, float]] = {
        "embodied_co2_override_in_kg": 1500.0,
        "maintenance_rate_override": 0.05,
        "lifetime_override_in_years": 5.0,
    }

    @staticmethod
    def dearer(facts: ComponentCostFacts) -> ComponentCostFacts:
        """The facts with a purchase price 10 % higher."""
        assert facts.investment_cost_override_in_euro is not None
        return replace(facts, investment_cost_override_in_euro=facts.investment_cost_override_in_euro.scale(1.1))

    @staticmethod
    def more_energy(stage: Stage) -> Stage:
        """The stage buying 20 % more of every carrier."""
        billing = [replace(row, energy_bought_in_kwh=row.energy_bought_in_kwh * 1.2) for row in stage.inputs.billing]
        return replace(stage, inputs=replace(stage.inputs, billing=billing))

    @staticmethod
    def larger_home(stage: Stage) -> Stage:
        """The stage with a living area of 130 m2 instead of 100 m2."""
        return replace(stage, inputs=replace(stage.inputs, living_area_in_m2=130.0))


@dataclass
class Case:
    """One way to account for the synthetic plan, and the documents written for it."""

    database: CostDatabase
    directory: Path
    parameters: EconomicParameters
    perspective: Perspective
    catalog: Optional[SubsidyCatalog] = None
    plan_start_year: Optional[int] = None
    written: List[Dict[str, Any]] = field(default_factory=list)

    @staticmethod
    def stages(change_facts: Optional[Callable[[ComponentCostFacts], ComponentCostFacts]] = None) -> List[Stage]:
        """The baseline, the envelope in year 0 and the heat pump in year 4, with a living area and embodied CO2 stated."""
        stages = []
        for stage in (baseline_stage(), envelope_stage(0), heat_pump_stage(4)):
            cost_facts = []
            for subject_facts in stage.inputs.cost_facts:
                facts = replace(subject_facts.facts, embodied_co2_override_in_kg=1000.0)
                if change_facts is not None and subject_facts.subject == SyntheticPlan.HEAT_PUMP_SUBJECT:
                    facts = change_facts(facts)
                cost_facts.append(replace(subject_facts, facts=facts))
            stages.append(replace(stage, inputs=replace(stage.inputs, cost_facts=cost_facts, living_area_in_m2=100.0)))
        return stages

    def document(self, stages: List[Stage], parameters: Optional[EconomicParameters] = None) -> Dict[str, Any]:
        """The document of the given stages under this case's perspective."""
        used = parameters or self.parameters
        result = StagedEvaluator(self.database).evaluate(stages, used, self.perspective, self.catalog, plan_start_year=self.plan_start_year)
        written: Dict[str, Any] = StagedDocument(result, used, self.perspective, measure_ids=Plan.MEASURE_IDS).write(
            self.directory / StagedDocument.FILE_NAME
        )
        return written

    def base(self) -> Dict[str, Any]:
        """The unchanged document, evaluated once."""
        if not self.written:
            self.written.append(self.document(self.stages()))
        return self.written[0]


class Figures:
    """Compares two documents figure by figure."""

    @staticmethod
    def bands(document: Dict[str, Any]) -> Dict[str, Dict[str, Optional[float]]]:
        """Every band of the document by its pointer."""
        return {
            pointer: StagedInputs.resolved(document, pointer)
            for key in ("reference", "plan", "comparison")
            for pointer in StagedInputs.band_pointers(document[key], f"/{key}")
        }

    @staticmethod
    def inputs_of(document: Dict[str, Any], pointer: str) -> Set[str]:
        """The parameters one figure lists."""
        listing = StagedInputs.listing_pointer(document["value_inputs"], pointer)
        parameters = {entry["id"]: entry["parameter"] for entry in document["input_values"]}
        return {parameters[record_id] for record_id in document["value_inputs"][listing]} if listing else set()

    @staticmethod
    def moved(before: Dict[str, Optional[float]], after: Dict[str, Optional[float]]) -> bool:
        """Whether a band changed by more than rounding; a slot that gained or lost its number has changed, two empty ones have not."""

        def differs(old: Optional[float], new: Optional[float]) -> bool:
            if old is None or new is None:
                return old is not new
            return not math.isclose(old, new, rel_tol=1e-6, abs_tol=1e-6)

        return any(differs(before[key], after[key]) for key in before)

    @classmethod
    def compared(cls, before: Dict[str, Any], after: Dict[str, Any], name: str) -> "tuple[List[str], List[str]]":
        """The pointers that moved, and those among them that list the input `name` in neither document."""
        old, new = cls.bands(before), cls.bands(after)
        moved = sorted(pointer for pointer in old.keys() & new.keys() if cls.moved(old[pointer], new[pointer]))
        silent = [
            pointer for pointer in moved
            if not any(parameter.endswith(name) for parameter in cls.inputs_of(before, pointer) | cls.inputs_of(after, pointer))
        ]
        return moved, silent


@pytest.fixture(name="case", scope="module", params=["financed", "financed_and_started_later", "landlord", "tenant"])
def fixture_case(request, tmp_path_factory) -> Case:
    """The plan financed by a soft loan and granted support, the same started three years after its prices, and let in Germany."""
    directory = tmp_path_factory.mktemp("sensitivity")
    if request.param.startswith("financed"):
        start = SyntheticPlan.YEAR + 3 if request.param == "financed_and_started_later" else None
        catalog = grant_and_soft_loan_catalog(0.3, repayment_grant_rate=0.2)
        return Case(write_database(str(directory / "database")), directory, Plan.PARAMETERS, Plan.PERSPECTIVE, catalog, start)
    scope = ActorScope.LANDLORD if request.param == "landlord" else ActorScope.TENANT
    german = replace(Plan.PARAMETERS, country="DE", price_basis_year=2026)
    return Case(CostDatabase(), directory, german, replace(brownfield_perspective(), id=request.param, actor_scope=scope))


class TestAMovedFigureListsItsCause:
    """One input changes, and every figure that moves with it lists it."""

    @pytest.mark.parametrize("name", list(Change.PARAMETERS))
    def test_an_assumption(self, case, name):
        """The interest rate, the horizon and the escalation rates."""
        parameters = replace(case.parameters, **{name: getattr(case.parameters, name) + Change.PARAMETERS[name]})
        moved, silent = Figures.compared(case.base(), case.document(case.stages(), parameters), name)
        assert moved and not silent

    @pytest.mark.parametrize("name", list(Change.HEAT_PUMP_FACTS))
    def test_a_cost_fact_of_the_heat_pump(self, case, name):
        """Its embodied CO2, its maintenance rate and its service life."""
        changed = case.document(case.stages(lambda facts: replace(facts, **{name: Change.HEAT_PUMP_FACTS[name]})))
        moved, silent = Figures.compared(case.base(), changed, f"{SyntheticPlan.HEAT_PUMP_SUBJECT}.{name}")
        assert moved and not silent

    def test_the_price_of_the_heat_pump(self, case):
        """Its purchase price, which its grant, its loan and its residual value follow."""
        name = f"{SyntheticPlan.HEAT_PUMP_SUBJECT}.investment_cost_override_in_euro"
        moved, silent = Figures.compared(case.base(), case.document(case.stages(Change.dearer)), name)
        assert moved and not silent

    def test_a_purchase_of_year_0_does_not_list_the_escalation(self, case):
        """The envelope is bought in year 0 at the prices of that year, so its purchase rests on no escalation rate."""
        if case.plan_start_year is not None or case.perspective.actor_scope is ActorScope.TENANT:
            pytest.skip("year 0 after the price basis year is escalated too, and a tenant buys nothing")
        rows = case.base()["plan"]["by_subject"]
        (row,) = [index for index, entry in enumerate(rows) if entry["subject"] == SyntheticPlan.ENVELOPE_SUBJECT]
        listed = Figures.inputs_of(case.base(), f"/plan/by_subject/{row}/investment_in_euro")
        assert listed and "parameters.investment_price_escalation_rate" not in listed

    def test_the_energy_bought(self, case):
        """What the bill multiplies, which a tenant pays whoever's perspective the document takes."""
        changed = case.document([Change.more_energy(stage) for stage in case.stages()])
        moved, silent = Figures.compared(case.base(), changed, "energy_bought")
        assert moved and not silent

    def test_the_living_area_of_a_let_home(self, case):
        """The change of the warm rent is stated per m2 of it, so it is listed there; an owner's document has none."""
        changed = case.document([Change.larger_home(stage) for stage in case.stages()])
        moved, silent = Figures.compared(case.base(), changed, "living_area_in_m2")
        assert not silent
        let = case.perspective.actor_scope is not ActorScope.SYSTEM
        assert ("/comparison/warm_rent_change_in_euro_per_m2_month" in moved) is let
