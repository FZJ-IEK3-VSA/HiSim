"""What becomes of the modules on a roof face when a later record describes it: kept, extended or exchanged."""

from typing import Any, ClassVar, Dict

import pytest

from hisim.economics.solar_faces import FaceChange, SolarFaceRecords

pytestmark = pytest.mark.base


class TestTheComparisonOfTwoFaceRecords:
    """`SolarFaceRecords.change`, from which the translator and the staged command know whether an array is bought."""

    #: 3 kW of modules on a quarter of the south face.
    SOUTH: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": 3000}
    WITHOUT_SHARE: ClassVar[Dict[str, Any]] = {"azimuth_in_degree": 180, "tilt_in_degree": 30, "power_in_watt": 3000}

    @pytest.mark.parametrize(
        "before, now, change",
        [
            pytest.param(SOUTH, {}, FaceChange.KEPT, id="the same record"),
            pytest.param(SOUTH, {"power_in_watt": 3000.0, "condition": None}, FaceChange.KEPT, id="a null states nothing"),
            pytest.param(SOUTH, {"used_area_in_percent": 50, "power_in_watt": 5500}, FaceChange.EXTENDED, id="larger share, more power"),
            pytest.param(SOUTH, {"used_area_in_percent": 50}, FaceChange.EXCHANGED, id="larger share, same power"),
            pytest.param(SOUTH, {"used_area_in_percent": 50, "power_in_watt": 2500}, FaceChange.EXCHANGED, id="larger share, less power"),
            pytest.param(SOUTH, {"power_in_watt": 3500}, FaceChange.EXCHANGED, id="same share, more power"),
            pytest.param(SOUTH, {"used_area_in_percent": 20}, FaceChange.EXCHANGED, id="smaller share, same power"),
            pytest.param(SOUTH, {"used_area_in_percent": 20, "power_in_watt": 3500}, FaceChange.EXCHANGED, id="smaller share, more power"),
            pytest.param(SOUTH, {"used_area_in_percent": None}, FaceChange.EXCHANGED, id="the share is no longer stated"),
            pytest.param(SOUTH, {"installation_year": 2026}, FaceChange.EXCHANGED, id="a year is added"),
            pytest.param(
                {**SOUTH, "condition": "good"}, {"used_area_in_percent": 50, "power_in_watt": 5500, "condition": "medium"}, FaceChange.EXCHANGED,
                id="larger in another condition",
            ),
            pytest.param(WITHOUT_SHARE, {"used_area_in_percent": 25}, FaceChange.KEPT, id="a share is added to a record without one"),
            pytest.param(WITHOUT_SHARE, {"used_area_in_percent": 25, "power_in_watt": 5500}, FaceChange.EXTENDED, id="a share and more power are added"),
            pytest.param(WITHOUT_SHARE, {"power_in_watt": 5500}, FaceChange.EXCHANGED, id="more power and never a share"),
        ],
    )
    def test_a_later_record_of_the_same_face(self, before: Dict[str, Any], now: Dict[str, Any], change: FaceChange) -> None:
        """`now` holds the fields the later record changes; every other one is as before."""
        assert SolarFaceRecords.change(before=before, now={**before, **now}) is change

    def test_modules_nobody_described(self) -> None:
        """They stay as long as nobody describes them, and a first record is taken for other modules, its power being new."""
        assert SolarFaceRecords.change(before={}, now={}) is FaceChange.KEPT
        assert SolarFaceRecords.change(before={}, now={"power_in_watt": 2400}) is FaceChange.EXCHANGED

    def test_the_stated_fields_are_the_ones_without_a_null(self) -> None:
        """A field with a null is left out, a zero is a statement."""
        assert SolarFaceRecords.stated({"tilt_in_degree": 0, "condition": None, "power_in_watt": 3000}) == {"tilt_in_degree": 0, "power_in_watt": 3000}
