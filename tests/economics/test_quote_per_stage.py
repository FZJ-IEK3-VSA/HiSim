"""A reader's quote is placed with the record of the stage it is for.

A measure can cost something in one stage of a plan and nothing in another. The measure that uses surplus solar power buys an
energy manager, unless a battery brings one. The cases run the ``staged`` command on the synthetic plan.
"""

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import pytest

from hisim.economics.__main__ import main
from hisim.economics.staged_cli import StagedCli
from hisim.economics.staged_parameters import ParameterKeys
from hisim.economics.staged_record import EconomicsStageRecord, StageCatalogue
from hisim.renovisor.energy_management import EnergyManagement
from tests.economics.synthetic_stages import StageReports, SyntheticPlan

# `fixture_workspace` is the `workspace` fixture of the command's cases, reused as it is.
from tests.economics.test_staged_cli import _arguments, fixture_workspace  # noqa: F401 # pylint: disable=unused-import

pytestmark = pytest.mark.base


class Quoted:
    """Runs the plan of the workspace with one quote."""

    AMOUNT_IN_EURO = 11800.0

    @classmethod
    def run(cls, workspace: Path, stage: int, measure_id: str, *further_arguments: str) -> int:
        """Return the exit code of the plan with a quote for one measure of one stage."""
        path = workspace / "parameters.json"
        block = json.loads(path.read_text(encoding="utf-8"))
        block[ParameterKeys.INVESTMENT_OVERRIDES] = [{"stage": stage, "measure_id": measure_id, "amount_in_euro": cls.AMOUNT_IN_EURO, "source": "installer"}]
        path.write_text(json.dumps(block), encoding="utf-8")
        return main([*_arguments(workspace, workspace / "economics_result.json"), *further_arguments])

    @staticmethod
    def report(workspace: Path, stage: str, measures: List[str], subjects: Dict[str, str], costless: Dict[str, str]) -> None:
        """Change one stage's mapping report: its measures, further subjects, and the costless ones with their notes."""
        path = workspace / stage / StagedCli.MAPPING_REPORT_FILE_NAME
        report: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        report["measures"] = [{"id": measure, "status": "used"} for measure in measures]
        report["subjects"].update(subjects)
        report["costless_subjects"] = list(costless)
        report["subject_notes"].update(costless)
        StageReports.rewrite(path, report)


def test_a_quote_for_a_measure_that_buys_nothing_in_this_house_is_refused_with_the_reason(workspace) -> None:
    """Catches a quote that ends as an engine failure (exit 3) in a house whose battery brings the energy manager."""
    measure = EnergyManagement.MEASURE
    Quoted.report(workspace, "envelope", [measure], {measure: measure}, {measure: "the battery brings it"})

    assert Quoted.run(workspace, 1, measure) == StagedCli.PLAN_REFUSED
    (problem,) = json.loads((workspace / StagedCli.PROBLEMS_FILE_NAME).read_text(encoding="utf-8"))["problems"]
    assert problem["code"] == "parameters.investment_overrides.measure_id.costless"
    assert problem["path"] == "parameters.investment_overrides[0].measure_id" and "the battery brings it" in problem["message"]


def test_a_later_stage_that_describes_the_subject_otherwise_does_not_move_the_quote(workspace) -> None:
    """Catches a quote that finds no purchase because a later stage calls the device a part of its battery.

    The heat pump stands for the energy manager: stage 2 buys it, and in stage 3 it is a costless part of the battery. Its row
    stays that of the measure that paid for it, without the note that it costs nothing.
    """
    heat_pump, heating = SyntheticPlan.HEAT_PUMP_SUBJECT, "heating_system"
    shutil.copytree(workspace / "heat_pump", workspace / "battery")
    Quoted.report(workspace, "heat_pump", [heating], {}, {})
    battery = "battery_system"
    costless = {heat_pump: "part of the battery", heating: "nothing is bought", battery: ""}
    Quoted.report(workspace, "battery", [heating, battery], {heat_pump: battery, heating: heating, battery: battery}, costless)

    assert Quoted.run(workspace, 2, heating, "--stage", f"{workspace / 'battery'}:6:stage 3") == 0
    document = json.loads((workspace / "economics_result.json").read_text(encoding="utf-8"))
    (row,) = [row for row in document["plan"]["by_subject"] if row["subject"] == heat_pump]
    assert [(item["stage"], item["investment_in_euro"]["best"]) for item in row["investment_by_stage"]] == [(2, Quoted.AMOUNT_IN_EURO)]
    assert (row["measure_id"], row["note"]) == (heating, None)
    assert not [row for row in document["plan"]["by_subject"] if row["subject"] == heating]


def test_a_subject_an_earlier_stage_paid_for_is_told_from_one_that_never_cost_anything() -> None:
    """The energy manager was bought; the ventilation concept is free in every stage and the battery's own part is new."""
    measure, manager = EnergyManagement.MEASURE, "control-EMS"
    record = EconomicsStageRecord(
        measures=(measure, "battery_system"),
        subjects={manager: "battery_system", measure: measure, "ventilation_concept": "ventilation_concept", "part": "battery_system"},
        unpriced_subjects=(), costless_subjects=(manager, measure, "ventilation_concept", "part"), subject_notes={}, replaces_subjects={},
        energy_effect_not_simulated=(), catalogue=StageCatalogue(measure_ids=(), costless_measure_ids=(), main_subjects={}), devices={},
    )
    earlier = {manager: measure, "ventilation_concept": "ventilation_concept", "Building": None}

    assert StagedCli.subjects_paid_earlier(record, earlier, ["ventilation_concept"]) == {manager, measure}
    assert StagedCli.subjects_paid_earlier(record, {}, []) == set()
