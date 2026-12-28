"""The document marks exactly the figures that simulating a measure's missing energy effect would change.

A measure that changes energy use but has no physics in HiSim yet (hydraulic balancing, an air conditioner) is priced
like any other, while the energy the plan is priced with is simulated without it. ``economics_result.json`` marks the
measure's ``by_subject`` rows and names the figures that leave the effect out
(:class:`hisim.economics.staged_energy_effect.MissingEnergyEffect`). `TestExactlyTheMovedFiguresAreMarked` checks the
rule itself: it prices a plan again with other energy use in the stages that have the measure, and compares the figures
that moved with the marked ones.
"""

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Sequence, Set, Tuple

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EvaluationInputs
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, Perspective
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_cli import StagedCli
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_energy_effect import MissingEnergyEffect
from hisim.economics.staged_inputs import StagedInputs
from hisim.economics.staged_record import EconomicsStageRecord, StageRecordError
from tests.economics.synthetic_stages import StageReports, SyntheticPlan, baseline_stage, brownfield_perspective, burning, envelope_stage, heat_pump_stage

pytestmark = pytest.mark.base


def acted_on(measure_id: str) -> Dict[str, Any]:
    """Return a mapping report's line of one measure the translation acted on."""
    return {"id": measure_id, "status": "approximated", "options": [], "targets": []}


class LetHome:
    """The synthetic plan in Germany: the house as it is, its envelope insulated in year 0, a heat pump in year 4."""

    #: The measures behind the plan's two purchases.
    MEASURE_IDS: ClassVar[Dict[str, str]] = {
        SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation", SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system",
    }
    PARAMETERS: ClassVar[EconomicParameters] = EconomicParameters(
        observation_period_in_years=SyntheticPlan.HORIZON, interest_rate=SyntheticPlan.INTEREST_RATE, country="DE", price_basis_year=2026,
        co2_price_scenario="central", apply_subsidies=False,
    )
    #: How the energy use is changed: much less, less, more, and far more than any measure would, because the payback
    #: year moves in whole years and a tenant, who buys nothing, or a landlord, who earns the feed-in only, is far from the next.
    FACTORS: ClassVar[Tuple[float, ...]] = (0.05, 0.6, 1.7, 60.0)

    @staticmethod
    def perspective(scope: ActorScope) -> Perspective:
        """The brownfield perspective of the whole system, the tenant or the landlord."""
        return replace(brownfield_perspective(), id=scope.name.lower(), actor_scope=scope)

    @staticmethod
    def scaled(inputs: EvaluationInputs, factor: float) -> EvaluationInputs:
        """The inputs of one stage with all simulated energy multiplied: bought, sold, and the heat delivered."""
        billing = [
            replace(row, energy_bought_in_kwh=row.energy_bought_in_kwh * factor, energy_sold_in_kwh=row.energy_sold_in_kwh * factor)
            for row in inputs.billing
        ]
        heat = inputs.useful_heat_of_simulated_period_in_kwh
        assert heat is not None
        return replace(inputs, billing=billing, useful_heat_of_simulated_period_in_kwh=heat * factor)

    @classmethod
    def stages(cls, factors: Sequence[float], envelope_year: int = 0) -> List[Stage]:
        """The three stages, the simulated energy of each multiplied by its factor.

        The house burns gas, whose CO2 price is a cash flow of its own, until the heat pump comes. The purchases cost a
        fifth of the synthetic plan's, so the plan pays back within the horizon and the payback year follows the energy
        use.
        """
        stages = (baseline_stage(), envelope_stage(envelope_year), heat_pump_stage(4, electricity_sold_in_kwh=800.0))
        priced = []
        for stage, factor in zip(stages, factors, strict=True):
            cost_facts = [replace(subject, facts=cls.cheaper(subject.facts)) for subject in stage.inputs.cost_facts]
            inputs = replace(
                stage.inputs, cost_facts=cost_facts, living_area_in_m2=100.0, annual_heat_demand_in_kwh=None, useful_heat_of_simulated_period_in_kwh=9000.0
            )
            if stage.from_year < 4:
                inputs = burning(inputs, {EnergyCarrier.NATURAL_GAS: sum(row.energy_bought_in_kwh for row in inputs.billing)})
            priced.append(replace(stage, inputs=cls.scaled(inputs, factor)))
        return priced

    @staticmethod
    def cheaper(facts: ComponentCostFacts) -> ComponentCostFacts:
        """The facts at a fifth of the purchase price."""
        assert facts.investment_cost_override_in_euro is not None
        return replace(facts, investment_cost_override_in_euro=facts.investment_cost_override_in_euro.scale(0.2))

    @classmethod
    def document(
        cls, scope: ActorScope, not_simulated: Sequence[Sequence[str]], factors: Sequence[float] = (1.0, 1.0, 1.0), envelope_year: int = 0,
        unpriced: Sequence[str] = (),
    ) -> Dict[str, Any]:
        """The plan's document, checked against its schema as `write` does."""
        perspective = cls.perspective(scope)
        result = StagedEvaluator(CostDatabase()).evaluate(cls.stages(factors, envelope_year), cls.PARAMETERS, perspective)
        document = StagedDocument(
            result, cls.PARAMETERS, perspective, measure_ids=cls.MEASURE_IDS, unpriced_subjects=unpriced, energy_effect_not_simulated=not_simulated
        ).to_json()
        StagedDocument.validate(document)
        return document


