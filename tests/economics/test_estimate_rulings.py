"""Corrections of AI estimates and decisions of the project owner: each refusal of the loader and of the repository check.

The loader tests change the worked example batch of `test_estimate_batches.py`, whose first estimate of the Irish PV
price is 900 in [750, 1150] and whose second is 1000 in [800, 1300]. The check tests put the changed batch into a copy
of the shipped cost database and break one rule per test.
"""

import os
from datetime import date
from typing import Any, ClassVar, Dict, List, Optional

import pytest

from hisim.economics.catalog_entries import CostDataError
from hisim.economics.database import CostDatabase
from hisim.economics.estimate_batches import EstimateBatch
from hisim.economics.estimate_rulings import CorrectionEvidence, EstimateCorrection, OwnerDecision, RulingFields
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.validation import validate_estimate_batches
from tests.economics.test_estimate_batches import Example, _database_citing_the_example, _edit_json, _example_row

pytestmark = pytest.mark.base


class Ruling:
    """A valid correction and a valid owner decision about the example's PV price, and the registry entries they name."""

    PARAMETER = "devices_IE.PV@2027.specific_investment"
    PAGE_ID = "src_web_tax_office_example"
    DECISION_ID = "src_owner_decision_2027_01_20"
    EXCERPT = "Relaying the tiles is taxed at the general rate."
    CHECK: ClassVar = {"by": "A. Person", "on": "2027-01-21", "what": "the page against the value"}
    ROW_NOTE = "The price was corrected for a wrong VAT rule; no second estimate confirms the correction."

    @classmethod
    def correction(cls, **changes: Any) -> Dict[str, Any]:
        """The `correction` block of the PV price, with single keys replaced."""
        return {
            "error": "The brief taxed all labour at the reduced rate.",
            "original_value": {"min": 750, "best_estimate": 900, "max": 1150},
            "value": {"min": 750, "best_estimate": 950, "max": 1150},
            "calculation": "900 / 1.13 x 1.193 = 950",
            "evidence": [{"source_id": cls.PAGE_ID, "excerpt": cls.EXCERPT}],
            **changes,
        }

    @classmethod
    def decision(cls, **changes: Any) -> Dict[str, Any]:
        """The `owner_decision` block of the PV price, with single keys replaced."""
        return {
            "value": {"min": 800, "best_estimate": 980, "max": 1200},
            "decided_on": "2027-01-20",
            "wording": "Take 980, between the two.",
            "source_id": cls.DECISION_ID,
            **changes,
        }

    @staticmethod
    def batch(disagree: bool = False, **blocks: Any) -> EstimateBatch:
        """Load the example batch with `blocks` added to its first estimate, whose pair can be made to disagree."""
        raw = Example.raw()
        raw["estimates"][0].update(blocks)
        if disagree:
            raw["estimates"][0]["second_estimate"].update(value={"min": 1200, "best_estimate": 1250, "max": 1400}, agrees=False)
        return EstimateBatch.from_json(raw, Example.BATCH_NAME)

    @classmethod
    def errors(
        cls, tmp_path, block: str, content: Dict[str, Any], row: Optional[Dict[str, Any]] = None, provenance: Optional[Dict[str, Any]] = None, **entry: Any
    ) -> List[str]:
        """The errors of a copied database whose PV price rests on `block`; `row`, `provenance` and `entry` change one place each.

        Args:
            tmp_path: The directory of the copy.
            block: ``correction`` or ``owner_decision``.
            content: The block's content.
            row: Keys of the PV row to replace.
            provenance: Keys of the price's provenance block to replace.
            entry: Keys of the registry entry the block names to replace.
        """
        directory = _database_citing_the_example(tmp_path)
        _edit_json(EstimateBatch.path_of(directory, Example.BATCH_NAME), lambda raw: raw["estimates"][0].update({block: content}))
        page: Dict[str, Any] = {
            "id": cls.PAGE_ID, "citation": "Tax office: VAT on work in dwellings", "url": "https://example.org/vat", "publication_year": 2026,
            "retrieved": "2027-01-15", "kind": "STATUTE", "author": "ai", "notes": f'Page opened. Excerpt: "{cls.EXCERPT}"',
        }
        if block == "owner_decision":
            citation = f"Decision of the project owner, 2027-01-20 ({OwnerDecision.CITATION_PHRASE})"
            page.update(id=cls.DECISION_ID, citation=citation, url=None, kind="EXPERT_ESTIMATE", author="human", notes="Test fixture.")
        page.update(entry)
        _edit_json(os.path.join(directory, "sources.json"), lambda registry: registry["sources"].append(page))

        def change_row(devices: Dict[str, Any]) -> None:
            pv_row = _example_row(devices)
            pv_row["specific_investment"]["value"] = content["value"]
            if block == "correction":
                pv_row["notes"] = cls.ROW_NOTE
            else:
                pv_row["provenance"]["specific_investment"].update(author="human", source_ids=[Example.SOURCE_ID, cls.DECISION_ID])
            pv_row.update(row or {})
            pv_row["provenance"]["specific_investment"].update(provenance or {})

        _edit_json(os.path.join(directory, "devices_IE.json"), change_row)
        return validate_estimate_batches(CostDatabase(directory)).errors


