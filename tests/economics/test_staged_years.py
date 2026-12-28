"""A stage is paid in its start year and saves energy from the year after, whichever year it starts in.

The plans of `Bills` run twelve years without interest or price changes: a house that uses 1,000 kWh a year at 0.30 euro, so
300 euro, and one stage with a wall of 5,000 euro that brings the bill down to 120 euro. Each expected figure is a sum of
these numbers.
"""

from dataclasses import replace
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from hisim.economics.carriers import EnergyCarrier
from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, InstallationContext, Perspective
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_years import StageYears
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.economics.synthetic_stages import SyntheticPlan, brownfield_perspective, state_inputs, write_database
from tests.economics.test_missing_energy_effect import LetHome
from tests.economics.test_staged_residual import House

pytestmark = pytest.mark.base


class Bills:
    """Builds and prices the plans of this module."""

    HORIZON = 12
    PARAMETERS = EconomicParameters(
        observation_period_in_years=HORIZON, interest_rate=0.0, country=SyntheticPlan.COUNTRY, price_basis_year=SyntheticPlan.YEAR,
        co2_price_scenario="none", apply_subsidies=False, general_price_escalation_rate=0.0, investment_price_escalation_rate=0.0,
        energy_price_escalation_rates={EnergyCarrier.ELECTRICITY: 0.0},
    )
    #: Outlives the plan: worth 5,000 x (40 - 12) / 40 = 3,500 euro in year 12 when bought in year 0.
    WALL = House.part("wall", House.INSULATION, 5000.0, 40.0)

    @staticmethod
    def stage(
        from_year: int, parts: Sequence[SubjectCostFacts], energy_in_kwh: float, inventory: Sequence[ExistingAsset] = (), heat_in_kwh: float = 11000.0,
    ) -> Stage:
        """One stage with its parts and its annual electricity."""
        inputs = replace(
            state_inputs([], energy_in_kwh, register=ExistingAssetRegister(assets=list(inventory))),
            cost_facts=list(parts), annual_heat_demand_in_kwh=heat_in_kwh,
        )
        return Stage(inputs=inputs, from_year=from_year, label=f"year {from_year}")

    @staticmethod
    def running(result: StagedResult) -> List[float]:
        """The plan's bill of each year 0..T."""
        by_year = [0.0] * (Bills.HORIZON + 1)
        for entry in result.plan.timeline.entries:
            if entry.category in (CostCategory.ENERGY_WORKING, CostCategory.MAINTENANCE):
                by_year[entry.year] += entry.amount_in_euro.best_estimate
        return [round(amount, 6) for amount in by_year]


@pytest.fixture(name="evaluate", scope="module")
def fixture_evaluate(tmp_path_factory):
    """A function that prices stages under `Bills.PARAMETERS`."""
    database = write_database(str(tmp_path_factory.mktemp("years_database")), with_heat_pump_entry=True)

    def evaluate(*stages: Stage, view: Perspective = brownfield_perspective()) -> StagedResult:
        return StagedEvaluator(database).evaluate(list(stages), Bills.PARAMETERS, view)

    return evaluate


class TestStageYears:
    """`StageYears` on its own."""

    @pytest.mark.parametrize("from_years, number", [([0], 1), ([0, 0, 3, 4], 4), ([0, 4, 5], 2), ([0, 5, 5], 1)])
    def test_the_stages_of_a_period_of_four_years(self, from_years: List[int], number: int) -> None:
        """A stage of year 4 counts, one of year 5 does not."""
        assert StageYears.number_in_period(from_years, 4) == number

    @pytest.mark.parametrize(
        "from_years, installed, active",
        [
            ([0], (0, 0, 0, 0, 0), (0, 0, 0, 0, 0)),
            ([0, 0], (1, 1, 1, 1, 1), (1, 1, 1, 1, 1)),
            ([0, 1], (0, 1, 1, 1, 1), (0, 0, 1, 1, 1)),
            ([0, 0, 2], (1, 1, 2, 2, 2), (1, 1, 1, 2, 2)),
            ([0, 2, 2], (0, 0, 2, 2, 2), (0, 0, 0, 2, 2)),
            ([0, 2, 3], (0, 0, 1, 2, 2), (0, 0, 0, 1, 2)),
            ([0, 4], (0, 0, 0, 0, 1), (0, 0, 0, 0, 0)),
            ([0, 5], (0, 0, 0, 0, 0), (0, 0, 0, 0, 0)),
        ],
    )
    def test_four_years(self, from_years, installed, active):
        """Installed from the start year, active from the year after; year 0 belongs to its last stage in both."""
        assert StageYears.of_plan(from_years, 4) == StageYears(installed=installed, active=active)

    def test_a_horizon_of_no_years(self):
        """Year 0 alone."""
        assert StageYears.of_plan([0, 0, 1], 0) == StageYears(installed=(1,), active=(1,))


