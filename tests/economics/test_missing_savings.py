"""A plan that carries out a measure HiSim does not simulate keeps its figures and says which its savings would change.

By owner decision of 2026-12-21 a measure that changes energy use but has no physics in HiSim yet -- hydraulic
balancing, a ventilation system, window shading -- is priced like any other, while the energy the plan is priced with
is simulated without it. ``economics_result.json`` therefore marks the measure's ``by_subject`` rows with
``energy_effect_not_simulated: true`` and names the measures and the affected figures in the top-level
``energy_effect_not_simulated`` (:class:`hisim.economics.staged_figures.MissingSavings`). The translator states the
measures in each stage's economics stage record (version 2), and the staged command merges them over the stages.
"""

import json
from pathlib import Path
from typing import Any, Dict, Sequence

import pytest

from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged import StagedEvaluator, StagedResult
from hisim.economics.staged_cli import StagedCli
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_figures import MissingSavings
from hisim.economics.staged_record import EconomicsStageRecord, StageRecordError

from tests.economics.synthetic_stages import (
    StageReports,
    SyntheticPlan,
    baseline_stage,
    brownfield_perspective,
    heat_pump_stage,
    write_database,
)

pytestmark = pytest.mark.base

#: The measure the tests pretend HiSim does not simulate: the heat pump's, so the plan has a row for it.
MEASURE = "heating_system"


def acted_on(measure_id: str) -> Dict[str, Any]:
    """Return a mapping report's line of one measure the translation acted on."""
    return {"id": measure_id, "status": "approximated", "options": [], "targets": []}


def resolve(document: Dict[str, Any], pointer: str) -> Any:
    """Return what a JSON Pointer without escapes addresses in *document*; a list index is a number."""
    value: Any = document
    for token in pointer.lstrip("/").split("/"):
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value


@pytest.fixture(name="result", scope="module")
def fixture_result(tmp_path_factory) -> StagedResult:
    """The synthetic plan: the house as it is, then a heat pump in year 0."""
    database = write_database(str(tmp_path_factory.mktemp("missing_savings_database")))
    return StagedEvaluator(database).evaluate([baseline_stage(), heat_pump_stage(0)], parameters(), brownfield_perspective())


def parameters() -> EconomicParameters:
    """The assumptions the synthetic plan is priced under."""
    return EconomicParameters(
        observation_period_in_years=SyntheticPlan.HORIZON,
        interest_rate=SyntheticPlan.INTEREST_RATE,
        country=SyntheticPlan.COUNTRY,
        price_basis_year=SyntheticPlan.YEAR,
        co2_price_scenario="none",
        apply_subsidies=False,
    )


