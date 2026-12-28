"""The note of a cost subject belongs to the state of the house it describes: the reference's, or a later stage's of the plan.

The old and the new heat pump of a house are one simulated component, so they share a cost subject, and one of them may be
a hybrid that HiSim prices as a full heat pump.
"""

from pathlib import Path
from typing import Dict, Optional, Sequence

import pytest

from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged import StagedEvaluator
from hisim.economics.staged_cli import StagedCli, StageMapping
from hisim.economics.staged_document import StagedDocument
from tests.economics.synthetic_stages import StageReports, SyntheticPlan, brownfield_perspective, heat_pump_stage, write_database

pytestmark = pytest.mark.base

HEAT_PUMP = "HeatPump"
HYBRID = "priced as a full heat pump"
GROUND_SOURCE = "priced without its ground loop"


def mapping_of(directory: Path, stages: Sequence[Dict[str, Optional[str]]]) -> StageMapping:
    """Read a plan whose stages carry the note of their heat pump; the first one's is the house's own, the others install one.

    An entry ``{}`` is a stage that has no heating measure yet; ``{"note": None}`` one whose new heat pump needs no note.
    """
    paths = []
    for index, stage in enumerate(stages):
        path = directory / str(index)
        path.mkdir()
        note = stage.get("note")
        StageReports.write(
            path, subjects={HEAT_PUMP: "heating_system"} if index and "note" in stage else {}, subject_notes={} if note is None else {HEAT_PUMP: note}
        )
        paths.append(str(path))
    return StagedCli.read_mapping(paths, [StagedCli.read_record(path, index, path) for index, path in enumerate(paths)])


@pytest.mark.parametrize(
    "stages, reference, plan",
    [
        ([{"note": HYBRID}, {"note": None}], HYBRID, None),
        ([{"note": None}, {"note": GROUND_SOURCE}], None, GROUND_SOURCE),
        ([{"note": HYBRID}, {"note": GROUND_SOURCE}], HYBRID, GROUND_SOURCE),
        ([{"note": HYBRID}, {}], HYBRID, HYBRID),
        ([{"note": HYBRID}, {"note": GROUND_SOURCE}, {"note": None}], HYBRID, None),
    ],
    ids=["a hybrid is replaced", "a ground-source pump is new", "one for the other", "the hybrid stays", "the last stage counts"],
)
def test_each_table_gets_the_note_of_its_own_heat_pump(
    tmp_path: Path, stages: Sequence[Dict[str, Optional[str]]], reference: Optional[str], plan: Optional[str]
) -> None:
    """The reference is stage 0, and the plan's row stands for the last heat pump installed."""
    mapping = mapping_of(tmp_path, stages)
    assert (mapping.reference_notes.get(HEAT_PUMP), mapping.notes.get(HEAT_PUMP)) == (reference, plan)


def test_a_priced_renewal_replaces_the_note_in_both(tmp_path: Path) -> None:
    """An old part whose renewal gets a price has it in the reference and in the plan."""
    mapping = mapping_of(tmp_path, [{"note": HYBRID}, {"note": GROUND_SOURCE}]).with_priced({"envelope_window": "the price of the new windows"})
    assert mapping.notes == {HEAT_PUMP: GROUND_SOURCE, "envelope_window": "the price of the new windows"}
    assert mapping.reference_notes == {HEAT_PUMP: HYBRID, "envelope_window": "the price of the new windows"}


@pytest.mark.parametrize("reference_notes, expected", [({SyntheticPlan.HEAT_PUMP_SUBJECT: HYBRID}, HYBRID), ({}, None), (None, GROUND_SOURCE)])
def test_the_document_writes_each_note_into_its_table(tmp_path: Path, reference_notes: Optional[Dict[str, str]], expected: Optional[str]) -> None:
    """A document without notes of its own for the reference gives both tables the same."""
    database = write_database(str(tmp_path), with_heat_pump_entry=True)
    parameters = EconomicParameters(
        observation_period_in_years=SyntheticPlan.HORIZON, country=SyntheticPlan.COUNTRY, price_basis_year=SyntheticPlan.YEAR,
        co2_price_scenario="none", apply_subsidies=False,
    )
    perspective = brownfield_perspective()
    result = StagedEvaluator(database).evaluate([heat_pump_stage(0), heat_pump_stage(4)], parameters, perspective)
    document = StagedDocument(
        result, parameters, perspective, subject_notes={SyntheticPlan.HEAT_PUMP_SUBJECT: GROUND_SOURCE}, reference_notes=reference_notes
    ).to_json()
    notes = {
        table: next(row["note"] for row in document[table]["by_subject"] if row["subject"] == SyntheticPlan.HEAT_PUMP_SUBJECT) for table in ("reference", "plan")
    }
    assert notes == {"reference": expected, "plan": GROUND_SOURCE}