class TestTheSavingsStartTheYearAfter:
    """The bill and everything that runs with the house follow a stage one year after its purchase."""

    @pytest.mark.parametrize("year, bills_before, residual", [(0, 0, 3500.0), (1, 1, 3625.0), (4, 4, 4000.0), (12, 12, 5000.0)])
    def test_the_whole_plan_by_hand(self, evaluate, year, bills_before, residual):
        """The bill is 300 euro up to and in the start year k >= 1 and 120 euro after it.

        k = 1: 5,000 + 1 x 300 + 11 x 120 - 5,000 x 29 / 40 = 5,000 + 300 + 1,320 - 3,625 = 2,995 euro, against 5,000 +
        12 x 120 - 3,500 = 2,940 euro for k = 0. Waiting a year costs one year's savings of 180 euro and gains a wall that is a
        year younger at the end, 125 euro. The purchase of year 12 saves nothing and is worth its price: 12 x 300 = 3,600.
        """
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(year, [Bills.WALL], 400.0))
        assert Bills.running(result) == [0.0] + [300.0] * bills_before + [120.0] * (12 - bills_before)
        total = 5000.0 + bills_before * 300.0 + (12 - bills_before) * 120.0 - residual
        assert result.plan.total_npv_in_euro.best_estimate == pytest.approx(total)
        assert result.plan.annual_cost_series_nominal_in_euro[year].best_estimate == pytest.approx(
            5000.0 + (300.0 if year else 0.0) - (residual if year == 12 else 0.0)
        )

    def test_a_stage_after_the_end_of_the_period_is_never(self, evaluate):
        """Year 13 of 12: nothing is bought, every bill is the reference's."""
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(13, [Bills.WALL], 400.0))
        assert result.plan.total_npv_in_euro == result.reference.total_npv_in_euro
        assert result.plan.total_npv_in_euro.best_estimate == pytest.approx(3600.0)

    def test_a_let_house_insulated_in_year_1(self):
        """Year 1 costs what the reference costs, 2,433.48 euro, plus the insulation at the price of year 1, 4,800 x 1.02 = 4,896."""
        plan, reference = (document["annual"][1]["total_nominal_in_euro"]["best"] for document in self._let_house(1))
        assert plan == pytest.approx(reference + 4896.0)

    def test_the_figures_of_year_1(self):
        """Energy, bill and CO2 of year 1 are the reference's when the first stage starts in year 1, and the stage's when in year 0."""
        late, reference = self._let_house(1)
        early, _reference = self._let_house(0)
        assert late["energy_year1"] == reference["energy_year1"] != early["energy_year1"]
        assert late["co2"]["operational_year1_in_kg"] == reference["co2"]["operational_year1_in_kg"]
        assert late["co2"]["by_year_in_kg"][2] == early["co2"]["by_year_in_kg"][2]

    @staticmethod
    def _let_house(envelope_year: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """The plan and the reference of `LetHome`, whose envelope is insulated in the given year."""
        document = LetHome.document(ActorScope.SYSTEM, [[], [], []], envelope_year=envelope_year)
        return document["plan"], document["reference"]

    def test_moving_a_stage_changes_nothing_before_it(self, evaluate):
        """The wall in year 3 or in year 7: the same entries before year 3 and the same bill in year 3."""
        early, late = (evaluate(Bills.stage(0, [], 1000.0), Bills.stage(year, [Bills.WALL], 400.0)) for year in (3, 7))
        before = [
            [(entry.year, entry.category, entry.subject, entry.amount_in_euro) for entry in result.plan.timeline.entries if entry.year < 3]
            for result in (early, late)
        ]
        assert before[0] == before[1] and before[0]
        assert Bills.running(early)[3] == Bills.running(late)[3] == 300.0

    def test_the_heat_of_the_start_year_is_the_stage_befores(self, evaluate):
        """10,000 kWh in the years 1 to 4 and 4,000 in 5 to 12: 72,000 kWh over twelve years are 6,000 a year without interest."""
        result = evaluate(Bills.stage(0, [], 1000.0, heat_in_kwh=10000.0), Bills.stage(4, [Bills.WALL], 400.0, heat_in_kwh=4000.0))
        assert result.plan.assumptions is not None
        assert result.plan.assumptions.annual_heat_demand_in_kwh == pytest.approx(6000.0)


class TestWhatIsRenewed:
    """The parts of a stage count as installed from its start year, also in what is renewed that year."""

    HEAT_PUMP = House.HEAT_PUMP

    @classmethod
    def _inventory(cls, replaced: bool) -> List[ExistingAsset]:
        """The house's heat pump, eight years old with a life of ten, so due in year 2; replaced by a boiler or kept."""
        return [
            ExistingAsset(
                asset_class=cls.HEAT_PUMP, size=10.0, size_unit=Units.KILOWATT, installation_year=SyntheticPlan.YEAR - 8,
                replaced_by_asset_classes=[ComponentType.GAS_HEATER] if replaced else [],
            )
        ]

    @pytest.mark.parametrize("year, renewals", [(1, []), (2, []), (3, [(2, 700.0)])])
    def test_an_old_part_due_in_the_year_it_is_replaced(self, evaluate, year, renewals):
        """A heat pump of 700 euro due in year 2 is not renewed when a boiler replaces it in year 2, but is when in year 3."""
        old = House.part("old", self.HEAT_PUMP, 700.0, 10.0)
        boiler = House.part("boiler", ComponentType.GAS_HEATER, 900.0, 40.0)
        result = evaluate(
            Bills.stage(0, [old], 1000.0, self._inventory(False)), Bills.stage(year, [boiler], 400.0, self._inventory(True))
        )
        assert House.flows(result, CostCategory.REPLACEMENT) == ({"old": renewals} if renewals else {})
        assert House.flows(result, CostCategory.INVESTMENT) == {"boiler": [(year, 900.0)]}

    @pytest.mark.parametrize("year", [1, 2, 3])
    def test_an_old_part_that_stays_is_renewed_once(self, evaluate, year):
        """The kept heat pump is renewed in year 2, once, whether a stage starts before, in or after that year."""
        old = House.part("old", self.HEAT_PUMP, 700.0, 10.0)
        result = evaluate(
            Bills.stage(0, [old], 1000.0, self._inventory(False)), Bills.stage(year, [old, Bills.WALL], 400.0, self._inventory(False))
        )
        assert House.flows(result, CostCategory.REPLACEMENT) == {"old": [(2, 700.0)]}

    @pytest.mark.parametrize("year", [4, 5, 6])
    def test_a_part_of_the_plan_that_stays_is_renewed_once(self, evaluate, year):
        """A pump of the plan with a life of five years, bought in year 0, is renewed in the years 5 and 10 whenever the wall comes."""
        pump = House.part("pump", self.HEAT_PUMP, 700.0, 5.0)
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(0, [pump], 700.0), Bills.stage(year, [pump, Bills.WALL], 400.0))
        assert House.flows(result, CostCategory.REPLACEMENT) == {"pump": [(5, 700.0), (10, 700.0)]}

    @pytest.mark.parametrize("year, renewals", [(4, []), (5, []), (6, [(5, 700.0)])])
    def test_a_part_of_the_plan_due_in_the_year_it_leaves(self, evaluate, year, renewals):
        """The same pump is not renewed in year 5 by a plan that has no pump from year 5 on."""
        pump = House.part("pump", self.HEAT_PUMP, 700.0, 5.0)
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(0, [pump], 700.0), Bills.stage(year, [Bills.WALL], 400.0))
        assert House.flows(result, CostCategory.REPLACEMENT) == ({"pump": renewals} if renewals else {})

    @pytest.mark.parametrize("year, reserve", [(5, 0.0), (6, 700.0 / 12.0)])
    def test_the_reserve_saves_for_the_renewals_the_plan_makes(self, evaluate, year, reserve):
        """The operating view sets 700 / 12 euro a year aside for the renewal of year 5, and nothing when the pump leaves in year 5."""
        pump = House.part("pump", self.HEAT_PUMP, 700.0, 5.0)
        view = replace(brownfield_perspective(), installation_context=InstallationContext.OPERATING_ONLY)
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(0, [pump], 700.0), Bills.stage(year, [Bills.WALL], 400.0), view=view)
        paid = [entry.amount_in_euro.best_estimate for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT_RESERVE]
        assert paid and paid == pytest.approx([reserve] * len(paid))

    def test_a_stage_of_the_last_year_decides_what_the_house_is_worth(self, evaluate):
        """The wall bought in year 0 leaves in year 12 and earns nothing; the pump of year 12 is worth its price, 700 euro."""
        pump = House.part("pump", self.HEAT_PUMP, 700.0, 10.0)
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(0, [Bills.WALL], 400.0), Bills.stage(12, [pump], 100.0))
        assert House.residuals(result) == {"pump": [(12, -700.0)]}
        assert Bills.running(result)[1:] == [120.0] * 12


