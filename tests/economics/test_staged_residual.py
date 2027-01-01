"""Only what is in the house at the end of the period has a residual value, and a replaced part is written off whole.

Every plan here runs twelve years without price escalation, and every part states its price and its life, so each expected
figure is a price times the share of the life left in year 12.
"""

from dataclasses import replace
from typing import Dict, List, Sequence, Tuple

import pytest

from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged import IncrementSubjects, Stage, StagedEvaluator, StagedResult
from hisim.economics.timeline import CostCategory
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units

from tests.economics.synthetic_stages import SyntheticPlan, brownfield_perspective, device_facts, state_inputs, write_database

pytestmark = pytest.mark.base


class House:
    """Builds and prices the plans of this module."""

    INSULATION = ComponentType.WALL_EXTERNAL_INSULATION
    #: The one class the synthetic database has a row for: 1 EUR/kW and a life of ten years.
    HEAT_PUMP = ComponentType.HEAT_PUMP
    HORIZON = 12

    @staticmethod
    def part(subject: str, asset_class: ComponentType, price_in_euro: float, life_in_years: float, size: float = 10.0, count: int = 1) -> SubjectCostFacts:
        """One part with its price per unit and its life stated, and no maintenance."""
        facts = replace(
            device_facts(asset_class, size, price_in_euro), lifetime_override_in_years=life_in_years, count=count,
            maintenance_rate_override=UncertainValue.exact(0.0),
        )
        return SubjectCostFacts(subject, facts)

    @staticmethod
    def stage(from_year: int, parts: Sequence[SubjectCostFacts], inventory: Sequence[ExistingAsset] = ()) -> Stage:
        """One stage with the given parts and inventory; its house uses no energy."""
        inputs = state_inputs([], 0.0, register=ExistingAssetRegister(assets=list(inventory)))
        return Stage(inputs=replace(inputs, cost_facts=list(parts)), from_year=from_year, label=f"year {from_year}")

    @classmethod
    def parameters(cls) -> EconomicParameters:
        """Twelve years at 3 % interest and constant purchase prices."""
        return EconomicParameters(
            observation_period_in_years=cls.HORIZON, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", apply_subsidies=False, investment_price_escalation_rate=0.0,
        )

    @staticmethod
    def flows(result: StagedResult, *categories: CostCategory) -> Dict[str, List[Tuple[int, float]]]:
        """Subject -> `(year, euro)` of the plan's nonzero entries of the given categories."""
        found: Dict[str, List[Tuple[int, float]]] = {}
        for entry in result.plan.timeline.entries:
            if entry.category in categories and entry.amount_in_euro.best_estimate:
                found.setdefault(entry.subject, []).append((entry.year, round(entry.amount_in_euro.best_estimate, 6)))
        return found

    @classmethod
    def residuals(cls, result: StagedResult) -> Dict[str, List[Tuple[int, float]]]:
        """Subject -> its residual value entry."""
        return cls.flows(result, CostCategory.RESIDUAL_VALUE)


@pytest.fixture(name="evaluate", scope="module")
def fixture_evaluate(tmp_path_factory):
    """A function that prices stages under `House.parameters`, over the synthetic database with its heat pump row."""
    database = write_database(str(tmp_path_factory.mktemp("residual_database")), with_heat_pump_entry=True)

    def evaluate(*stages: Stage) -> StagedResult:
        return StagedEvaluator(database).evaluate(list(stages), House.parameters(), brownfield_perspective())

    return evaluate


