"""The closed vocabularies with which a cost or subsidy data file rates its values.

`EvidenceClass` says what stands behind a value's best estimate, `EvidenceAuthor` who set it, `BandBasis` what its
band rests on and `PriceScope` what a device price covers; `HumanCheck` is the signed check of a value an AI set. The data files spell each member as its lowercase value,
and `DataFileVocabulary.from_field` reads one from a row, refusing a missing or unknown value with a
`CostDataError`.

The vocabularies live apart from the source registry (`sources.py`) because the provenance ledger carries the
class, the author, the check, the band basis and the price scope of every database value it records, and the ledger
module must not import the data layer.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, Mapping, Self

from hisim.economics.catalog_entries import CostDataError


class DataFileVocabulary(str, enum.Enum):
    """Base of the closed vocabularies a data file spells as lowercase strings, with the parser that reads them.

    A subclass lists its members; `from_field` reads one from a row and refuses a missing or unknown value with a
    `CostDataError`, so a misspelt rating fails the load like an unknown source id does.
    """

    @classmethod
    def from_field(cls, row: Mapping[str, Any], key: str, context: str) -> Self:
        """Return the member a data-file row states under `key`.

        Example: ``EvidenceClass.from_field({"evidence_class": "judgement"}, "evidence_class", "devices_DE.json:PV")``
        returns `EvidenceClass.JUDGEMENT`.

        Args:
            row: The raw JSON object of the row.
            key: The field to read.
            context: The location of the row, quoted in the error.

        Returns:
            The member whose value equals the field.

        Raises:
            CostDataError: If the field is missing or null, or its value is not the value of a member.
        """
        admissible = ", ".join(member.value for member in cls)
        if row.get(key) is None:
            raise CostDataError(f"{context} misses mandatory field {key!r} (one of: {admissible}).")
        for member in cls:
            if row[key] == member.value:
                return member
        raise CostDataError(f"{context}: {key} {row[key]!r} is not one of: {admissible}.")


class EvidenceClass(DataFileVocabulary):
    """What stands behind the best estimate of a value; the four classes have no order between them.

    - FIELD_DATA: an aggregate over the costs of completed projects, delivered under a data agreement and not
      published, such as the median installed price of 240 external wall insulations in one region.
    - PUBLISHED: a study, statistic, statute or price list that states the value for this item, country and unit.
    - DERIVED: stated arithmetic on field data or published values, such as a 2015 price times a price index.
    - JUDGEMENT: an estimate by an expert or an AI without a source that states the value.
    """

    FIELD_DATA = "field_data"
    PUBLISHED = "published"
    DERIVED = "derived"
    JUDGEMENT = "judgement"


class EvidenceAuthor(DataFileVocabulary):
    """Who set a value and its citation, or who entered a registry entry.

    AI_CHECKED_BY_HUMAN is admissible only with a `checked` block that names the person, the date and what was
    checked (`HumanCheck`); the approval of a pull request is no such check.
    """

    HUMAN = "human"
    AI = "ai"
    AI_CHECKED_BY_HUMAN = "ai_checked_by_human"


class BandBasis(DataFileVocabulary):
    """What the band of a value (its minimum and maximum) rests on.

    - SOURCE_STATISTIC: a statistic of the source or the field data, such as the 10th and 90th percentile.
    - SOURCE_RANGE: a range the source gives.
    - JUDGEMENT: an assumption.

    The band states the spread between buildings, not the quality of the data, so it is never widened because a value
    is an estimate.
    """

    SOURCE_STATISTIC = "source_statistic"
    SOURCE_RANGE = "source_range"
    JUDGEMENT = "judgement"


class PriceScope(DataFileVocabulary):
    """What the price of a device row covers.

    - INSTALLED: what the household pays for the finished job: the device or material, small parts, labour and
      commissioning, without planning and without removing the old device.
    - DEVICE_ONLY: the device or material alone.
    """

    INSTALLED = "installed"
    DEVICE_ONLY = "device_only"


@dataclass(frozen=True)
class HumanCheck:
    """The signed `checked` block of a value an AI set and a person checked: who, on which date, and what.

    Example: ``{"by": "A. Person", "on": "2027-01-15", "what": "the excerpt against the archived PDF"}``. Only a person
    writes it; the loader checks that it is there and complete, not that the check was done.
    """

    checked_by: str
    checked_on: date
    what_was_checked: str

    @classmethod
    def from_json(cls, raw: Any, context: str) -> "HumanCheck":
        """Parse a `checked` block: an object with the non-empty strings `by`, `on` (an ISO date) and `what`.

        Args:
            raw: The block as it stands in the file.
            context: The location of the statement, quoted in the error.

        Returns:
            The parsed block.

        Raises:
            CostDataError: If the block is not an object, a key is missing or empty, or `on` is not a `YYYY-MM-DD` date.
        """
        if not isinstance(raw, dict):
            raise CostDataError(f"{context}: checked must be an object {{by, on, what}}, got {raw!r}.")
        unknown = sorted(set(raw) - {"by", "on", "what"})
        if unknown:
            raise CostDataError(f"{context}: unknown key(s) in checked block: {unknown} (allowed: by, on, what).")
        for key in ("by", "on", "what"):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                raise CostDataError(f"{context}: the checked block misses {key!r} (it needs by, on and what), got {raw!r}.")
        try:
            checked_on = datetime.strptime(raw["on"], "%Y-%m-%d").date()
        except ValueError as err:
            raise CostDataError(f"{context}: checked.on {raw['on']!r} is not a YYYY-MM-DD date.") from err
        return cls(checked_by=raw["by"], checked_on=checked_on, what_was_checked=raw["what"])

    def to_json(self) -> Dict[str, str]:
        """Return the block as a file states it, the inverse of :meth:`from_json`: ``{"by", "on", "what"}``."""
        return {"by": self.checked_by, "on": self.checked_on.isoformat(), "what": self.what_was_checked}