class TestTheDocument:
    """`annual[].stage` is the stage the house is run in; purchases, loans and rows name the stage that bought."""

    @staticmethod
    def _plan(result: StagedResult, view: Perspective, **options: Any) -> Dict[str, Any]:
        """The document's plan, checked against the schema."""
        document = StagedDocument(result, Bills.PARAMETERS, view, **options).to_json()
        StagedDocument.validate(document)
        plan: Dict[str, Any] = document["plan"]
        return plan

    def test_the_stage_of_each_year_and_the_start_of_the_stage(self, evaluate):
        """A wall of year 3: its start is an event of year 3, whose bill is still that of the stage before."""
        annual = self._plan(evaluate(Bills.stage(0, [], 1000.0), Bills.stage(3, [Bills.WALL], 400.0)), brownfield_perspective())["annual"]
        assert [row["stage"] for row in annual] == [0] * 4 + [1] * 9
        assert [row["year"] for row in annual if any(event["kind"] == "stage_start" for event in row["events"])] == [3]

    def test_a_loan_names_the_stage_that_borrows(self, evaluate):
        """Stage 1 borrows in year 0 and stage 2 in year 3, though the house is still run in stage 1 in year 3."""
        view = replace(brownfield_perspective(), financing=FinancingPlan(term_in_years=5))
        roof = House.part("roof", ComponentType.WARM_ROOF_INSULATION, 2000.0, 40.0)
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(0, [Bills.WALL], 400.0), Bills.stage(3, [Bills.WALL, roof], 300.0), view=view)
        loans = self._plan(result, view)["financing"]["loans"]
        assert [(loan["stage"], loan["principal_in_euro"]["best"]) for loan in loans] == [(1, 5000.0), (2, 2000.0)]
        assert [year for year, paid in enumerate(loans[1]["debt_service_by_year_in_euro"]) if paid["best"]] == [4, 5, 6, 7, 8]

    def test_a_part_without_a_price_has_its_row_in_a_stage_of_the_last_year(self, evaluate):
        """Such a part books no money; the stage of year 12 is never run, but its row is stated all the same."""
        free = House.part("free", ComponentType.WARM_ROOF_INSULATION, 0.0, 40.0)
        result = evaluate(Bills.stage(0, [], 1000.0), Bills.stage(12, [free], 1000.0))
        view = brownfield_perspective()
        rows = self._plan(result, view, unpriced_subjects=["free"])["by_subject"]
        assert [row["unpriced"] for row in rows if row["subject"] == "free"] == [True]
