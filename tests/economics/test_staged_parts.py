"""Every part a staged plan buys is booked, also beside an earlier part of the same asset class.

A later stage's register used to be asked by asset class alone, so the second part of one class counted as the first one
and its purchase never reached the timeline. The plans here state every price as an override, a ten-year life, and a
2 % investment escalation rate over twenty years, so every expected figure is a price times 1.02 to the power of its year.
"""

from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Tuple

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.context_resolution import installation_verdict
from hisim.economics.evaluator import EconomicEvaluator, SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext
from hisim.economics.staged import IncrementSubjects, Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_register import PlannedPart, StagedRegister
from hisim.economics.staged_standing_units import StandingUnits
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.economics.synthetic_stages import SyntheticPlan, brownfield_perspective, device_facts, entry_signature, state_inputs, write_database

pytestmark = pytest.mark.base


class Plans:
    """Builds and prices the plans of this module; its constants are the parts' asset classes and the assumptions."""

    FACADE = ComponentType.WALL_EXTERNAL_INSULATION
    BASEMENT = ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION
    CONTROLLER = ComponentType.ENERGY_MANAGEMENT_SYSTEM
    ESCALATION_RATE = 0.02
    HORIZON = 20

    #: Investment-class categories, whose entries `purchases` lists.
    PURCHASES = (CostCategory.INVESTMENT, CostCategory.REPLACEMENT)

    @staticmethod
    def part(subject: str, asset_class: ComponentType, price_in_euro: float, size: float = 10.0, count: int = 1) -> SubjectCostFacts:
        """One part with every price stated; `price_in_euro` is the price of one unit."""
        return SubjectCostFacts(subject, replace(device_facts(asset_class, size, price_in_euro), count=count))

    @staticmethod
    def asset(asset_class: ComponentType, year: int, replaced_by: Sequence[ComponentType] = (), price_in_euro: float = 1000.0) -> ExistingAsset:
        """One inventory entry with a stated price and no removal cost."""
        return ExistingAsset(
            asset_class=asset_class,
            size=10.0,
            size_unit=Units.KILOWATT,
            installation_year=year,
            replaced_by_asset_classes=list(replaced_by),
            replacement_cost_override_in_euro=UncertainValue.exact(price_in_euro),
            removal_cost_in_euro=UncertainValue.exact(0.0),
        )

    @staticmethod
    def stage(from_year: int, parts: Sequence[SubjectCostFacts], inventory: Sequence[ExistingAsset] = ()) -> Stage:
        """One stage with the given parts and inventory."""
        inputs = state_inputs([], SyntheticPlan.BASELINE_ELECTRICITY_IN_KWH, register=ExistingAssetRegister(assets=list(inventory)))
        return Stage(inputs=replace(inputs, cost_facts=list(parts)), from_year=from_year, label=f"year {from_year}")

    @classmethod
    def parameters(cls) -> EconomicParameters:
        """The assumptions of every plan."""
        return EconomicParameters(
            observation_period_in_years=cls.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
            investment_price_escalation_rate=cls.ESCALATION_RATE,
        )

    @classmethod
    def purchases(cls, result: StagedResult, reference: bool = False) -> Dict[str, List[Tuple[int, float]]]:
        """Subject -> `(year, price at year-0 prices in euro)` of every purchase and replacement, in year order."""
        found: Dict[str, List[Tuple[int, float]]] = {}
        for entry in (result.reference if reference else result.plan).timeline.entries:
            if entry.category in cls.PURCHASES and entry.amount_in_euro.best_estimate:
                price = entry.amount_in_euro.best_estimate / (1.0 + cls.ESCALATION_RATE) ** entry.year
                found.setdefault(entry.subject, []).append((entry.year, round(price, 2)))
        return {subject: sorted(rows) for subject, rows in found.items()}


@pytest.fixture(name="evaluate", scope="module")
def fixture_evaluate(tmp_path_factory):
    """A function that prices stages under `Plans.parameters`, over the synthetic database without device rows."""
    database = write_database(str(tmp_path_factory.mktemp("parts_database")))

    def evaluate(*stages: Stage) -> StagedResult:
        return StagedEvaluator(database).evaluate(list(stages), Plans.parameters(), brownfield_perspective())

    evaluate.database = database  # type: ignore[attr-defined]  # the plain evaluation of one stage needs it too
    return evaluate


