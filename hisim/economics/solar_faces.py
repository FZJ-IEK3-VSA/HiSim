"""What becomes of the solar modules on one roof face when a later record describes that face.

A face record is one entry of a photovoltaic installation as the request states it, for example
``{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000}``. The translator compares
a plan's record with the building's, and the staged command compares the records of two consecutive stages. Both ask
`SolarFaceRecords.change`, so an array is the same one for both.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, ClassVar, Dict, Mapping, Tuple


class FaceChange(str, Enum):
    """What a later record does with the modules an earlier one describes on the same face."""

    KEPT = "kept"
    EXTENDED = "extended"
    EXCHANGED = "exchanged"


class SolarFaceRecords:
    """The field names of a face record and the comparison of two of them, as the contract's note on ``faces`` states it."""

    SHARE: ClassVar[str] = "used_area_in_percent"
    POWER: ClassVar[str] = "power_in_watt"
    YEAR: ClassVar[str] = "installation_year"
    PERFORMANCE: ClassVar[str] = "remaining_performance_in_percent"
    #: The fields that name the roof face, stated together or not at all.
    ORIENTATION: ClassVar[Tuple[str, str]] = ("azimuth_in_degree", "tilt_in_degree")

    @staticmethod
    def stated(record: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the fields a record states; a null states nothing."""
        return {name: value for name, value in record.items() if value is not None}

    @classmethod
    def change(cls, *, before: Mapping[str, Any], now: Mapping[str, Any]) -> FaceChange:
        """Return whether the modules of `before` are kept, extended or exchanged by the record `now` of the same face.

        - Equal records keep the modules.
        - A larger share of the face and a higher power, with every other field equal, extend them.
        - Any other difference exchanges them: a smaller share, more power on the same share, another year or condition, or
          a field that is no longer stated.

        An earlier record may leave out its share. It is then compared without one, so a share that is only added changes
        nothing. Example: 3,000 W on 25 % of the face and then 5,500 W on 50 % is an extension by 2,500 W.

        Args:
            before: The earlier record; empty for modules nobody has described.
            now: The later record.

        Returns:
            What becomes of the modules.
        """
        earlier, later = cls.stated(before), cls.stated(now)
        has_larger_share = later.get(cls.SHARE, 0.0) > earlier.get(cls.SHARE, 0.0)
        if cls.SHARE not in earlier:
            later.pop(cls.SHARE, None)
        differing = {name for name in {*earlier, *later} if earlier.get(name) != later.get(name)}
        if not differing:
            return FaceChange.KEPT
        both_state_a_power = cls.POWER in earlier and cls.POWER in later
        if differing <= {cls.SHARE, cls.POWER} and has_larger_share and both_state_a_power and later[cls.POWER] > earlier[cls.POWER]:
            return FaceChange.EXTENDED
        return FaceChange.EXCHANGED