class Leaves:
    """The numbers of a document by JSON Pointer."""

    @classmethod
    def of(cls, node: Any, pointer: str) -> Dict[str, Any]:
        """Every number and null beneath a node, by pointer; a payback year that appears is a change like any other."""
        if isinstance(node, dict):
            return {found: value for key, child in node.items() for found, value in cls.of(child, f"{pointer}/{StagedInputs.escaped(str(key))}").items()}
        if isinstance(node, list):
            return {found: value for index, child in enumerate(node) for found, value in cls.of(child, f"{pointer}/{index}").items()}
        return {} if isinstance(node, (str, bool)) else {pointer: node}

    @classmethod
    def moved(cls, before: Dict[str, Any], after: Dict[str, Any]) -> Set[str]:
        """The figures of `reference`, `plan` and `comparison` that differ between two documents by more than rounding."""
        old, new = (
            {found: value for key in ("reference", "plan", "comparison") for found, value in cls.of(document[key], f"/{key}").items()}
            for document in (before, after)
        )
        assert old.keys() == new.keys()
        return {
            pointer for pointer in old
            if (old[pointer] is None) is not (new[pointer] is None)
            or (old[pointer] is not None and not math.isclose(old[pointer], new[pointer], rel_tol=1e-7, abs_tol=1e-7))
        }

    @staticmethod
    def marked(document: Dict[str, Any]) -> Set[str]:
        """The pointers the document marks, each year of a series written out."""
        reason = document[MissingEnergyEffect.KEY]
        years = {
            f"{entry['series']}/{year}{entry['member']}" for entry in reason["series"] for year in range(entry["from_year"], entry["to_year"] + 1)
        }
        return set(reason["figures"]) | years

    @staticmethod
    def covers(marked: str, pointer: str) -> bool:
        """Whether a marked pointer is the figure or stands above it."""
        return pointer == marked or pointer.startswith(f"{marked}/")