class TestASecondPartOfOneClass:
    """A part bought beside an earlier one of its class is paid for, ages and is replaced on its own."""

    def test_the_south_facade_is_bought_after_the_north_facade(self, evaluate):
        """10,000 in year 1 and 8,000 in year 4, each renewed ten years later; the 8,000 used to be missing."""
        north, south = Plans.part("north", Plans.FACADE, 10000.0), Plans.part("south", Plans.FACADE, 8000.0)
        result = evaluate(Plans.stage(0, []), Plans.stage(1, [north]), Plans.stage(4, [north, south]))
        assert Plans.purchases(result) == {"north": [(1, 10000.0), (11, 10000.0)], "south": [(4, 8000.0), (14, 8000.0)]}

    def test_the_basement_is_insulated_after_the_foundation(self, evaluate):
        """25,180 in year 3, although the floor's inventory entry was replaced by the foundation insulation in year 1."""
        foundation, basement = Plans.part("foundation", Plans.BASEMENT, 9000.0), Plans.part("basement", Plans.BASEMENT, 25180.0)
        floor = Plans.part("envelope_floor", Plans.BASEMENT, 1000.0)
        kept, replaced = Plans.asset(Plans.BASEMENT, 2020), Plans.asset(Plans.BASEMENT, 2020, [Plans.BASEMENT])
        result = evaluate(
            Plans.stage(0, [floor], [kept]),
            Plans.stage(1, [foundation], [replaced]),
            Plans.stage(3, [foundation, basement], [replaced]),
        )
        assert Plans.purchases(result) == {"foundation": [(1, 9000.0), (11, 9000.0)], "basement": [(3, 25180.0), (13, 25180.0)]}
        # The floor of 2020 is written off once, 5 of its 10 years old in year 1 (2025): half of 1,000 euro.
        assert result.per_stage[1].sunk_cost_written_off_in_euro.best_estimate == pytest.approx(500.0)
        assert result.per_stage[2].sunk_cost_written_off_in_euro.best_estimate == 0.0

    def test_an_energy_management_system_beside_a_battery_controller(self, evaluate):
        """A planned controller stays when a planned energy management system of the same class joins it."""
        controller, system = Plans.part("BatteryController", Plans.CONTROLLER, 500.0, 1.0), Plans.part("EMS", Plans.CONTROLLER, 1500.0, 1.0)
        result = evaluate(Plans.stage(0, []), Plans.stage(2, [controller]), Plans.stage(5, [controller, system]))
        assert Plans.purchases(result) == {"BatteryController": [(2, 500.0), (12, 500.0)], "EMS": [(5, 1500.0), (15, 1500.0)]}

    def test_parts_of_three_stages_keep_their_own_schedules(self, evaluate):
        """A later stage that keeps both parts buys nothing and moves no renewal; neither does a fourth."""
        north, south = Plans.part("north", Plans.FACADE, 10000.0), Plans.part("south", Plans.FACADE, 8000.0)
        both = [north, south]
        result = evaluate(Plans.stage(0, []), Plans.stage(1, [north]), Plans.stage(4, both), Plans.stage(6, both), Plans.stage(12, both))
        assert Plans.purchases(result) == {"north": [(1, 10000.0), (11, 10000.0)], "south": [(4, 8000.0), (14, 8000.0)]}
        assert result.charged_subjects_by_stage[3] == {} and result.charged_subjects_by_stage[4] == {}

    def test_payers_and_breakdowns_still_sum_to_the_total(self, evaluate):
        """The added purchase is in every pivot of the plan, not only on the timeline."""
        north, south = Plans.part("north", Plans.FACADE, 10000.0), Plans.part("south", Plans.FACADE, 8000.0)
        plan = evaluate(Plans.stage(0, []), Plans.stage(1, [north]), Plans.stage(4, [north, south])).plan
        for pivot in (plan.npv_by_payer, plan.npv_by_category, plan.npv_by_component):
            assert sum(band.best_estimate for band in pivot.values()) == pytest.approx(plan.total_npv_in_euro.best_estimate)