class TestRulingFields:
    """The readers of the fields both blocks hold."""

    def test_keys_must_be_exactly_the_stated_ones(self):
        """A missing, an unknown and a non-object block are refused; the exact keys pass."""
        RulingFields.require_keys({"a": 1}, frozenset({"a"}), "block")
        for raw in ({}, {"a": 1, "b": 2}, 5):
            with pytest.raises(CostDataError, match="block must be an object with exactly"):
                RulingFields.require_keys(raw, frozenset({"a"}), "block")

    def test_a_text_must_not_be_empty(self):
        """White space is no reason, and a number is no text."""
        assert RulingFields.text("because", "error") == "because"
        for raw in (" ", None, 3):
            with pytest.raises(CostDataError, match="error must be a non-empty text"):
                RulingFields.text(raw, "error")

    def test_a_band_must_be_in_order(self):
        """A number is an exact band; a minimum above the best estimate is refused with its location."""
        assert RulingFields.band(5, "value") == UncertainValue.exact(5.0)
        with pytest.raises(CostDataError, match="value"):
            RulingFields.band({"min": 3, "best_estimate": 2, "max": 4}, "value")

    @pytest.mark.parametrize("no_number", [None, [900], "many"])
    def test_a_band_value_that_is_no_number_is_refused_with_its_location(self, no_number):
        """A null or a list must not end the repository check with a traceback that names no field."""
        with pytest.raises(CostDataError, match=r"^correction\.value: "):
            RulingFields.band({"min": no_number, "best_estimate": 900, "max": 1150}, "correction.value")

    def test_a_day_is_written_as_year_month_day(self):
        """Python also reads ``20270120`` and ``2027-W03-3``; two spellings of one day could not be searched for."""
        assert RulingFields.day("2027-01-20", "decided_on") == date(2027, 1, 20)
        for raw in ("20270120", "2027-1-20", "2027-W03-3", "2027-02-30", " 2027-01-20", "20 January"):
            with pytest.raises(CostDataError, match="decided_on .* is not a YYYY-MM-DD date"):
                RulingFields.day(raw, "decided_on")
        with pytest.raises(CostDataError, match="decided_on must be a non-empty text"):
            RulingFields.day(20270120, "decided_on")