class TestExactlyTheMovedFiguresAreMarked:
    """The energy use of the stages with the measure changes, and the moved figures are the marked ones, in both directions."""

    #: Which stages have the measure, the year the envelope stage starts in, and what the case shows.
    CASES: ClassVar[Dict[str, Tuple[Tuple[bool, bool, bool], int]]] = {
        "in_year_1": ((False, True, True), 0),
        "from_a_later_stage": ((False, False, True), 0),
        "in_stage_0": ((True, True, True), 0),
        "in_stage_0_whose_house_stands_in_year_1": ((True, True, True), 2),
        "in_stage_0_and_removed_by_the_plan": ((True, False, False), 0),
    }

    @pytest.mark.parametrize("scope", [ActorScope.SYSTEM, ActorScope.TENANT, ActorScope.LANDLORD])
    @pytest.mark.parametrize("case", list(CASES))
    def test_moved_and_marked_agree(self, case: str, scope: ActorScope) -> None:
        """No figure moves unmarked, and every mark stands on a figure that some change of the energy use moves."""
        has_measure, envelope_year = self.CASES[case]
        document = LetHome.document(scope, [["hydraulic_balancing"] if has else [] for has in has_measure], envelope_year=envelope_year)
        marked = Leaves.marked(document)
        moved: Set[str] = set()
        for factor in LetHome.FACTORS:
            changed = LetHome.document(scope, (), [factor if has else 1.0 for has in has_measure], envelope_year)
            moved |= Leaves.moved(document, changed)

        assert moved
        assert sorted(pointer for pointer in moved if not any(Leaves.covers(mark, pointer) for mark in marked)) == []
        assert sorted(mark for mark in marked if not any(Leaves.covers(mark, pointer) for pointer in moved)) == []


class TestWhatIsMarked:
    """The marks a reader relies on, spelled out for the plan seen as a whole and by the tenant."""

    def test_a_later_stage_leaves_year_1_and_the_reference_unmarked(self) -> None:
        """The measure comes with the heat pump in year 4 and runs from year 5: the net present value is marked, year 1 and the reference are not."""
        reason = LetHome.document(ActorScope.SYSTEM, [[], [], ["hydraulic_balancing"]])[MissingEnergyEffect.KEY]

        assert {"/plan/totals/npv_in_euro", "/comparison/npv_delta_in_euro", "/plan/co2/lifecycle_in_kg"} <= set(reason["figures"])
        assert not [pointer for pointer in reason["figures"] if "year1" in pointer or pointer.startswith("/reference")]
        assert {entry["from_year"] for entry in reason["series"]} == {5}
        assert {entry["to_year"] for entry in reason["series"]} == {SyntheticPlan.HORIZON}
        assert {"series": "/plan/annual", "member": "/by_group/Energy", "from_year": 5, "to_year": SyntheticPlan.HORIZON} in reason["series"]

    def test_a_measure_of_year_1_marks_the_year_1_figures(self) -> None:
        """In place from year 0 on, the measure changes the first year's bill, its difference and its CO2."""
        figures = LetHome.document(ActorScope.SYSTEM, [[], ["hydraulic_balancing"], ["hydraulic_balancing"]])[MissingEnergyEffect.KEY]["figures"]

        assert {
            "/plan/totals/monthly_cost_year1_in_euro", "/plan/energy_year1/0", "/plan/co2/operational_year1_in_kg",
            "/comparison/monthly_cost_year1_delta_in_euro", "/comparison/energy_bill_year1_delta_in_euro",
        } <= set(figures)

    def test_a_let_homes_warm_rent_is_marked(self) -> None:
        """The tenant pays the energy bill, so the warm rent's change leaves the effect out."""
        figures = LetHome.document(ActorScope.TENANT, [[], [], ["hydraulic_balancing"]])[MissingEnergyEffect.KEY]["figures"]

        assert "/comparison/warm_rent_change_in_euro_per_m2_month" in figures

    def test_a_measure_of_stage_0_marks_no_difference_before_the_plan_leaves_it(self) -> None:
        """The envelope is insulated in year 2: until the end of it both sides are the same house and lack the same effect."""
        measures = [["hydraulic_balancing"]] * 3
        reason = LetHome.document(ActorScope.SYSTEM, measures, envelope_year=2)[MissingEnergyEffect.KEY]

        assert "/reference/totals/monthly_cost_year1_in_euro" in reason["figures"]
        assert "/comparison/monthly_cost_year1_delta_in_euro" not in reason["figures"]
        assert {entry["from_year"] for entry in reason["series"] if entry["series"] == "/comparison/cumulative_delta"} == {3}

    @pytest.mark.parametrize("scope", [ActorScope.SYSTEM, ActorScope.TENANT])
    def test_no_investment_is_ever_marked(self, scope: ActorScope) -> None:
        """What a measure costs to carry out does not depend on the energy it changes."""
        marked = Leaves.marked(LetHome.document(scope, [["hydraulic_balancing"]] * 3))

        assert not [pointer for pointer in marked if any(word in pointer.lower() for word in ("investment", "embodied", "sunk", "subsid", "loans"))]

    def test_a_withheld_figure_is_not_marked(self) -> None:
        """An unpriced insulation withholds the net present value and the payback year; there is no figure to mark."""
        document = LetHome.document(ActorScope.SYSTEM, [[], [], ["hydraulic_balancing"]], unpriced=[SyntheticPlan.ENVELOPE_SUBJECT])
        figures = document[MissingEnergyEffect.KEY]["figures"]

        assert document["plan"]["totals"]["npv_in_euro"] is None
        assert "/plan/totals/npv_in_euro" not in figures and MissingEnergyEffect.PAYBACK_YEAR not in figures
        assert "/plan/by_group/Energy" in figures