class TestAPartThatLeaves:
    """A part another one of its class replaces is written off once; a removed part answers for nothing later."""

    def test_a_planned_part_replaced_by_another_is_written_off(self):
        """Bought in year 2, replaced in year 6 of ten: the new one is bought, the old one is not renewed.

        The written-off value needs a price for the old part, which a planned part takes from the cost database; the
        synthetic one has no row, so the register the stage is evaluated with is asserted instead of the value.
        """
        old, new = Plans.part("old", Plans.CONTROLLER, 500.0), Plans.part("new", Plans.CONTROLLER, 700.0)
        stages = [Plans.stage(0, []), Plans.stage(2, [old]), Plans.stage(6, [new])]
        charged = [{}, {"old": 1.0}, {"new": 1.0}]
        register = StagedRegister.of_stage([stage.inputs for stage in stages], [0, 2, 6], charged, frozenset(), SyntheticPlan.YEAR, StandingUnits())
        assert [(asset.subject, asset.stated_age_in_years) for asset in register.assets] == [("new", 4)]
        verdict = installation_verdict(Plans.CONTROLLER, InstallationContext.BROWNFIELD, register, "new")
        assert verdict.is_new_investment and verdict.replaced_asset is register.assets[0]

    def test_one_old_part_is_written_off_by_one_of_two_new_ones(self):
        """Two new parts of the class arrive as the old one leaves: the first replaces it, the second is only bought."""
        old, first, second = (Plans.part(name, Plans.CONTROLLER, 500.0) for name in ("old", "first", "second"))
        inputs = [Plans.stage(0, parts).inputs for parts in ([], [old], [first, second])]
        register = StagedRegister.of_stage(inputs, [0, 2, 6], [{}, {"old": 1.0}, {"first": 1.0, "second": 1.0}], frozenset(), SyntheticPlan.YEAR, StandingUnits())
        assert [asset.subject for asset in register.assets] == ["first"]

    def test_two_old_parts_are_replaced_by_two_new_ones(self):
        """Each new part writes off one old one, in the order of the cost facts."""
        old = [Plans.part(name, Plans.CONTROLLER, 500.0, size) for name, size in (("a", 1.0), ("b", 2.0))]
        new = [Plans.part(name, Plans.CONTROLLER, 500.0) for name in ("c", "d")]
        inputs = [Plans.stage(0, parts).inputs for parts in ([], old, new)]
        register = StagedRegister.of_stage(inputs, [0, 2, 6], [{}, {"a": 1.0, "b": 1.0}, {"c": 1.0, "d": 1.0}], frozenset(), SyntheticPlan.YEAR, StandingUnits())
        assert [(asset.subject, asset.size) for asset in register.assets] == [("c", 1.0), ("d", 2.0)]

    def test_two_old_parts_replaced_by_one_are_refused(self):
        """One subject replaces one asset: the verdict names both old parts instead of dropping one in silence."""
        old = [Plans.part(name, Plans.CONTROLLER, 500.0) for name in ("a", "b")]
        inputs = [Plans.stage(0, parts).inputs for parts in ([], old, [Plans.part("c", Plans.CONTROLLER, 500.0)])]
        register = StagedRegister.of_stage(inputs, [0, 2, 6], [{}, {"a": 1.0, "b": 1.0}, {"c": 1.0}], frozenset(), SyntheticPlan.YEAR, StandingUnits())
        with pytest.raises(ValueError, match="2 register entries are replaced by"):
            installation_verdict(Plans.CONTROLLER, InstallationContext.BROWNFIELD, register, "c")

    def test_a_removed_part_answers_for_no_later_one(self, evaluate):
        """Bought in year 1, gone in year 3: the part of the same class bought in year 5 is paid for."""
        first, later = Plans.part("first", Plans.CONTROLLER, 500.0), Plans.part("later", Plans.CONTROLLER, 700.0)
        result = evaluate(Plans.stage(0, []), Plans.stage(1, [first]), Plans.stage(3, []), Plans.stage(5, [later]))
        assert Plans.purchases(result) == {"first": [(1, 500.0)], "later": [(5, 700.0), (15, 700.0)]}

    def test_a_part_removed_and_bought_again_is_bought_twice(self, evaluate):
        """The same name back in year 5 is a new purchase with its own schedule, not the part removed in year 3."""
        part = Plans.part("part", Plans.CONTROLLER, 500.0)
        result = evaluate(Plans.stage(0, []), Plans.stage(1, [part]), Plans.stage(3, []), Plans.stage(5, [part]))
        assert Plans.purchases(result) == {"part": [(1, 500.0), (5, 500.0), (15, 500.0)]}