class TestCorrection:
    """A correction is loaded only for a proven error, inside both bands."""

    def test_a_corrected_estimate_states_its_correction(self):
        """The first estimate stays in the file, but the database must hold the corrected band."""
        batch = Ruling.batch(correction=Ruling.correction())
        estimate = batch.estimates[Ruling.PARAMETER]
        assert estimate.first.value == UncertainValue(900, 750, 1150) and estimate.committed == UncertainValue(950, 750, 1150)
        assert estimate.states(UncertainValue(950, 750, 1150)) and not estimate.states(UncertainValue(900, 750, 1150))
        assert batch.sources_read() == ("src_ai_estimates", Ruling.PAGE_ID)

    def test_a_correction_does_not_settle_a_disagreement(self):
        """Otherwise one agent could overrule the other by calling its own judgement a correction."""
        with pytest.raises(CostDataError, match="disagree; a disagreeing pair goes to a person"):
            Ruling.batch(disagree=True, correction=Ruling.correction())

    @pytest.mark.parametrize(
        "changes, message",
        [
            ({"error": ""}, r"correction\.error must be a non-empty text"),
            ({"calculation": " "}, r"correction\.calculation must be a non-empty text"),
            ({"evidence": []}, "quotes the page that proves the error"),
            ({"evidence": [{"source_id": "src_x"}]}, r"evidence\[0\] must be an object with exactly"),
            ({"evidence": [{"source_id": "src_x", "excerpt": ""}]}, r"evidence\[0\]\.excerpt must be a non-empty text"),
            ({"reviewer": "x"}, "correction must be an object with exactly"),
            ({"original_value": {"min": 750, "best_estimate": 910, "max": 1150}}, "is not the first estimate"),
            ({"value": {"min": 750, "best_estimate": 900, "max": 1150}}, "repeats the first estimate"),
            ({"value": {"min": 750, "best_estimate": 780, "max": 1150}}, "lies outside the second estimate's band"),
            ({"value": {"min": 750, "best_estimate": 1200, "max": 1250}}, "lies outside the first estimate's band"),
            ({"value": {"min": 750, "best_estimate": 950, "max": 1200}}, "a band is never widened"),
            ({"value": {"min": 700, "best_estimate": 950, "max": 1150}}, "a band is never widened"),
        ],
    )
    def test_a_correction_that_breaks_a_rule_is_refused(self, changes, message):
        """Each case would let a value through that the estimates or the page do not support."""
        with pytest.raises(CostDataError, match=message):
            Ruling.batch(correction=Ruling.correction(**changes))

    def test_an_exact_estimate_cannot_be_corrected(self):
        """A VAT rate both estimates state as 13 % has no band to move in, so its correction goes to the owner."""
        exact = UncertainValue.exact(0.13)
        correction = EstimateCorrection("wrong rule", exact, UncertainValue.exact(0.16), "sum", (CorrectionEvidence("src_x", "quote"),))
        with pytest.raises(CostDataError, match="the case goes to the owner"):
            correction.check_against(exact, exact, "vat_rate")


class TestOwnerDecision:
    """An owner decision states the committed value, also of a disagreeing pair."""

    def test_a_decided_value_replaces_a_disagreeing_pair(self):
        """Both estimates stay in the file, `agrees` stays false, and the decided band is the one to commit."""
        batch = Ruling.batch(disagree=True, owner_decision=Ruling.decision())
        estimate = batch.estimates[Ruling.PARAMETER]
        assert estimate.committed == UncertainValue(980, 800, 1200) and estimate.second.value == UncertainValue(1250, 1200, 1400)
        assert estimate.owner_decision is not None and estimate.owner_decision.decided_on.isoformat() == "2027-01-20"
        assert Ruling.DECISION_ID in batch.sources_read()

    @pytest.mark.parametrize(
        "changes, message",
        [
            ({"wording": ""}, r"owner_decision\.wording must be a non-empty text"),
            ({"decided_on": "20 January"}, "is not a YYYY-MM-DD date"),
            ({"decided_on": "2027-01-14"}, "lies before the batch of 2027-01-15"),
            ({"source_id": ""}, r"owner_decision\.source_id must be a non-empty text"),
            ({"source_id": "src_owner_2027_01_20"}, "must start with 'src_owner_decision_'"),
            ({"value": "980"}, r"owner_decision\.value"),
            ({"checked": True}, "owner_decision must be an object with exactly"),
        ],
    )
    def test_an_incomplete_decision_is_refused(self, changes, message):
        """Without its date, wording and entry a decision cannot be traced to the person who made it."""
        with pytest.raises(CostDataError, match=message):
            Ruling.batch(disagree=True, owner_decision=Ruling.decision(**changes))

    @pytest.mark.parametrize(
        "source_ids, expected", [((Example.SOURCE_ID, Ruling.DECISION_ID), True), ((Example.SOURCE_ID,), False), ((), False)]
    )
    def test_a_value_is_recognised_as_decided_by_the_ids_it_cites(self, source_ids, expected):
        """Published results read the ids alone; the batch file is not at hand there."""
        assert OwnerDecision.is_cited_by(source_ids) is expected

    def test_a_false_agrees_flag_is_refused_with_a_decision_too(self):
        """The decision must not hide that the estimates disagree."""
        raw = Example.raw()
        raw["estimates"][0].update(owner_decision=Ruling.decision())
        raw["estimates"][0]["second_estimate"].update(value={"min": 1200, "best_estimate": 1250, "max": 1400})
        with pytest.raises(CostDataError, match="agrees is True, but the bands say False"):
            EstimateBatch.from_json(raw, Example.BATCH_NAME)

    def test_a_correction_beside_a_decision_is_refused(self):
        """Two blocks would state two values."""
        with pytest.raises(CostDataError, match="the owner's decision alone states the value"):
            Ruling.batch(correction=Ruling.correction(), owner_decision=Ruling.decision())

    @pytest.mark.parametrize("block", ["correction", "owner_decision"])
    @pytest.mark.parametrize("parameter", ["escalation_defaults_IE.carriers.ELECTRICITY", "co2_price_paths.eu_shared.ets2_central@2030"])
    def test_a_ruling_on_a_number_without_sources_of_its_own_is_refused(self, block, parameter):
        """Citing the decision on one CO2 point would put it under every point of the path."""
        raw = Example.raw()
        raw["estimates"][0].update({"parameter": parameter, block: Ruling.correction() if block == "correction" else Ruling.decision()})
        with pytest.raises(CostDataError, match="for a field of a device or energy price row only"):
            EstimateBatch.from_json(raw, Example.BATCH_NAME)