class TestTheRowsAndTheReason:
    """The flag of each `by_subject` row, and the reason's own keys."""

    def test_the_plans_row_of_the_measure_is_flagged(self) -> None:
        """The heat pump's row is true on the plan; no other row is, and the reason names the measure once."""
        document = LetHome.document(ActorScope.SYSTEM, [[], [], ["heating_system"]])

        assert {row["subject"] for row in document["plan"]["by_subject"] if row[MissingEnergyEffect.KEY]} == {SyntheticPlan.HEAT_PUMP_SUBJECT}
        assert not [row for row in document["reference"]["by_subject"] if row[MissingEnergyEffect.KEY]]
        assert document[MissingEnergyEffect.KEY]["measure_ids"] == ["heating_system"]
        assert "heating_system" in document[MissingEnergyEffect.KEY]["note"]

    def test_a_reference_row_is_flagged_for_a_measure_of_stage_0_only(self) -> None:
        """A measure only a later stage has unsimulated leaves the reference's row of it false."""
        result = StagedEvaluator(CostDatabase()).evaluate(LetHome.stages((1.0, 1.0, 1.0)), LetHome.PARAMETERS, LetHome.perspective(ActorScope.SYSTEM))
        rows: List[Dict[str, Any]] = [{"measure_id": "vehicles"}, {"measure_id": "dehumidifier"}, {"measure_id": None}]
        effect = MissingEnergyEffect(result, [["dehumidifier"], ["dehumidifier", "vehicles"], ["dehumidifier", "vehicles"]])

        assert [row[MissingEnergyEffect.KEY] for row in effect.flagged(rows, staged=False)] == [False, True, False]
        assert [row[MissingEnergyEffect.KEY] for row in effect.flagged(rows, staged=True)] == [True, True, False]

    def test_without_such_a_measure_nothing_is_marked_and_no_figure_changes(self) -> None:
        """The reason is null, every row false, and every other key the same as with a mark."""
        plain = LetHome.document(ActorScope.SYSTEM, [])
        marked = LetHome.document(ActorScope.SYSTEM, [[], [], ["heating_system"]])

        assert plain[MissingEnergyEffect.KEY] is None
        assert not [row for row in plain["plan"]["by_subject"] if row[MissingEnergyEffect.KEY]]
        for document in (plain, marked):
            del document[MissingEnergyEffect.KEY]
            for evaluation in ("reference", "plan"):
                for row in document[evaluation]["by_subject"]:
                    del row[MissingEnergyEffect.KEY]
        assert plain == marked

    def test_a_list_for_some_stages_only_is_refused(self) -> None:
        """The marks depend on which stage has the measure, so a missing list cannot be guessed."""
        with pytest.raises(ValueError, match="3 stages, but 1 lists"):
            LetHome.document(ActorScope.SYSTEM, [["heating_system"]])