class TestAnInventoryAssetBesideAPlannedPart:
    """An inventory entry belongs to the part the house had in the reference; a planned part never shares it."""

    HOUSE = Plans.part("house", Plans.CONTROLLER, 1000.0)
    ADDED = Plans.part("added", Plans.CONTROLLER, 700.0)

    def test_the_planned_part_is_bought_and_the_houses_own_keeps_its_age(self, evaluate):
        """Installed in 2018 with a ten-year life: renewed in years 4 and 14, as on the reference; the added part in year 2."""
        entry = Plans.asset(Plans.CONTROLLER, 2018)
        result = evaluate(
            Plans.stage(0, [self.HOUSE], [entry]),
            Plans.stage(2, [self.HOUSE, self.ADDED], [entry]),
            Plans.stage(3, [self.HOUSE, self.ADDED], [entry]),
        )
        assert Plans.purchases(result, reference=True) == {"house": [(4, 1000.0), (14, 1000.0)]}
        assert Plans.purchases(result) == {"house": [(4, 1000.0), (14, 1000.0)], "added": [(2, 700.0), (12, 700.0)]}

    def test_the_houses_part_is_replaced_after_a_planned_one_joined_it(self, evaluate):
        """The declared replacement of year 5 buys the house's part anew and leaves the part of year 2 alone.

        The declaration names the class only, which the planned part has too; charging that one again would move its
        renewal by five years.
        """
        kept = Plans.asset(Plans.CONTROLLER, 2023)
        replaced = Plans.asset(Plans.CONTROLLER, 2023, [Plans.CONTROLLER])
        both = [self.HOUSE, self.ADDED]
        result = evaluate(Plans.stage(0, [self.HOUSE], [kept]), Plans.stage(2, both, [kept]), Plans.stage(5, both, [replaced]))
        assert result.charged_subjects_by_stage[2] == {"house": 1.0}
        assert Plans.purchases(result) == {"house": [(5, 1000.0), (15, 1000.0)], "added": [(2, 700.0), (12, 700.0)]}
        assert result.per_stage[2].sunk_cost_written_off_in_euro.best_estimate > 0.0

    def test_an_undeclared_entry_keeps_a_part_that_only_changed_its_name(self, evaluate):
        """Without a declared replacement a same-class entry means "kept", also under a new name."""
        entry = Plans.asset(Plans.CONTROLLER, 2024)
        result = evaluate(Plans.stage(0, [self.HOUSE], [entry]), Plans.stage(0, [self.ADDED], [entry]))
        assert Plans.purchases(result) == {"added": [(10, 700.0)]}

    def test_an_entry_whose_part_was_removed_keeps_no_later_one(self, evaluate):
        """The house's part is gone from year 2 on, so the one of year 4 is bought."""
        entry = Plans.asset(Plans.CONTROLLER, 2023)
        result = evaluate(Plans.stage(0, [self.HOUSE], [entry]), Plans.stage(2, [], [entry]), Plans.stage(4, [self.ADDED], [entry]))
        assert Plans.purchases(result) == {"added": [(4, 700.0), (14, 700.0)]}

    def test_two_entries_of_one_class_answer_two_parts(self, evaluate):
        """One part in the reference, two entries: the second entry answers the next part, and a third part is bought."""
        entries = [Plans.asset(Plans.CONTROLLER, 2018), Plans.asset(Plans.CONTROLLER, 2023)]
        third = Plans.part("third", Plans.CONTROLLER, 300.0)
        result = evaluate(Plans.stage(0, [self.HOUSE], entries), Plans.stage(0, [self.HOUSE, self.ADDED, third], entries))
        assert Plans.purchases(result) == {
            "house": [(4, 1000.0), (14, 1000.0)],
            "added": [(9, 700.0), (19, 700.0)],
            "third": [(0, 300.0), (10, 300.0)],
        }

    def test_two_house_parts_share_one_entry_as_on_the_reference(self, evaluate):
        """The reference answers both of the house's parts by class; the plan must not differ from it."""
        entry = Plans.asset(Plans.CONTROLLER, 2018)
        parts = [self.HOUSE, self.ADDED]
        result = evaluate(Plans.stage(0, parts, [entry]), Plans.stage(2, parts, [entry]))
        assert Plans.purchases(result) == Plans.purchases(result, reference=True)
        assert result.comparison.npv_delta_in_euro.best_estimate == pytest.approx(0.0)

    def test_one_stage_equals_the_plain_evaluation(self, evaluate):
        """Two parts of one class and one entry, evaluated plainly and as a plan of one stage: entry for entry equal."""
        stage = Plans.stage(0, [self.HOUSE, self.ADDED], [Plans.asset(Plans.CONTROLLER, 2018)])
        plain = EconomicEvaluator(evaluate.database, Plans.parameters(), book_anyway_credit=False).evaluate(stage.inputs, brownfield_perspective())
        assert entry_signature(evaluate(stage).plan.timeline.entries) == entry_signature(plain.timeline.entries)