class TestCommittedRulings:
    """The repository check holds the row and the registry to a correction or decision."""

    def test_a_corrected_and_a_decided_value_pass(self, tmp_path):
        """The two complete cases have no error, so the refusals below come from the one thing each changes."""
        assert Ruling.errors(tmp_path / "corrected", "correction", Ruling.correction()) == []
        assert Ruling.errors(tmp_path / "decided", "owner_decision", Ruling.decision()) == []

    @pytest.mark.parametrize(
        "block, change, message",
        [
            ("correction", {"row": {"notes": "The price was corrected."}}, "the note of its row does not say"),
            ("correction", {"row": {"notes": None}}, "the note of its row does not say"),
            ("correction", {"notes": "Page opened."}, "does not quote the excerpt"),
            ("correction", {"url": None}, "holds no address"),
            ("correction", {"url": ""}, "holds no address"),
            ("correction", {"url": " "}, "holds no address"),
            ("correction", {"row": {"specific_investment": {"value": Example.raw()["estimates"][0]["value"], "per_unit": "kW"}}}, "differs from the estimate of batch"),
            ("correction", {"provenance": {"author": "human"}}, "it must be one AI judgement from one batch"),
            ("owner_decision", {"provenance": {"author": "ai"}}, "was decided by the owner, so its author must be human"),
            ("owner_decision", {"provenance": {"author": "ai_checked_by_human", "checked": Ruling.CHECK}}, "so its author must be human"),
            ("owner_decision", {"provenance": {"source_ids": [Ruling.DECISION_ID]}}, "but not the batch that holds the estimates"),
            ("owner_decision", {"provenance": {"source_ids": [Example.SOURCE_ID]}}, "does not cite the decision 'src_owner_decision_2027_01_20'"),
            (
                "correction",
                {"provenance": {"source_ids": [Example.SOURCE_ID, Ruling.PAGE_ID]}, "citation": f"Owner ({OwnerDecision.CITATION_PHRASE})"},
                "but its batch records none",
            ),
            ("owner_decision", {"citation": "Decision of the project owner"}, "whose citation says"),
            ("owner_decision", {"author": "ai"}, "must be an EXPERT_ESTIMATE entry of author human"),
            ("owner_decision", {"kind": "LITERATURE"}, "must be an EXPERT_ESTIMATE entry of author human"),
        ],
    )
    def test_a_broken_rule_is_an_error(self, tmp_path, block, change, message):
        """One broken rule each: the row's note, the quoted page, the committed value, the author, the cited decision and its entry."""
        content = Ruling.correction() if block == "correction" else Ruling.decision()
        errors = Ruling.errors(tmp_path, block, content, **change)
        assert any(message in error for error in errors), errors
