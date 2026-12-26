"""What may stand between two AI estimates of a value and the value that is committed: a correction or a decision.

A batch file (`estimate_batches.py`) holds two blind estimates per value, and normally the first is committed. Two
cases differ, and each is recorded beside the untouched estimates:

- `EstimateCorrection`: both estimates agree, but rest on a rule or a sum that a published page proves wrong. Example:
  the brief taxed all labour of an air sealing at 9 %, the tax office's page leaves the job at 21 %.
- `OwnerDecision`: the project owner chose the value, normally because the estimates disagree. Example: 900 against
  583 kg CO2 per kW of solar panels.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, ClassVar, FrozenSet, Iterable, Tuple

from hisim.economics.catalog_entries import CostDataError
from hisim.contracts.uncertainty import UncertainValue


class RulingFields:
    """Readers of the fields both kinds of ruling hold; each names the location of a bad field in its error."""

    @staticmethod
    def require_keys(raw: Any, keys: FrozenSet[str], context: str) -> None:
        """Refuse a block that is not an object with exactly `keys`.

        Raises:
            CostDataError: If `raw` is not an object, or a key is missing or unknown.
        """
        if not isinstance(raw, dict) or set(raw.keys()) != keys:
            got = sorted(raw.keys()) if isinstance(raw, dict) else raw
            raise CostDataError(f"{context} must be an object with exactly {sorted(keys)}, got {got!r}.")

    @staticmethod
    def text(raw: Any, context: str) -> str:
        """Return a non-empty text as it stands.

        Raises:
            CostDataError: If `raw` is not a string or holds only white space.
        """
        if not isinstance(raw, str) or not raw.strip():
            raise CostDataError(f"{context} must be a non-empty text, got {raw!r}.")
        return raw

    @staticmethod
    def band(raw: Any, context: str) -> UncertainValue:
        """Return a band ``{"min", "best_estimate", "max"}`` or a single number as an `UncertainValue`.

        Raises:
            CostDataError: If a value is missing or no number, such as null, or the three values are not in order.
        """
        try:
            return UncertainValue.from_json(raw, context=context)
        except (ValueError, TypeError) as err:
            raise CostDataError(f"{context}: {err}") from err

    @classmethod
    def day(cls, raw: Any, context: str) -> date:
        """Return a date written exactly as ``YYYY-MM-DD``; ``2027-1-20`` and ``20270120`` are refused.

        Raises:
            CostDataError: If `raw` is no text, names no day of the calendar or writes one in another form.
        """
        text = cls.text(raw, context)
        try:
            day = date.fromisoformat(text)
        except ValueError as err:
            raise CostDataError(f"{context} {text!r} is not a YYYY-MM-DD date.") from err
        if day.isoformat() != text:
            raise CostDataError(f"{context} {text!r} is not a YYYY-MM-DD date.")
        return day


@dataclass(frozen=True)
class CorrectionEvidence:
    """A page that proves the error of an estimate: its registry id and the sentence that proves it, quoted.

    The registry entry must hold the page's address and quote the same excerpt in its notes; the repository check
    compares the two (`validation.validate_estimate_batches`).
    """

    source_id: str
    excerpt: str

    #: The keys of the block in the batch file.
    KEYS: ClassVar[FrozenSet[str]] = frozenset({"source_id", "excerpt"})

    @classmethod
    def from_json(cls, raw: Any, context: str) -> "CorrectionEvidence":
        """Parse ``{"source_id": "src_tax_decree", "excerpt": "..."}``; both are non-empty texts.

        Raises:
            CostDataError: If a key is missing or unknown, or a text is empty.
        """
        RulingFields.require_keys(raw, cls.KEYS, context)
        return cls(source_id=RulingFields.text(raw["source_id"], f"{context}.source_id"), excerpt=RulingFields.text(raw["excerpt"], f"{context}.excerpt"))


@dataclass(frozen=True)
class EstimateCorrection:
    """The corrected value of an estimate that rests on a factual error in a rule or in arithmetic.

    `error` says what was wrong, `calculation` how `value` follows from `original_value`, and `evidence` quotes the
    pages that prove the error. A different judgement is no correction: it goes to a person. No second estimator
    confirms a correction, so the note of the row that uses it must say so (`ROW_NOTE_PHRASE`).
    """

    error: str
    original_value: UncertainValue
    value: UncertainValue
    calculation: str
    evidence: Tuple[CorrectionEvidence, ...]

    #: The keys of the block in the batch file.
    KEYS: ClassVar[FrozenSet[str]] = frozenset({"error", "original_value", "value", "calculation", "evidence"})
    #: The words the note of a row with a corrected value must contain.
    ROW_NOTE_PHRASE: ClassVar[str] = "no second estimate confirms the correction"

    @classmethod
    def from_json(cls, raw: Any, context: str) -> "EstimateCorrection":
        """Parse a `correction` block.

        Example: ``{"error": "...", "original_value": {"min": 6, "best_estimate": 31, "max": 64}, "value": {"min": 6,
        "best_estimate": 33.4, "max": 64}, "calculation": "...", "evidence": [{"source_id": "...", "excerpt": "..."}]}``.

        Raises:
            CostDataError: If a key is missing or unknown, a text or the evidence is empty, or a band is malformed.
        """
        RulingFields.require_keys(raw, cls.KEYS, context)
        if not isinstance(raw["evidence"], list) or not raw["evidence"]:
            raise CostDataError(f"{context}.evidence must be a non-empty list; a correction quotes the page that proves the error.")
        return cls(
            error=RulingFields.text(raw["error"], f"{context}.error"),
            original_value=RulingFields.band(raw["original_value"], f"{context}.original_value"),
            value=RulingFields.band(raw["value"], f"{context}.value"),
            calculation=RulingFields.text(raw["calculation"], f"{context}.calculation"),
            evidence=tuple(CorrectionEvidence.from_json(item, f"{context}.evidence[{index}]") for index, item in enumerate(raw["evidence"])),
        )

    def check_against(self, first: UncertainValue, second: UncertainValue, context: str) -> None:
        """Refuse a correction that misquotes the first estimate, changes nothing, widens its band or leaves a band.

        A corrected best estimate outside either estimate's band contradicts the estimates and not only their sum, so
        the case goes to the owner. An exact estimate, such as a VAT rate of 13 %, has no band to move in.
        Example: 31 in [6, 64] and 21.6 in [8.5, 55] may be corrected to 33.4 in [6, 64], but not to 60.

        Args:
            first: The first estimate's band, which would be committed without the correction.
            second: The second estimate's band.
            context: The location of the block, quoted in the errors.

        Raises:
            CostDataError: In each of the four cases.
        """
        if self.original_value != first:
            raise CostDataError(f"{context}.original_value {self.original_value} is not the first estimate {first}.")
        if self.value == first:
            raise CostDataError(f"{context} repeats the first estimate {first}; leave it out where nothing changes.")
        for band, name in ((first, "first"), (second, "second")):
            if not band.minimum <= self.value.best_estimate <= band.maximum:
                raise CostDataError(
                    f"{context}: the corrected best estimate {self.value.best_estimate} lies outside the {name} estimate's band {band}; the case goes to the owner."
                )
        if self.value.minimum < first.minimum or self.value.maximum > first.maximum:
            raise CostDataError(f"{context}: the corrected band {self.value} is wider than the first estimate's {first}; a band is never widened.")


@dataclass(frozen=True)
class OwnerDecision:
    """The value the project owner chose for an item two AI estimates did not settle.

    `wording` is the owner's decision in the owner's words, `source_id` the registry entry of the decision (kind
    EXPERT_ESTIMATE, author `human`). The committed value has the author `human` too, because a person set it, and cites
    that entry beside the batch. Deciding was no check of the sources: the entry's citation says so
    (`CITATION_PHRASE`), and published results count the value as unreviewed (`is_cited_by`).
    """

    value: UncertainValue
    decided_on: date
    wording: str
    source_id: str

    #: The keys of the block in the batch file.
    KEYS: ClassVar[FrozenSet[str]] = frozenset({"value", "decided_on", "wording", "source_id"})
    #: The words the citation of the decision's registry entry must contain; published input lists show the citation.
    CITATION_PHRASE: ClassVar[str] = "a decision, not a check of the sources"
    #: How the registry id of every decision starts, so that a value shows by its citations alone that it was decided.
    SOURCE_ID_PREFIX: ClassVar[str] = "src_owner_decision_"

    @classmethod
    def is_cited_by(cls, source_ids: Iterable[str]) -> bool:
        """Return whether one of the cited registry entries is a decision of the owner.

        Example: ``["src_ai_2026_12_21_nl", "src_owner_decision_2027_01_20"]`` gives True.
        """
        return any(source_id.startswith(cls.SOURCE_ID_PREFIX) for source_id in source_ids)

    @classmethod
    def from_json(cls, raw: Any, batch_date: date, context: str) -> "OwnerDecision":
        """Parse an `owner_decision` block of a batch made on `batch_date`.

        Example: ``{"value": 740, "decided_on": "2027-01-20", "wording": "Take the middle of the two.", "source_id":
        "src_owner_decision_2027_01_20"}``.

        Raises:
            CostDataError: If a key is missing or unknown, a text is empty, the band is malformed, `source_id` does not
                start with `SOURCE_ID_PREFIX`, or `decided_on` is no ``YYYY-MM-DD`` date or lies before the batch, whose
                estimates the owner decided about.
        """
        RulingFields.require_keys(raw, cls.KEYS, context)
        decided_on = RulingFields.day(raw["decided_on"], f"{context}.decided_on")
        if decided_on < batch_date:
            raise CostDataError(f"{context}.decided_on {decided_on.isoformat()} lies before the batch of {batch_date.isoformat()} whose estimates it decides about.")
        source_id = RulingFields.text(raw["source_id"], f"{context}.source_id")
        if not cls.is_cited_by([source_id]):
            raise CostDataError(f"{context}.source_id {source_id!r} must start with {cls.SOURCE_ID_PREFIX!r}, by which a value is recognised as decided.")
        return cls(
            value=RulingFields.band(raw["value"], f"{context}.value"),
            decided_on=decided_on,
            wording=RulingFields.text(raw["wording"], f"{context}.wording"),
            source_id=source_id,
        )