class TestMoreOfAPart:
    """More units of a part are an increment, as more size is: bought, aged and renewed on their own."""

    #: The asset class standing for a home charger, which HiSim prices under no class of its own.
    CHARGER = ComponentType.CAR_BATTERY
    INCREMENT = IncrementSubjects.name("charger", 2)

    @classmethod
    def _chargers(cls, count: int, size_in_kilowatt: float = 11.0, price_in_euro: float = 1377.0) -> List[SubjectCostFacts]:
        """`count` home chargers at `price_in_euro` each."""
        return [Plans.part("charger", cls.CHARGER, price_in_euro, size_in_kilowatt, count)]

    def _plan(self, evaluate, *later: Tuple[int, List[SubjectCostFacts]]) -> StagedResult:
        """No charger, one from year 1, then the given stages."""
        result: StagedResult = evaluate(Plans.stage(0, []), Plans.stage(1, self._chargers(1)), *(Plans.stage(year, parts) for year, parts in later))
        return result

    def test_a_second_charger_is_bought(self, evaluate):
        """1,377 in year 1 and 1,377 in year 4, not 1,377 once; each is renewed after ten years."""
        result = self._plan(evaluate, (4, self._chargers(2)))
        assert Plans.purchases(result) == {"charger": [(1, 1377.0), (11, 1377.0)], self.INCREMENT: [(4, 1377.0), (14, 1377.0)]}
        assert StagedEvaluator.charged_subjects(result.stages, 2) == {"charger": 1.0}

    def test_count_and_size_growing_together_buy_the_difference(self, evaluate):
        """One of 11 kW to two of 22 kW: 33 kW more at 2,000 per 22 kW, 3,000 in all."""
        result = self._plan(evaluate, (4, self._chargers(2, 22.0, 2000.0)))
        assert Plans.purchases(result)[self.INCREMENT] == [(4, 3000.0), (14, 3000.0)]
        pieces = [(part.facts.size, part.facts.count) for part in result.stages[2].inputs.cost_facts]
        assert pieces == [(11.0, 1), (33.0, 1)]
        assert sum(part.facts.share_of_energy_sold for part in result.stages[2].inputs.cost_facts) == pytest.approx(1.0)

    def test_fewer_units_buy_nothing(self, evaluate):
        """Two chargers in year 4 and one again in year 6: nothing is bought and the increment is not renewed."""
        result = self._plan(evaluate, (4, self._chargers(2)), (6, self._chargers(1)))
        assert Plans.purchases(result) == {"charger": [(1, 1377.0), (11, 1377.0)], self.INCREMENT: [(4, 1377.0)]}

    def test_the_base_is_replaced_after_an_increment(self):
        """Another charger takes the place of the enlarged one: it is bought, and base and increment are not renewed."""
        stages = [
            Plans.stage(0, []),
            Plans.stage(1, self._chargers(1)),
            Plans.stage(4, self._chargers(2)),
            Plans.stage(6, [Plans.part("other", self.CHARGER, 900.0)]),
        ]
        split = StagedEvaluator.split_increments(stages)
        charged = [{}, {"charger": 1.0}, {self.INCREMENT: 1.0}, {"other": 1.0}]
        register = StagedRegister.of_stage([stage.inputs for stage in split], [0, 1, 4, 6], charged, frozenset(), SyntheticPlan.YEAR, StandingUnits())
        assert [(asset.subject, asset.stated_age_in_years) for asset in register.assets] == [("other", 5)]

    @pytest.mark.parametrize(
        "before, after, increment",
        [
            ((5.0, 1), (8.0, 1), (3.0, 1)),  # bigger
            ((5.0, 1), (5.0, 3), (5.0, 2)),  # more of the same
            ((5.0, 2), (8.0, 2), (3.0, 2)),  # each of two is bigger
            ((5.0, 1), (8.0, 3), (9.5, 2)),  # 5 kW to 24 kW: 19 kW in two units
            ((5.0, 2), (12.0, 1), (2.0, 1)),  # 10 kW to 12 kW
        ],
    )
    def test_the_increment_is_the_quantity_added(self, before, after, increment):
        """Size times count of the increment is what the stage has more than the one before."""

        def facts(size: float, count: int) -> ComponentCostFacts:
            return replace(device_facts(ComponentType.PV, size, 1000.0), count=count, embodied_co2_override_in_kg=240.0)

        # pylint: disable=protected-access  # the pricing of an increment has no public surface of its own
        bought = StagedEvaluator._increment_facts(SubjectCostFacts("pv", facts(*after)), "increment", facts(*before)).facts
        assert (bought.size, bought.count) == increment
        assert bought.own_register_entry
        # A stated price is per unit and a stated CO2 mass for the whole installation: both follow the quantity.
        added, whole = bought.size * bought.count, after[0] * after[1]
        assert bought.investment_cost_override_in_euro is not None
        assert bought.investment_cost_override_in_euro.best_estimate * bought.count == pytest.approx(1000.0 * added / after[0])
        assert bought.embodied_co2_override_in_kg == pytest.approx(240.0 * added / whole)

    @pytest.mark.parametrize(
        "before, after, is_whole",
        [((5.0, 2), (5.0, 1), True), ((5.0, 1), (5.0, 2), False), ((0.0, 1), (5.0, 1), True), ((10.0, 1), (5.0, 2), False)],
    )
    def test_less_quantity_is_one_unit_again(self, before, after, is_whole):
        """A smaller size times count, or growth from nothing, is held whole; the same quantity in more units is not less."""
        earlier, now = (replace(device_facts(ComponentType.PV, size, 1000.0), count=count) for size, count in (before, after))
        # pylint: disable=protected-access  # the split has no smaller public surface
        assert StagedEvaluator._held_whole(earlier, now) is is_whole

    def test_pieces_share_the_energy_by_quantity(self):
        """One unit of 5 kW and two more of 5 kW earn one and two thirds of the per-kWh payments."""
        whole, base, more = (Plans.part("pv", ComponentType.PV, 1000.0, 5.0, count) for count in (3, 1, 2))
        # pylint: disable=protected-access  # the split has no smaller public surface
        shares = [piece.facts.share_of_energy_sold for piece in StagedEvaluator._piece_facts(whole, [base, more])]
        assert shares == [pytest.approx(1.0 / 3.0), pytest.approx(2.0 / 3.0)]
        assert StagedEvaluator._piece_facts(whole, [whole]) == [whole]

    def test_an_area_is_one_unit(self, evaluate):
        """A facade of 10 m2 grown to 15 m2 with a count of 1 buys 5 m2 at its price per m2, as before."""
        small, large = Plans.part("facade", Plans.FACADE, 1000.0, 10.0), Plans.part("facade", Plans.FACADE, 1500.0, 15.0)
        result = evaluate(Plans.stage(0, []), Plans.stage(1, [small]), Plans.stage(3, [large]))
        assert Plans.purchases(result)[IncrementSubjects.name("facade", 2)] == [(3, 500.0), (13, 500.0)]