def written(result: StagedResult, path: Path, not_simulated: Sequence[str]) -> Dict[str, Any]:
    """Write the plan's document, validated against the schema, and read it back."""
    StagedDocument(
        result,
        parameters(),
        brownfield_perspective(),
        measure_ids={SyntheticPlan.HEAT_PUMP_SUBJECT: MEASURE, SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation"},
        energy_effect_not_simulated=not_simulated,
    ).write(path)
    document: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return document


class TestTheRowFlag:
    """`MissingSavings.row_flag`: true exactly on a row of a listed measure."""

    def test_a_row_of_a_listed_measure_is_flagged(self) -> None:
        assert MissingSavings.row_flag("hydraulic_balancing", frozenset({"hydraulic_balancing"})) is True

    def test_a_row_of_another_measure_is_not(self) -> None:
        assert MissingSavings.row_flag("heating_system", frozenset({"hydraulic_balancing"})) is False

    def test_a_row_without_a_measure_is_not(self) -> None:
        assert MissingSavings.row_flag(None, frozenset({"hydraulic_balancing"})) is False


class TestTheReason:
    """`MissingSavings.reason`: null without such a measure, else the measures, the figures and the note."""

    def test_no_measure_gives_no_reason(self) -> None:
        assert MissingSavings.reason([]) is None

    def test_the_reason_names_the_measures_sorted_and_once(self) -> None:
        reason = MissingSavings.reason(["low_energy_lighting", "hydraulic_balancing", "low_energy_lighting"])

        assert reason is not None
        assert reason["code"] == MissingSavings.CODE
        assert reason["measure_ids"] == ["hydraulic_balancing", "low_energy_lighting"]
        assert reason["figures"] == list(MissingSavings.FIGURES)
        assert "hydraulic_balancing, low_energy_lighting" in reason["note"]


class TestTheDocument:
    """`StagedDocument` marks the rows and names the figures, and changes no figure."""

    def test_the_measures_rows_are_flagged_and_the_reason_names_them(self, result: StagedResult, tmp_path: Path) -> None:
        """The heat pump's row says its savings are missing; no reference row and no other plan row does."""
        document = written(result, tmp_path / "flagged.json", [MEASURE])

        flagged = {row["subject"] for row in document["plan"]["by_subject"] if row[MissingSavings.KEY]}
        assert flagged == {SyntheticPlan.HEAT_PUMP_SUBJECT}
        assert not [row for row in document["reference"]["by_subject"] if row[MissingSavings.KEY]]
        assert document[MissingSavings.KEY] == MissingSavings.reason([MEASURE])

    @pytest.mark.parametrize("pointer", MissingSavings.FIGURES)
    def test_every_figure_the_reason_names_is_in_the_document(self, result: StagedResult, tmp_path: Path, pointer: str) -> None:
        """A pointer that addresses nothing would mark nothing; each is a figure of the written document."""
        document = written(result, tmp_path / "figures.json", [MEASURE])

        resolve(document, pointer)

    def test_without_such_a_measure_nothing_is_marked_and_no_figure_changes(self, result: StagedResult, tmp_path: Path) -> None:
        """The reason is null, every row false, and every other key the same as with the flag."""
        plain = written(result, tmp_path / "plain.json", [])
        flagged = written(result, tmp_path / "flagged.json", [MEASURE])

        assert plain[MissingSavings.KEY] is None
        assert not [row for row in plain["plan"]["by_subject"] if row[MissingSavings.KEY]]
        for document in (plain, flagged):
            del document[MissingSavings.KEY]
            for evaluation in ("reference", "plan"):
                for row in document[evaluation]["by_subject"]:
                    del row[MissingSavings.KEY]
        assert plain == flagged


class TestTheStageRecord:
    """The economics stage record carries the measures (version 2), and the staged command merges them."""

    def test_the_record_reads_back_what_the_report_lists(self, tmp_path: Path) -> None:
        StageReports.write(tmp_path, measures=[acted_on("hydraulic_balancing")], energy_effect_not_simulated=["hydraulic_balancing"])

        record = EconomicsStageRecord.from_report(json.loads((tmp_path / StagedCli.MAPPING_REPORT_FILE_NAME).read_text(encoding="utf-8")))

        assert record.energy_effect_not_simulated == ("hydraulic_balancing",)
        assert EconomicsStageRecord.SCHEMA_VERSION == 2

    def test_a_measure_the_stage_does_not_carry_out_is_refused(self, tmp_path: Path) -> None:
        """A record naming missing savings of a measure outside its own `measures` is a translator defect."""
        with pytest.raises(StageRecordError, match="economics_stage.energy_effect_not_simulated"):
            StageReports.write(tmp_path, measures=[], energy_effect_not_simulated=["hydraulic_balancing"])

    def test_a_record_without_the_list_is_refused_by_name(self, tmp_path: Path) -> None:
        """A version-2 record must state the list, empty or not."""
        StageReports.write(tmp_path)
        path = tmp_path / StagedCli.MAPPING_REPORT_FILE_NAME
        report = json.loads(path.read_text(encoding="utf-8"))
        del report[EconomicsStageRecord.KEY][EconomicsStageRecord.ENERGY_EFFECT_NOT_SIMULATED_KEY]

        with pytest.raises(StageRecordError, match="economics_stage.energy_effect_not_simulated is not a list"):
            EconomicsStageRecord.from_report(report)

    def test_the_staged_command_merges_the_stages_lists_in_first_mention_order(self, tmp_path: Path) -> None:
        """Stage 2 repeats stage 1's measure and adds one; each is named once."""
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        StageReports.write(first, measures=[acted_on("hydraulic_balancing")], energy_effect_not_simulated=["hydraulic_balancing"])
        StageReports.write(
            second,
            measures=[acted_on("hydraulic_balancing"), acted_on("window_shading")],
            energy_effect_not_simulated=["window_shading", "hydraulic_balancing"],
        )

        mapping = StagedCli.read_mapping([str(first), str(second)])

        assert mapping.energy_effect_not_simulated == ["hydraulic_balancing", "window_shading"]
