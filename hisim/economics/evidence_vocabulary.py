"""The closed vocabularies with which a cost or subsidy data file rates its values.

`EvidenceClass` says what stands behind a value's best estimate, `EvidenceAuthor` who set it, `BandBasis` what its
band rests on and `PriceScope` what a device price covers. The data files spell each member as its lowercase value,
and `DataFileVocabulary.from_field` reads one from a row, refusing a missing or unknown value with a
`CostDataError`.

The vocabularies live apart from the source registry (`sources.py`) because the provenance ledger carries the
class, the author and the band basis of every database value it records, and the ledger module must not import the
data layer.
"""

from __future__ import annotations

import enum
from typing import Any, Mapping, Self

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