class TestTheRegistersOwnRules:
    """The functions `StagedRegister.of_stage` is built from, asked directly."""

    A, B, C = (Plans.part(name, Plans.CONTROLLER, 500.0) for name in ("a", "b", "c"))

    @staticmethod
    def _inputs(*parts_by_stage: List[SubjectCostFacts]) -> list:
        """The inputs of stages with the given parts."""
        return [Plans.stage(0, parts).inputs for parts in parts_by_stage]

    def test_the_parts_the_plan_bought_and_still_has(self):
        """Part a is the house's, b was bought in year 1 and removed, c bought in year 3; the size-0 part is not installed."""
        nothing = Plans.part("nothing", Plans.FACADE, 0.0, 0.0)
        inputs = self._inputs([self.A], [self.A, self.B], [self.A, self.C, nothing])
        charged: List[Dict[str, float]] = [{"a": 1.0}, {"b": 1.0}, {"c": 1.0, "nothing": 1.0, "a quoted measure without facts": 1.0}]
        # pylint: disable=protected-access  # a rule of the register, tested alone
        bought, classes = StagedRegister._bought_earlier(inputs, [0, 1, 3], charged)
        assert bought == {"c": PlannedPart(self.C.facts, 3)}
        assert classes == {Plans.CONTROLLER}

    def test_an_entry_is_free_only_without_a_part_of_its_own(self):
        """One entry: taken while a is there or gone earlier, free when a leaves as b arrives or when nobody had it."""
        entry = Plans.asset(Plans.CONTROLLER, 2018)

        def free(*parts_by_stage: List[SubjectCostFacts], bought: Sequence[str] = ()) -> int:
            return len(StagedRegister.unclaimed([entry], Plans.CONTROLLER, self._inputs(*parts_by_stage), bought))

        assert free([self.A], [self.A, self.B]) == 0
        assert free([self.A], [], [self.B]) == 0
        assert free([self.A], [self.B]) == 1
        assert free([], [self.B]) == 1
        # b was bought beside a; its leaving frees no entry of the house.
        assert free([self.A], [self.A, self.B], [self.A, self.C], bought=["b"]) == 0

    def test_a_planned_parts_entry(self):
        """Bought in year 3: -3 years old when kept, 5 years old when replaced in year 8, and dated 2027 either way."""
        part = PlannedPart(self.A.facts, 3)
        kept, replaced = part.entry("a", 2024), part.entry("b", 2024, replaced_in_year=8)
        assert (kept.subject, kept.stated_age_in_years, kept.replaced_by_asset_classes) == ("a", -3, [])
        assert (replaced.subject, replaced.stated_age_in_years, replaced.replaced_by_asset_classes) == ("b", 5, [Plans.CONTROLLER])
        assert kept.installation_year == replaced.installation_year == 2027

    def test_a_part_that_left_and_came_back_is_not_the_inventorys(self):
        """The inventory's controller left with a in year 1; a declared replacement later does not buy the new a again."""
        kept, replaced = Plans.asset(Plans.CONTROLLER, 2018), Plans.asset(Plans.CONTROLLER, 2018, [Plans.CONTROLLER])
        stages = (Plans.stage(0, [self.A], [kept]), Plans.stage(1, [], [kept]), Plans.stage(2, [self.A], [kept]), Plans.stage(5, [self.A], [replaced]))
        # pylint: disable=protected-access  # a rule of the charge table, tested alone
        assert StagedEvaluator._newly_replaced_subjects(stages, 3) == frozenset()
        assert StagedEvaluator._newly_replaced_subjects((stages[0], stages[3]), 1) == {"a"}