class TestAPartThatLeft:
    """A part removed or replaced by a stage up to the end of the period earns nothing in the last year."""

    WALL = House.part("wall", House.INSULATION, 4800.0, 40.0)

    def test_insulation_kept_and_insulation_removed(self, evaluate):
        """By hand: 4,800 with 28 of 40 years left is worth 4,800 x 28 / 40 = 3,360 in year 12; gone in year 5, nothing.

        The net present cost of the first plan is therefore 4,800 - 3,360 / 1.03^12 = 4,800 - 3,360 x 0.70137988 =
        2,443.36 euro, that of the second the whole 4,800 (3,360 of it used to be credited there as well).
        """
        kept = evaluate(House.stage(0, []), House.stage(0, [self.WALL]))
        removed = evaluate(House.stage(0, []), House.stage(0, [self.WALL]), House.stage(5, []))

        assert House.residuals(kept) == {"wall": [(12, -3360.0)]}
        assert kept.plan.total_npv_in_euro.best_estimate == pytest.approx(2443.3636, abs=1e-3)
        assert not House.residuals(removed)
        assert removed.plan.total_npv_in_euro.best_estimate == pytest.approx(4800.0)

    @pytest.mark.parametrize("year, value", [(11, []), (12, []), (13, [(12, -3360.0)])])
    def test_the_end_of_the_period_is_the_limit(self, evaluate, year: int, value: List[Tuple[int, float]]):
        """A stage of the last year still removes the part; one of the year after never happens, so the part stays."""
        result = evaluate(House.stage(0, []), House.stage(0, [self.WALL]), House.stage(year, []))
        assert House.residuals(result).get("wall", []) == value

    def test_a_part_bought_in_the_last_year_is_worth_its_price(self, evaluate):
        """Bought in year 12, it is new at the end of year 12: the purchase and its value cancel."""
        result = evaluate(House.stage(0, []), House.stage(12, [self.WALL]))
        assert House.flows(result, CostCategory.INVESTMENT) == {"wall": [(12, 4800.0)]}
        assert House.residuals(result) == {"wall": [(12, -4800.0)]}

    def test_a_part_replaced_by_one_of_another_name(self, evaluate):
        """The old heat pump of year 0 leaves in year 4; the new one has 5 of 13 years left: 1,300 x 5 / 13 = 500."""
        old, new = House.part("old", House.HEAT_PUMP, 2000.0, 30.0), House.part("new", House.HEAT_PUMP, 1300.0, 13.0)
        result = evaluate(House.stage(0, []), House.stage(0, [old]), House.stage(4, [new]))
        assert House.residuals(result) == {"new": [(12, -500.0)]}

    def test_a_part_that_is_declared_but_not_installed_any_more(self, evaluate):
        """A stage that carries the part at size 0 has no such part."""
        absent = House.part("wall", House.INSULATION, 0.0, 40.0, size=0.0)
        result = evaluate(House.stage(0, []), House.stage(0, [self.WALL]), House.stage(5, [absent]))
        assert not House.residuals(result)

    def test_a_part_removed_and_bought_again(self, evaluate):
        """Only the purchase of year 8 is in the house: 36 of 40 years are left, 4,800 x 36 / 40 = 4,320."""
        result = evaluate(House.stage(0, []), House.stage(0, [self.WALL]), House.stage(5, []), House.stage(8, [self.WALL]))
        assert House.residuals(result) == {"wall": [(12, -4320.0)]}

    def test_a_part_two_stages_of_one_year_buy(self, evaluate):
        """The second purchase of year 2 replaces the first at once: 1,000 x 30 / 40 = 750, not the value of both."""
        other = House.part("wall", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 1000.0, 40.0)
        result = evaluate(House.stage(0, []), House.stage(2, [self.WALL]), House.stage(2, [other]))
        assert House.flows(result, CostCategory.INVESTMENT) == {"wall": [(2, 4800.0), (2, 1000.0)]}
        assert House.residuals(result) == {"wall": [(12, -750.0)]}

    def test_the_houses_own_part_renewed_before_it_leaves(self, evaluate):
        """The house's boiler is renewed in year 3 and removed in year 6: the renewal is paid and is worth nothing later."""
        boiler = House.part("boiler", ComponentType.GAS_HEATER, 6000.0, 20.0)
        installed = ExistingAsset(ComponentType.GAS_HEATER, 10.0, Units.KILOWATT, SyntheticPlan.YEAR - 17)
        result = evaluate(House.stage(0, [boiler], [installed]), House.stage(6, [], [installed]))
        assert House.flows(result, CostCategory.REPLACEMENT) == {"boiler": [(3, 6000.0)]}
        assert not House.residuals(result)
        assert [entry.year for entry in result.reference.timeline.entries if entry.category is CostCategory.RESIDUAL_VALUE] == [12]

    def test_an_increment_leaves_with_its_part(self, evaluate):
        """Ten square metres more in year 2, all of it gone in year 6: neither the part nor the increment has a value."""
        larger = House.part("wall", House.INSULATION, 9600.0, 40.0, size=20.0)
        kept = evaluate(House.stage(0, []), House.stage(0, [self.WALL]), House.stage(2, [larger]))
        gone = evaluate(House.stage(0, []), House.stage(0, [self.WALL]), House.stage(2, [larger]), House.stage(6, []))
        # 28 of 40 and 30 of 40 years left of 4,800 each.
        assert House.residuals(kept) == {"wall": [(12, -3360.0)], IncrementSubjects.name("wall", 2): [(12, -3600.0)]}
        assert not House.residuals(gone)

    def test_the_years_the_parts_leave_in(self):
        """A stage that keeps or enlarges a part does not end it; dropping it, size 0 and a new purchase do."""
        kept, dropped, renewed, emptied = (House.part(name, House.INSULATION, 100.0, 40.0) for name in ("kept", "dropped", "renewed", "emptied"))
        nothing = House.part("emptied", House.INSULATION, 0.0, 40.0, size=0.0)
        stages = (House.stage(0, [kept, dropped, renewed, emptied]), House.stage(3, [kept, renewed, nothing]), House.stage(13, [renewed]))
        charged: Tuple[Dict[str, float], ...] = ({}, {"renewed": 1.0}, {})
        # pylint: disable=protected-access  # the one answer to "is it still in the house?", tested alone
        assert StagedEvaluator._leaving_years(stages, 0, charged) == {"dropped": 3, "renewed": 3, "emptied": 3, "kept": 13}
        assert not StagedEvaluator._leaving_years(stages, 2, charged)


