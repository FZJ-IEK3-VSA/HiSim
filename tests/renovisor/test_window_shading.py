"""The ``window_shading`` measure: shutters, blinds and awnings reach the windows' solar gains.

Route E step 4d. A shading device in front of or behind the glass lets through the share F_C of the solar energy
the glazing alone would (DIN 4108-2 Table 7, or EN ISO 52022-1's simplified method for a stated transmittance). A
movable one counts as closed a constant share of the time (PHPP), and it may cover part of the windows. The
translator writes the product as one factor on the ``Building``'s glazing g, ``window_shading_device_factor``, on
the building's own devices and on a plan's, which replace them. These tests pin the physics against its sources,
the house model the measure writes, the factor the translator writes and the lines the report carries.
"""

import copy
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import pytest

from hisim.renovisor.apply import MeasureRegistry, ShadingNotes, apply, window_area_of
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.constants import ShadingDevices
from hisim.renovisor.request import ProblemCode, Request, RequestError, WindowShading
from hisim.renovisor.translate import Targets, TranslatedSystem, Translator
from hisim.renovisor.vocabulary import ReportStatus, ShadingSystem
from hisim.renovisor.whitelist import Whitelist

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


class Requests:
    """The vendored mockup with an empty package, and the shading a test puts on it."""

    #: Where the recorded twins live.
    BASE_FILES: Path = Path(__file__).resolve().parents[2] / "energy_systems"

    #: The request path of the building's shading devices.
    OCCURRENCE: str = "home_inventory.already_performed_measures.window_shading"

    #: The ``Building`` field the factor is written to.
    FIELD: str = "window_shading_device_factor"

    @classmethod
    def document(cls, building: Optional[Mapping[str, Any]] = None, plan: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """Return the mockup with the building's shading occurrence and a planned shading measure, each if given."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = []
        if building is not None:
            document["home_inventory"]["already_performed_measures"]["window_shading"] = dict(building)
        if plan is not None:
            document["package"]["measures"].append({"id": "window_shading", "options": dict(plan)})
        return document

    @classmethod
    def translate(cls, document: Mapping[str, Any]) -> Tuple[TranslatedSystem, float]:
        """Validate, apply and translate one request; return the system and the window area it simulates."""
        whitelist = Whitelist.load()
        request = Request.parse(copy.deepcopy(dict(document)))
        applied = apply(request, request.measures, whitelist)
        system = Translator(cls.BASE_FILES, whitelist).translate(request, applied)
        return system, window_area_of(applied.house, applied.archetype)

    @classmethod
    def factor(cls, system: TranslatedSystem) -> Optional[float]:
        """Return the factor the translated Building carries, or ``None`` when the field is unset."""
        config = dict(system.model.components["Building"].config)
        return config.get(cls.FIELD)

    @classmethod
    def problems(cls, document: Mapping[str, Any]) -> List[Tuple[str, str]]:
        """Return ``(path, code)`` of every problem the request checks find in one document."""
        try:
            Request.parse(copy.deepcopy(dict(document)))
        except RequestError as error:
            return [(problem.path, problem.code.value) for problem in error.problems]
        return []


@pytest.mark.base
class TestTheVocabulary:
    """Each type says where it sits and how it is worked, which is all the physics reads of it."""

    def test_six_types_sit_outside_and_three_inside(self) -> None:
        """The catalogue's ``outside_*`` types are in front of the glass."""
        assert sum(system.is_outside for system in ShadingSystem) == 6
        assert not ShadingSystem.INSIDE_PERMANENT.is_outside and ShadingSystem.OUTSIDE_MANUAL_IN_WALL_INSULATED.is_outside

    def test_only_the_fixed_inside_device_is_permanent(self) -> None:
        """A fixed film or blind shades all the time."""
        assert [system for system in ShadingSystem if system.is_permanent] == [ShadingSystem.INSIDE_PERMANENT]

    def test_automated_and_automatic_both_mean_a_control_draws_the_device(self) -> None:
        """The catalogue spells the outside types ``automated`` and the inside one ``automatic``."""
        assert {system for system in ShadingSystem if system.is_automated} == {
            ShadingSystem.OUTSIDE_AUTOMATED_EXTERIOR,
            ShadingSystem.OUTSIDE_AUTOMATED_IN_WALL,
            ShadingSystem.OUTSIDE_AUTOMATED_IN_WALL_INSULATED,
            ShadingSystem.INSIDE_AUTOMATIC,
        }


@pytest.mark.base
class TestThePhysics:
    """The numbers of :class:`ShadingDevices` against their sources."""

    @pytest.mark.parametrize(
        "outside, transmittance, reflectance, expected",
        [
            # TR Sonnenschutz (April 2024) 4.2.3 and 4.2.4, reference glazing C (U_g 1.2 W/(m2K), g 0.59).
            (True, 0.02, 0.65, 0.04),  # white roller shutter, light slots open
            (True, 0.01, 0.13, 0.08),  # dark brown mini roller shutter
            (False, 0.15, 0.82, 0.30),  # very light roller blind inside
            (False, 0.01, 0.30, 0.47),  # dark grey roller blind inside
        ],
    )
    def test_the_simplified_method_reproduces_the_published_examples(
        self, outside: bool, transmittance: float, reflectance: float, expected: float
    ) -> None:
        """EN ISO 52022-1 as TR Sonnenschutz works its four examples, to the two decimals it prints."""
        total = ShadingDevices.total_solar_energy_transmittance(outside, transmittance, reflectance, 0.59, 1.2)
        assert round(total, 2) == expected

    def test_without_a_transmittance_the_reduction_factor_is_din_4108_2s(self) -> None:
        """Table 7, two-pane glazing: shutters three-quarters closed outside, dark devices inside."""
        assert ShadingDevices.reduction_factor(ShadingSystem.OUTSIDE_MANUAL_EXTERIOR, None) == 0.30
        assert ShadingDevices.reduction_factor(ShadingSystem.INSIDE_PERMANENT, None) == 0.90

    def test_a_stated_transmittance_takes_the_simplified_method_at_the_lowest_reflectance(self) -> None:
        """The reflectance the request does not state is the method's lowest, which credits the least shading."""
        expected = ShadingDevices.total_solar_energy_transmittance(True, 0.1, 0.1, 0.59, 1.2) / 0.59
        assert ShadingDevices.reduction_factor(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, 0.1) == pytest.approx(expected)
        assert ShadingDevices.reduction_factor(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, 0.1) == pytest.approx(0.232, abs=1e-3)

    def test_the_stated_transmittances_agree_with_din_4108_2s_rows(self) -> None:
        """A dark device of low transmittance lands on Table 7's values: about 0.1 to 0.25 outside, 0.9 inside."""
        assert 0.10 <= ShadingDevices.reduction_factor(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, 0.0) <= 0.15
        assert ShadingDevices.reduction_factor(ShadingSystem.INSIDE_MANUAL, 0.1) == pytest.approx(0.90, abs=0.02)

    @pytest.mark.parametrize("transmittance", [-0.01, 0.51])
    def test_a_transmittance_outside_the_methods_range_is_refused(self, transmittance: float) -> None:
        """The request's bounds refuse it first; the physics refuses it too."""
        with pytest.raises(ValueError, match="52022-1"):
            ShadingDevices.reduction_factor(ShadingSystem.INSIDE_MANUAL, transmittance)

    def test_the_closed_share_is_phpps_for_a_movable_device_and_one_for_a_fixed_one(self) -> None:
        """70 % by hand, 80 % automated, always when fixed."""
        assert ShadingDevices.closed_share(ShadingSystem.OUTSIDE_MANUAL_IN_WALL) == 0.7
        assert ShadingDevices.closed_share(ShadingSystem.INSIDE_AUTOMATIC) == 0.8
        assert ShadingDevices.closed_share(ShadingSystem.INSIDE_PERMANENT) == 1.0

    def test_the_shaded_share_is_the_stated_area_over_the_windows_at_most_one(self) -> None:
        """No area means all the windows; more area than windows means all of them too."""
        assert ShadingDevices.shaded_share(None, 30.0) == 1.0
        assert ShadingDevices.shaded_share(12.0, 30.0) == pytest.approx(0.4)
        assert ShadingDevices.shaded_share(40.0, 30.0) == 1.0

    def test_the_factor_weights_the_reduction_by_area_and_time(self) -> None:
        """1 - s * f * (1 - F_C): an outside shutter by hand on all windows is 0.51, half of them 0.755."""
        assert ShadingDevices.device_factor(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, None, 1.0) == pytest.approx(0.51)
        assert ShadingDevices.device_factor(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, None, 0.5) == pytest.approx(0.755)
        assert ShadingDevices.device_factor(ShadingSystem.INSIDE_MANUAL, None, 0.0) == 1.0

    def test_a_shaded_share_outside_zero_to_one_is_refused(self) -> None:
        """The translator caps a stated area, so a share above one is a bug."""
        with pytest.raises(ValueError, match="share of the window area"):
            ShadingDevices.device_factor(ShadingSystem.INSIDE_MANUAL, None, 1.5)


@pytest.mark.base
class TestTheNotes:
    """The sentences say what the factor is made of and what it leaves out."""

    def test_a_movable_device_names_the_season_it_gets_wrong(self) -> None:
        """The constant closed share also shades the winter sun."""
        assert "winter" in ShadingNotes.of_type(ShadingSystem.OUTSIDE_AUTOMATED_EXTERIOR)
        assert "winter" not in ShadingNotes.of_type(ShadingSystem.INSIDE_PERMANENT)

    def test_a_roller_shutter_in_the_wall_says_its_box_is_not_modelled(self) -> None:
        """The insulated and the plain box are the same to the Building."""
        assert ShadingNotes.BOX in ShadingNotes.of_type(ShadingSystem.OUTSIDE_MANUAL_IN_WALL_INSULATED)
        assert ShadingNotes.BOX not in ShadingNotes.of_type(ShadingSystem.OUTSIDE_MANUAL_EXTERIOR)

    def test_an_area_beyond_the_windows_is_approximated(self) -> None:
        """Within the windows it is used as stated; beyond, all the windows are shaded and the line says so."""
        assert ShadingNotes.of_area(10.0, 30.0)[0] is ReportStatus.USED
        status, note = ShadingNotes.of_area(50.0, 30.0)
        assert status is ReportStatus.APPROXIMATED and "50 m2" in note

    def test_the_factor_of_a_block_is_the_physics_and_its_arithmetic_shows(self) -> None:
        """``factor_of`` writes what :meth:`ShadingDevices.device_factor` computes, rounded, and the numbers that made it."""
        factor, note = ShadingNotes.factor_of(WindowShading(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, None, 15.0), 30.0)
        assert factor == 0.755
        assert "1 - 0.5" in note and "* 0.7" in note and "(1 - 0.3)" in note


@pytest.mark.base
class TestTheMeasure:
    """What the measure writes into the house model."""

    def test_a_plan_writes_the_shading_block_whole(self) -> None:
        """Type, transmittance and area land in ``building.window.shading``; condition and year do not."""
        options = {"type_of_system": "outside_manual_in_wall", "solar_transmittance": 0.1, "area_in_m2": 10, "condition": "good"}
        request = Request.parse(Requests.document(plan=options))
        applied = apply(request, request.measures, Whitelist.load())
        assert applied.house["building"]["window"]["shading"] == {
            "type_of_system": "outside_manual_in_wall",
            "solar_transmittance": 0.1,
            "area_in_m2": 10.0,
        }
        line = applied.measures[0]
        assert line.status is ReportStatus.APPROXIMATED
        assert {option.name: option.status for option in line.options} == {
            "type_of_system": ReportStatus.APPROXIMATED,
            "solar_transmittance": ReportStatus.USED,
            "area_in_m2": ReportStatus.USED,
            "condition": ReportStatus.NOT_IMPLEMENTED_YET,
        }
        assert line.targets == [f"Building.config.{Requests.FIELD}"]

    def test_a_plan_without_a_type_takes_the_least_effective_one(self) -> None:
        """No type is an inside blind drawn by hand, and the line says so."""
        request = Request.parse(Requests.document(plan={}))
        applied = apply(request, request.measures, Whitelist.load())
        assert applied.house["building"]["window"]["shading"] == {"type_of_system": MeasureRegistry.UNSTATED_SHADING.value}
        assert applied.measures[0].status is ReportStatus.APPROXIMATED
        assert "least effective" in str(applied.measures[0].note)


@pytest.mark.base
class TestTheTranslation:
    """The factor the translated Building carries, and the lines of the building's devices."""

    def test_a_house_without_shading_leaves_the_field_unset(self) -> None:
        """No device, no field: the TABULA row's g stands exactly as before."""
        system, _ = Requests.translate(Requests.document())
        assert Requests.factor(system) is None

    def test_the_buildings_shutters_reach_the_building(self) -> None:
        """An outside roller shutter worked by hand on all windows: 0.51, the type approximated."""
        system, _ = Requests.translate(Requests.document(building={"type_of_system": "outside_manual_in_wall"}))
        assert Requests.factor(system) == 0.51
        line = system.report.line(f"{Requests.OCCURRENCE}.type_of_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.target == Targets.describe(Targets.BUILDING, Requests.FIELD)
        assert "PHPP" in str(line.note) and "0.51" in str(line.note)

    def test_a_stated_area_and_transmittance_are_used(self) -> None:
        """Half the windows behind a shutter of transmittance 0.1: the factor of the stated numbers."""
        _, window_area_in_m2 = Requests.translate(Requests.document())
        building = {"type_of_system": "outside_manual_in_wall", "solar_transmittance": 0.1, "area_in_m2": window_area_in_m2 / 2}
        system, _ = Requests.translate(Requests.document(building=building))
        expected = ShadingDevices.device_factor(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, 0.1, 0.5)
        assert Requests.factor(system) == pytest.approx(expected, abs=1e-6)
        for name in ("solar_transmittance", "area_in_m2"):
            line = system.report.line(f"{Requests.OCCURRENCE}.{name}")
            assert line is not None and line.status is ReportStatus.USED, name

    def test_an_area_beyond_the_windows_shades_all_of_them(self) -> None:
        """The building cannot shade more window than it has; the area's line says the cap."""
        system, _ = Requests.translate(Requests.document(building={"type_of_system": "inside_manual", "area_in_m2": 1000}))
        assert Requests.factor(system) == pytest.approx(0.93)
        line = system.report.line(f"{Requests.OCCURRENCE}.area_in_m2")
        assert line is not None and line.status is ReportStatus.APPROXIMATED

    def test_an_occurrence_without_a_type_is_defaulted_to_the_least_effective_one(self) -> None:
        """``{}`` says the building has shading and nothing more: an inside blind by hand, 0.93."""
        system, _ = Requests.translate(Requests.document(building={}))
        assert Requests.factor(system) == pytest.approx(0.93)
        line = system.report.line(f"{Requests.OCCURRENCE}.type_of_system")
        assert line is not None and line.status is ReportStatus.DEFAULTED and line.value == "inside_manual"

    def test_a_plan_replaces_the_buildings_devices(self) -> None:
        """Outside automated blinds replace an inside blind: 0.44, and the building's type line says it was replaced."""
        system, _ = Requests.translate(
            Requests.document(building={"type_of_system": "inside_manual"}, plan={"type_of_system": "outside_automated_exterior"})
        )
        assert Requests.factor(system) == pytest.approx(0.44)
        line = system.report.line(f"{Requests.OCCURRENCE}.type_of_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED and "replaces" in str(line.note)

    def test_the_condition_and_the_year_are_listed(self) -> None:
        """Neither has a HiSim parameter."""
        system, _ = Requests.translate(
            Requests.document(building={"type_of_system": "inside_manual", "condition": "bad", "installation_year": 1990})
        )
        for name in ("condition", "installation_year"):
            line = system.report.line(f"{Requests.OCCURRENCE}.{name}")
            assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET, name

    def test_none_on_the_building_says_the_bare_glazing_stands(self) -> None:
        """``window_shading: none`` writes nothing and says what that means."""
        document = Requests.document()
        document["home_inventory"]["already_performed_measures"]["window_shading"] = "none"
        system, _ = Requests.translate(document)
        assert Requests.factor(system) is None
        line = system.report.line(Requests.OCCURRENCE)
        assert line is not None and "no shading device" in str(line.note)


@pytest.mark.base
class TestTheBounds:
    """The stated transmittance is bounded by the method's range, the area by the catalogue's note."""

    @pytest.mark.parametrize("transmittance, refused", [(0.0, False), (0.5, False), (0.6, True)])
    def test_a_transmittance_above_the_methods_range_is_refused(self, transmittance: float, refused: bool) -> None:
        """EN ISO 52022-1's simplified method covers a device transmittance up to 0.5."""
        document = Requests.document(plan={"type_of_system": "inside_manual", "solar_transmittance": transmittance})
        expected = [("package.measures[0].options.solar_transmittance", ProblemCode.RANGE_EXCEEDED.value)] if refused else []
        assert Requests.problems(document) == expected

    def test_an_area_of_zero_is_refused(self) -> None:
        """The catalogue: the window area the device shades, above 0."""
        document = Requests.document(building={"type_of_system": "inside_manual", "area_in_m2": 0})
        assert Requests.problems(document) == [(f"{Requests.OCCURRENCE}.area_in_m2", ProblemCode.RANGE_EXCEEDED.value)]