class TestTheHelpers:
    """The static functions, called directly."""

    @pytest.mark.parametrize("years, runs", [((), []), ((3,), [(3, 3)]), ((7, 1, 2, 3), [(1, 3), (7, 7)]), ((1, 1, 2), [(1, 2)])])
    def test_ranges(self, years: Tuple[int, ...], runs: List[Tuple[int, int]]) -> None:
        """Every unbroken run of years becomes its first and last year."""
        assert MissingEnergyEffect.ranges(years) == runs

    def test_groups_by_year(self) -> None:
        """The pairs are those of the cash flows in scope: the reference buys gas in year 1 and no year-0 energy."""
        result: StagedResult = StagedEvaluator(CostDatabase()).evaluate(
            LetHome.stages((1.0, 1.0, 1.0)), LetHome.PARAMETERS, LetHome.perspective(ActorScope.SYSTEM)
        )
        pairs = MissingEnergyEffect.groups_by_year(result.reference)

        assert (1, "Energy") in pairs and (0, "Energy") not in pairs


class TestTheStageRecord:
    """The economics stage record carries the measures whose effect on energy is missing, and the staged command keeps them per stage."""

    def test_the_record_reads_back_what_the_report_lists(self, tmp_path: Path) -> None:
        """The list survives the way into a mapping report and out of it."""
        StageReports.write(tmp_path, measures=[acted_on("hydraulic_balancing")], energy_effect_not_simulated=["hydraulic_balancing"])

        record = EconomicsStageRecord.from_report(json.loads((tmp_path / StagedCli.MAPPING_REPORT_FILE_NAME).read_text(encoding="utf-8")))

        assert record.energy_effect_not_simulated == ("hydraulic_balancing",)

    def test_a_measure_the_stage_does_not_carry_out_is_refused(self, tmp_path: Path) -> None:
        """A record naming a missing effect of a measure outside its own `measures` is a translator defect."""
        with pytest.raises(StageRecordError, match="economics_stage.energy_effect_not_simulated"):
            StageReports.write(tmp_path, measures=[], energy_effect_not_simulated=["hydraulic_balancing"])

    def test_a_record_without_the_list_is_refused_by_name(self, tmp_path: Path) -> None:
        """A record must state the list, empty or not."""
        StageReports.write(tmp_path)
        path = tmp_path / StagedCli.MAPPING_REPORT_FILE_NAME
        report = json.loads(path.read_text(encoding="utf-8"))
        del report[EconomicsStageRecord.KEY][EconomicsStageRecord.ENERGY_EFFECT_NOT_SIMULATED_KEY]

        with pytest.raises(StageRecordError, match="economics_stage.energy_effect_not_simulated is not a list"):
            EconomicsStageRecord.from_report(report)

    def test_the_staged_command_keeps_the_lists_per_stage(self, tmp_path: Path) -> None:
        """Stage 2 repeats stage 1's measure and adds one; the document needs to know which stage has which."""
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        StageReports.write(first, measures=[acted_on("hydraulic_balancing")], energy_effect_not_simulated=["hydraulic_balancing"])
        StageReports.write(
            second,
            measures=[acted_on("hydraulic_balancing"), acted_on("window_shading")],
            energy_effect_not_simulated=["window_shading", "hydraulic_balancing"],
        )

        mapping = StagedCli.read_mapping([str(first), str(second)], [StagedCli.read_record(str(path), index, str(path)) for index, path in enumerate((first, second))])

        assert mapping.energy_effect_not_simulated == [("hydraulic_balancing",), ("window_shading", "hydraulic_balancing")]