class TestTheWrittenOffValue:
    """A part another one replaces is written off with all its units; a part that is only removed is not."""

    @pytest.mark.parametrize("count, sunk_cost_in_euro", [(1, 5.4), (2, 10.8)])
    def test_every_unit_is_written_off(self, evaluate, count: int, sunk_cost_in_euro: float):
        """By hand: 9 kW at the database's 1 EUR/kW with 6 of 10 years left is 9 x 6 / 10 = 5.40 per unit."""
        old, new = House.part("old", House.HEAT_PUMP, 2000.0, 10.0, size=9.0, count=count), House.part("new", House.HEAT_PUMP, 1300.0, 13.0)
        result = evaluate(House.stage(0, []), House.stage(0, [old]), House.stage(4, [new]))
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(sunk_cost_in_euro)

        ledger = result.ledger
        assert ledger is not None
        cited = {ledger.records[index].parameter: ledger.records[index].value for index in result.plan.sunk_cost_provenance_ids_by_subject["new"]}
        assert cited["existing_assets.HEAT_PUMP.size"] == 9.0
        assert cited.get("existing_assets.HEAT_PUMP.count") == (None if count == 1 else float(count))

    def test_a_removed_part_without_a_successor_is_not_written_off(self, evaluate):
        """The rule of the house's own parts holds for a planned part: only a replacement writes the old part off."""
        heat_pump = House.part("heat pump", House.HEAT_PUMP, 2000.0, 10.0)
        installed = ExistingAsset(House.HEAT_PUMP, 10.0, Units.KILOWATT, SyntheticPlan.YEAR - 2)
        own = evaluate(House.stage(0, [heat_pump], [installed]), House.stage(4, [], [installed]))
        planned = evaluate(House.stage(0, []), House.stage(0, [heat_pump]), House.stage(4, []))
        assert own.plan.sunk_cost_written_off_in_euro.best_estimate == planned.plan.sunk_cost_written_off_in_euro.best_estimate == 0.0