class TestTheVerdictReadsTheNameFirst:
    """`installation_verdict` looks for an entry bound to the subject before it looks for one of its class."""

    @staticmethod
    def _asset(year: int, subject: Optional[str] = None) -> ExistingAsset:
        """A controller of the given year, bound to a subject or not."""
        return replace(Plans.asset(Plans.CONTROLLER, year), subject=subject)

    def _kept(self, assets: List[ExistingAsset], subject: Optional[str], own_register_entry: bool = False) -> Optional[ExistingAsset]:
        """The entry the subject is kept by."""
        return installation_verdict(Plans.CONTROLLER, InstallationContext.BROWNFIELD, ExistingAssetRegister(assets), subject, own_register_entry).kept_asset

    def test_the_bound_entry_wins_over_the_one_of_the_class(self):
        """The part ages from its own purchase, whatever else of its class is in the register."""
        house, own = self._asset(2010), self._asset(2025, "added")
        assert self._kept([house, own], "added") is own
        assert self._kept([house, own], "house") is house

    def test_an_entry_of_another_part_is_not_seen(self):
        """The facade_north entry does not keep facade_south."""
        assert self._kept([self._asset(2025, "north")], "south") is None
        assert self._kept([self._asset(2025, "north")], None) is None

    def test_an_increment_sees_only_its_own_entry(self):
        """An entry of the class without a name is the enlarged unit's, not the increment's."""
        assert self._kept([self._asset(2010)], "increment", own_register_entry=True) is None


class TestAnEntryTheInventoryBinds:
    """An inventory entry bound to one part (`ExistingAsset.subject`) speaks for that part, whatever its class."""

    #: One class for the house's old foundation insulation, the new one and the basement's.
    GROUND = ComponentType.GROUND_EXTERNAL_INSULATION

    @classmethod
    def _part(cls, subject: str, price_in_euro: float) -> SubjectCostFacts:
        """One ground insulation answered by its own register entry only."""
        part = Plans.part(subject, cls.GROUND, price_in_euro)
        return SubjectCostFacts(subject, replace(part.facts, own_register_entry=True))

    @classmethod
    def _entry(cls, subject: str, replaced_by: Sequence[ComponentType] = ()) -> ExistingAsset:
        """The insulation of 2018 with a price of 1,000 EUR, bound to *subject*."""
        return replace(Plans.asset(cls.GROUND, 2018, replaced_by), subject=subject)

    def test_the_kept_part_is_renewed_until_its_replacement_is_bought(self, evaluate):
        """Ten years old in 2028: the reference renews it in years 4 and 14, the plan buys the new one in year 3 instead."""
        kept, new = self._part("existing_foundation", 1000.0), self._part("foundation", 9000.0)
        replaced = self._entry("foundation", [self.GROUND])
        result = evaluate(
            Plans.stage(0, [kept], [self._entry("existing_foundation")]), Plans.stage(3, [new], [replaced]), Plans.stage(5, [new], [replaced])
        )
        assert Plans.purchases(result, reference=True) == {"existing_foundation": [(4, 1000.0), (14, 1000.0)]}
        assert Plans.purchases(result) == {"foundation": [(3, 9000.0), (13, 9000.0)]}
        # Written off by the stage that buys the replacement, and not again by the one that keeps it.
        assert result.per_stage[1].sunk_cost_written_off_in_euro.best_estimate > 0.0
        assert result.per_stage[2].sunk_cost_written_off_in_euro.best_estimate == 0.0

    def test_a_bound_entry_replaces_no_other_part_of_its_class(self, evaluate):
        """The new foundation's entry names the class the house's own basement insulation has; that one is not bought anew."""
        basement, new = Plans.part("basement", self.GROUND, 700.0), self._part("foundation", 9000.0)
        kept_basement = Plans.asset(self.GROUND, 2020)
        result = evaluate(
            Plans.stage(0, [basement], [kept_basement]),
            Plans.stage(3, [basement, new], [kept_basement, self._entry("foundation", [self.GROUND])]),
        )
        assert result.charged_subjects_by_stage[1] == {"foundation": 1.0}
        assert Plans.purchases(result) == {"basement": [(6, 700.0), (16, 700.0)], "foundation": [(3, 9000.0), (13, 9000.0)]}
