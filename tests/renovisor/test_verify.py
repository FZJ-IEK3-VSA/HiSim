"""Tier 1 of the path verification: the anchor, one-change bases, the three stages and the report.

Every test runs a handful of probes, never the whole set except the one sharing the
``verification_report`` session fixture: the ``pytest (renovisor-probes)`` job of ``tests.yml``
runs the whole set once alongside the capability-document tests, and what is tested here is that
the harness tells a probe that works from one that does not. The broken cases are made by
breaking the translator or the probe on purpose, one at a time.
"""

import dataclasses
import json
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

from hisim.renovisor import translate as translate_module
from hisim.renovisor.capabilities import Conditions, Probe, ProbeKind, ProbeResult, ProbeRunner, ProbeSet
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.request import Request
from hisim.renovisor.translate import Targets, Translator
from hisim import log
from hisim.renovisor.verify import LOG_DIRECTORY, VerifyExitCode, hisim_log_in, verify
from hisim.renovisor.verify.leaves import ABSENT, RequestLeaves
from hisim.renovisor.verify.probes import Completeness, MissingProbe, ProbeBases
from hisim.renovisor.verify.render import ReportWriter
from hisim.renovisor.verify.runner import (
    Announced,
    ArtefactCache,
    Announcements,
    Artefacts,
    CellState,
    IssueCode,
    Refusal,
    Stage,
    VerificationReport,
    VerificationRunner,
)
from hisim.renovisor.whitelist import TranslatorError
from tests.renovisor.conftest import REPORT_DIRECTORY

#: The probe of the spec's own worked example: the external insulation's thickness.
THICKNESS = "option:external_insulation.thickness_in_mm=500"

#: A leaf the translator lists as not implemented: the panes have no parameter on the Building.
PANES = "field:already_performed_measures.windows.glazing_panes=3"

#: A leaf that lands on exactly one configuration field and nothing else, below an occurrence its base adds: a
#: battery's state of health scales the usable capacity alone (the roof share that was this probe left with
#: contract a2dc2f4).
SHARE = "field:already_performed_measures.battery_system.state_of_health_in_percent=4"

#: A leaf that lands on exactly one configuration field, measured from the heat pump its prelude states: the rated W35 SCOP.
RATING = "field:already_performed_measures.heating_system.scop_en14825_w35=10"

#: Two probes of one leaf below an occurrence the anchor leaves out, which share the prelude that adds it.
BATTERY_CAPACITIES = ("field:already_performed_measures.battery_system.capacity_in_kwh=0.2", "field:already_performed_measures.battery_system.capacity_in_kwh=200")

#: A probe that sends the anchor's own value, and so is measured from its sibling.
DETACHED = "field:building_config.general.tabula_building_type=SFH"

#: A pair whose emitter is not_implemented_yet beside direct electric heating, although the field alone is used.
EMITTER_ON_ELECTRIC_HEATING = "pair:surface_heating_on_electric_heating"

#: The single-change probe the capability document announces the emitter's status from: used.
EMITTER = "field:already_performed_measures.heat_distribution_system.type_of_system=surface_heating"

#: A single change the translator approximates: a combi is modelled as a cylinder the generator heats.
COMBI = "field:already_performed_measures.hot_water_system.type_of_system=from_space_heating_combi"

#: An option probe whose base, ``measure:battery_system``, carries the measure with no option at all.
BATTERY_CAPACITY = "option:battery_system.capacity_in_kwh=200"

#: A country the semantic checks refuse on purpose: it has no TABULA typology.
SPAIN = "field:location.country_code=ES"

#: The emitter's path, in the report's spelling.
EMITTER_PATH = "home_inventory.already_performed_measures.heat_distribution_system.type_of_system"

#: The building's generator's path, which the emitter's condition names.
GENERATOR_PATH = "home_inventory.already_performed_measures.heating_system.type_of_system"


def _probes(*names: str) -> Sequence[Probe]:
    """Return the named probes of the committed set, in the given order."""
    by_name = {probe.name: probe for probe in ProbeSet.build()}
    return [by_name[name] for name in names]


@pytest.fixture(scope="module", name="runner")
def fixture_runner() -> VerificationRunner:
    """One runner over one artefact cache for the module, so the anchor and each probe translate once.

    A translation is a function of the request only while nobody patches the translator, so a test
    that breaks the translator or a probe runs on a fresh ``VerificationRunner()`` instead, and
    its refusal or error cannot land in this cache.
    """
    return VerificationRunner(cache=ArtefactCache())


def _run(runner: VerificationRunner, *names: str) -> VerificationReport:
    """Run tier 1 over the named probes only."""
    return runner.run(_probes(*names))


def _verdict(report: VerificationReport, name: str) -> Any:
    """Return the verdict of one probe."""
    return next(verdict for verdict in report.verdicts if verdict.probe.name == name)


@pytest.mark.base
class TestTheAnchorAndTheBases:
    """Everything is measured from the anchor, and every base isolates one change."""

    def test_the_anchor_is_the_mockup_with_an_empty_measure_list(self, runner: VerificationRunner) -> None:
        """Spec §3: the mostly-uncustomized house of mockup 1, with no package."""
        report = _run(runner, "anchor")
        verdict = _verdict(report, "anchor")
        mockup = ContractFiles.request_mockup()

        assert verdict.probe.document["package"]["measures"] == []
        assert verdict.probe.document["home_inventory"] == mockup["home_inventory"]
        assert verdict.probe.base_document is None
        assert verdict.cells[Stage.REQUEST] is CellState.AS_EXPECTED
        assert verdict.tested.finished

    def test_an_anchor_that_carries_measures_fails_stage_one(self) -> None:
        """The guard reads the nested ``package.measures``; it used to look the dotted path up as one key and never fired."""
        anchor = ProbeBases.build(_probes("anchor"))[0]
        document = dict(anchor.document, package={"measures": [{"id": "external_insulation"}]})

        # pylint: disable=protected-access
        state, remark = VerificationRunner._request_cell(dataclasses.replace(anchor, document=document), (), ())
        assert state is CellState.FAILED and "carries measures" in remark
        assert VerificationRunner._request_cell(anchor, (), ())[0] is CellState.AS_EXPECTED

    def test_an_option_is_measured_from_its_measure(self) -> None:
        """The option probe's base switches the measure on, so the diff is the option alone."""
        probe = ProbeBases.build(_probes(THICKNESS))[0]

        assert probe.base_name == "measure:external_insulation"
        assert [change.path for change in probe.stage_one] == [
            "package.measures[id=external_insulation].options.thickness_in_mm"
        ]

    def test_a_value_the_base_already_carries_is_measured_from_its_sibling(self) -> None:
        """The anchor is a single-family house, so SFH is measured from TH."""
        probe = ProbeBases.build(_probes(DETACHED))[0]
        (change,) = probe.stage_one

        assert probe.base_name == "field:building_config.general.tabula_building_type=TH"
        assert (change.path, change.before, change.after) == (
            "home_inventory.building_config.general.tabula_building_type", "TH", "SFH"
        )

    def test_a_block_field_is_measured_from_its_block_probe(self) -> None:
        """The prelude that switches the occurrence on is the base; the change is the leaf, and the ``{}`` it fills."""
        probe = ProbeBases.build(_probes(SHARE))[0]

        assert probe.base_name == "block:battery_system"
        assert [change.path for change in probe.stage_one] == [
            "home_inventory.already_performed_measures.battery_system",
            "home_inventory.already_performed_measures.battery_system.state_of_health_in_percent",
        ]

    def test_building_a_request_leaves_the_probe_as_it_was(self) -> None:
        """Probe.document used to write a shared prelude block into the request and then mutate it."""
        probe, sibling = _probes(*BATTERY_CAPACITIES)
        before = json.dumps(sibling.inventory, sort_keys=True), json.dumps(probe.inventory, sort_keys=True)

        probe.document(ProbeSet.anchor())

        assert (json.dumps(sibling.inventory, sort_keys=True), json.dumps(probe.inventory, sort_keys=True)) == before

    def test_the_cache_key_is_the_translators_content_hash(self) -> None:
        """One recipe for the harness, the file name and the backend's job id."""
        anchor = ProbeSet.anchor()

        assert Request.hash_of(anchor) == Request.parse(anchor).content_hash()
        assert ProbeBases.build(_probes("anchor"))[0].request_hash == Request.hash_of(anchor)

    def test_a_sibling_the_validation_accepts_is_preferred(self) -> None:
        """IE is the anchor's own country; ES would be the first sibling but is refused, so NL is the base."""
        probe = ProbeBases.build(_probes("field:location.country_code=IE"))[0]

        assert probe.base_name == "field:location.country_code=NL"

    def test_a_package_is_keyed_by_measure_id(self) -> None:
        """Adding a measure in front of another must not read as a change of the other."""
        leaves = RequestLeaves.of({"package": {"measures": [{"id": "a", "options": {"x": 1}}, {"id": "b"}]}})

        assert leaves == {"package.measures[id=a].options.x": 1, "package.measures[id=b]": {}}


@pytest.mark.base
class TestTheThreeStages:
    """One probe that works, one that is listed, and two broken on purpose."""

    def test_the_thickness_probe_is_one_used_change_that_moves_the_facade(self, runner: VerificationRunner) -> None:
        """Spec §5's worked example: request -> used -> Building.config.facade_u_value..., lower."""
        verdict = _verdict(_run(runner, THICKNESS), THICKNESS)
        (line,) = verdict.stage_two
        facade = next(
            change for change in verdict.stage_three
            if change.path == "Building.config.facade_u_value_in_watt_per_m2_per_kelvin"
        )

        assert len(verdict.stage_one) == 1 and verdict.stage_one[0].after == 500
        assert line.status == "used"
        assert facade.after < facade.before
        assert facade.source == "home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin"
        assert set(verdict.cells.values()) == {CellState.AS_EXPECTED}

    def test_a_not_implemented_leaf_is_drawn_half(self, runner: VerificationRunner) -> None:
        """Accepted, listed with its note, acted on by nothing: ◐ in both columns."""
        verdict = _verdict(_run(runner, PANES), PANES)

        assert verdict.stage_two[0].status == "not_implemented_yet"
        assert verdict.stage_two[0].note
        assert verdict.stage_three == ()
        assert verdict.cells[Stage.MAPPING] is CellState.AS_LISTED
        assert verdict.cells[Stage.SYSTEM] is CellState.AS_LISTED
        assert CellState.AS_LISTED.glyph == "◐"

    def test_a_translator_that_ignores_a_used_field_is_a_no_effect_finding(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The report says used, the file does not change: ○, listed as a finding, not a failure."""
        original = translate_module._TranslationState.write  # pylint: disable=protected-access

        def ignoring_the_rating(self: Any, component: str, field_name: str, *arguments: Any, **keywords: Any) -> bool:
            if field_name == Targets.STANDARDIZED_SCOP_W35:
                return True
            return bool(original(self, component, field_name, *arguments, **keywords))

        monkeypatch.setattr(
            translate_module._TranslationState, "write", ignoring_the_rating  # pylint: disable=protected-access
        )
        report = _run(VerificationRunner(), RATING)
        verdict = _verdict(report, RATING)

        assert verdict.stage_two[0].status == "used"
        assert verdict.stage_three == ()
        assert verdict.cells[Stage.SYSTEM] is CellState.NO_EFFECT
        assert [issue.probe for issue in report.findings()] == [RATING]
        assert not report.failures()

    def test_a_translation_that_raises_fails_the_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A probe the translator cannot take is ✖ and a failure by name."""
        original = Translator.translate

        def refusing_the_share(self: Translator, request: Request, applied: Any) -> Any:
            if (request.house_document.get("battery") or {}).get("state_of_health_in_percent") == 4:
                raise TranslatorError("broken on purpose")
            return original(self, request, applied)

        monkeypatch.setattr(Translator, "translate", refusing_the_share)
        runner = VerificationRunner()
        report = runner.run(_probes(SHARE))
        verdict = _verdict(report, SHARE)

        assert verdict.cells[Stage.MAPPING] is CellState.FAILED
        assert verdict.cells[Stage.SYSTEM] is CellState.FAILED
        assert [(issue.code, issue.probe) for issue in report.failures()] == [(IssueCode.TRANSLATION_ERROR, SHARE)]
        row = verdict.to_json()
        assert row["error"] == "TranslatorError: broken on purpose"
        assert "Traceback (most recent call last)" in row["traceback"]
        assert "refusing_the_share" in row["traceback"]
        with pytest.raises(RuntimeError, match=SHARE):
            tuple(runner.results)

    def test_a_base_that_does_not_translate_is_a_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The state-of-health probe translates, its base block:battery_system raises: ✖ in sys and a failure naming the base."""
        original = Translator.translate

        def refusing_the_base(self: Translator, request: Request, applied: Any) -> Any:
            battery = request.house_document.get("battery")
            if battery is not None and battery.get("state_of_health_in_percent") is None:
                raise TranslatorError("the base is broken on purpose")
            return original(self, request, applied)

        monkeypatch.setattr(Translator, "translate", refusing_the_base)
        report = VerificationRunner().run(_probes(SHARE))
        verdict = report.verdicts[0]

        assert verdict.tested.finished
        assert verdict.cells[Stage.SYSTEM] is CellState.FAILED
        ((code, probe, message),) = [(issue.code, issue.probe, issue.message) for issue in report.failures()]
        assert (code, probe) == (IssueCode.BASE_NOT_TRANSLATED, SHARE)
        assert "block:battery_system" in message and "the base is broken on purpose" in message

    def test_an_option_added_to_an_empty_options_block_leaves_the_measure_in_place(
        self, runner: VerificationRunner
    ) -> None:
        """The disappearing ``options: {}`` is structure: the measure is not reported removed; the option is read."""
        verdict = _verdict(_run(runner, BATTERY_CAPACITY), BATTERY_CAPACITY)
        option = "package.measures[id=battery_system].options.capacity_in_kwh"

        assert [change.path for change in verdict.stage_one] == ["package.measures[id=battery_system].options", option]
        assert [(line.line, line.removed) for line in verdict.stage_two] == [(option, False)]
        assert verdict.stage_two[0].status == "used"
        assert verdict.cells[Stage.MAPPING] is CellState.AS_EXPECTED

    def test_a_probe_that_changes_two_things_fails_stage_one(self) -> None:
        """A probe generator that slips a second change in is caught by the request diff."""
        broken = Probe(
            name="field:building_config.general.construction_year=2100",
            kind=ProbeKind.FIELD,
            inventory={"building_config.general.construction_year": 2100, "building_config.general.tabula_building_type": "TH"},
            subject="home_inventory.building_config.general.construction_year",
            value=2100,
        )
        report = VerificationRunner().run([broken])
        verdict = report.verdicts[0]

        assert verdict.stray == ("home_inventory.building_config.general.tabula_building_type",)
        assert verdict.cells[Stage.REQUEST] is CellState.FAILED
        assert [issue.code for issue in report.failures()] == ["request_diff"]

    def test_a_probe_identical_to_its_base_fails_stage_one_and_stops_there(self) -> None:
        """The material probe as it was until hisim-8mjc: the mockup's row, which its measure probe already sends.

        It replaces the set's material probe by name, so no sibling sends another material either.
        """
        real = next(
            probe for probe in ProbeSet.build() if probe.name.startswith("option:external_insulation.material=")
        )
        material = dataclasses.replace(
            real, measures=[ProbeSet.package("external_insulation")], value=ProbeSet.material()
        )
        report = VerificationRunner().run([material])
        verdict = report.verdicts[0]

        assert verdict.stage_one == ()
        assert verdict.cells[Stage.REQUEST] is CellState.FAILED
        assert verdict.cells[Stage.MAPPING] is CellState.NOT_RUN
        assert verdict.cells[Stage.SYSTEM] is CellState.NOT_RUN
        assert [issue.code for issue in report.failures()] == ["request_diff"]

    def test_a_material_probe_changes_the_material_and_the_elements_u_value(self, runner: VerificationRunner) -> None:
        """hisim-8mjc: a second real row, so stage 1 is the material alone and stage 3 the facade U-value."""
        material = next(
            probe for probe in ProbeSet.build() if probe.name.startswith("option:external_insulation.material=")
        )
        report = runner.run([material])
        verdict = report.verdicts[0]
        option = "package.measures[id=external_insulation].options.material"

        assert verdict.stage_one and all(RequestLeaves.is_under(change.path, option) for change in verdict.stage_one)
        assert verdict.stray == ()
        assert all(verdict.cells[stage] is CellState.AS_EXPECTED for stage in Stage)
        u_value = next(
            change for change in verdict.stage_three
            if change.path == "Building.config.facade_u_value_in_watt_per_m2_per_kelvin"
        )
        assert u_value.after > u_value.before  # wood fibre conducts more than EPS
        assert not report.failures()


@pytest.mark.base
class TestRefusals:
    """A probe the request schema refuses is broken; one a semantic check refuses is refused on purpose."""

    def test_a_subset_of_one_refused_pair_is_verified(self, runner: VerificationRunner) -> None:
        """A SCOP beside a gas boiler is refused, and its field has no entry in the subset; the run gives a verdict all the same."""
        name = "pair:already_performed_measures.heating_system.scop_en14825_w35=2.5,type_of_system=conventional_gas_heating"
        [pair] = [probe for probe in ProbeSet.build() if probe.name == name]
        report = runner.run([pair])

        assert [verdict.probe.name for verdict in report.verdicts] == [pair.name]
        assert report.verdicts[0].tested.refusal is not None

    def test_a_probe_the_schema_refuses_is_a_failure_naming_the_schema_error(self) -> None:
        """A construction year that is not a number: ✖ and probe_refused_by_schema, with the code and the path."""
        broken = Probe(
            name="field:building_config.general.construction_year=not-a-year",
            kind=ProbeKind.FIELD,
            inventory={"building_config.general.construction_year": "not-a-year"},
            subject="home_inventory.building_config.general.construction_year",
            value="not-a-year",
        )
        report = VerificationRunner().run([broken])
        verdict = report.verdicts[0]

        assert verdict.tested.refusal is not None and verdict.tested.refusal.structural
        assert verdict.cells[Stage.MAPPING] is CellState.FAILED
        assert verdict.cells[Stage.SYSTEM] is CellState.FAILED
        ((code, probe, message),) = [(issue.code, issue.probe, issue.message) for issue in report.failures()]
        assert (code, probe) == (IssueCode.PROBE_REFUSED_BY_SCHEMA, broken.name)
        assert "type.invalid at home_inventory.building_config.general.construction_year" in message
        assert verdict.to_json()["refused"]["by"] == "schema"

    def test_a_probe_a_semantic_check_refuses_is_drawn_half_with_its_code(self, runner: VerificationRunner) -> None:
        """ES has no TABULA typology: ◐ in map with location.country.unsupported, not run in sys, no failure."""
        report = _run(runner, SPAIN)
        verdict = _verdict(report, SPAIN)

        assert verdict.tested.refusal is not None and not verdict.tested.refusal.structural
        assert verdict.cells[Stage.MAPPING] is CellState.AS_LISTED
        assert "location.country.unsupported" in verdict.remarks[Stage.MAPPING]
        assert verdict.cells[Stage.SYSTEM] is CellState.NOT_RUN
        assert not report.failures()
        assert verdict.to_json()["refused"]["by"] == "semantic_check"

    def test_a_refused_value_reaches_the_announcements_with_its_problems(
        self, runner: VerificationRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The verifier aggregates a refusal as the capability run does, so ES is announced ``unsupported`` (measure-capabilities 0.6.0)."""
        seen: List[ProbeResult] = []
        original = Announcements.__init__

        def recording(self: Announcements, results: Sequence[ProbeResult]) -> None:
            seen.extend(results)
            original(self, results)

        monkeypatch.setattr(Announcements, "__init__", recording)
        _run(runner, "anchor", SPAIN)
        [spain] = [result for result in seen if result.probe.name == SPAIN]
        anchor = ProbeSet.anchor()

        assert spain.refusals == ProbeRunner().run(_probes(SPAIN))[0].refusals
        assert Announcements(seen).field("home_inventory.location.country_code", "ES", anchor) == Announced("unsupported")
        assert Announcements(seen).field("home_inventory.location.country_code", "IE", anchor) != Announced("unsupported")

    def test_a_translated_leaf_announced_unsupported_is_a_failure(
        self, runner: VerificationRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The document says the validation refuses the leaf, yet the request translated: every line is below that announcement."""
        monkeypatch.setattr(Announcements, "field", lambda self, path, value, document: Announced("unsupported"))
        report = _run(runner, COMBI)
        (line,) = _verdict(report, COMBI).stage_two

        assert (line.status, line.announced, line.below_announcement) == ("approximated", "unsupported", True)
        assert [(issue.code, issue.probe) for issue in report.failures()] == [(IssueCode.STATUS_BELOW_ANNOUNCED, COMBI)]


@pytest.mark.base
class TestConditionalStatuses:
    """A pair is held to the status its condition announces; a single change to the unconditional one."""

    def test_a_pair_is_held_to_its_condition(self, runner: VerificationRunner) -> None:
        """The emitter is used on its own and announced not_implemented_yet beside electric heating: ◐, no failure."""
        report = _run(runner, EMITTER, EMITTER_ON_ELECTRIC_HEATING)
        verdict = _verdict(report, EMITTER_ON_ELECTRIC_HEATING)
        line = next(line for line in verdict.stage_two if line.path == EMITTER_PATH)

        assert (line.status, line.announced) == ("not_implemented_yet", "not_implemented_yet")
        (condition,) = line.conditions
        assert condition["when"] == [{"path": GENERATOR_PATH, "in": ["electric_heating"]}]
        assert not line.below_announcement
        assert verdict.cells[Stage.MAPPING] is CellState.AS_LISTED
        assert f"where {GENERATOR_PATH}" in verdict.remarks[Stage.MAPPING]
        assert not report.failures()
        assert not report.findings()
        row = next(row for row in verdict.to_json()["stage2"] if row["path"] == line.path)
        assert row["conditions"] == [dict(condition)]

    def test_the_single_change_is_held_to_the_unconditional_status(self, runner: VerificationRunner) -> None:
        """The same leaf in a request with a boiler: no condition holds, used is announced."""
        verdict = _verdict(_run(runner, EMITTER), EMITTER)
        (line,) = verdict.stage_two

        assert (line.status, line.announced, line.conditions) == ("used", "used", ())

    def test_a_condition_better_than_the_unconditional_status_is_held_to_the_condition(
        self, runner: VerificationRunner
    ) -> None:
        """A hot-water heat pump is not_implemented_yet on a boiler, approximated on a heat pump: ◐, no failure."""
        name = "pair:dhw_heat_pump_on_heat_pump"
        report = _run(runner, "field:already_performed_measures.hot_water_system.type_of_system=outdoor_air_heat_pump_water_heater", name)
        verdict = _verdict(report, name)
        line = next(line for line in verdict.stage_two if line.path == "home_inventory.already_performed_measures.hot_water_system.type_of_system")

        assert (line.status, line.announced) == ("approximated", "approximated")
        assert not line.below_announcement
        assert verdict.cells[Stage.MAPPING] is CellState.AS_LISTED
        assert not report.failures()

    def test_a_stated_flow_temperature_is_not_used_on_a_heat_pump_either(self, runner: VerificationRunner) -> None:
        """The heat pump is rated at its emitters' design-day supply, so the building's stated design flow is listed."""
        name = "pair:flow_temperature_on_heat_pump"
        path = "home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius"
        report = _run(runner, "field:already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius=20", name)
        line = next(line for line in _verdict(report, name).stage_two if line.path == path)

        assert (line.status, line.announced) == ("not_implemented_yet", "not_implemented_yet")
        assert not report.failures()

    def test_without_its_condition_the_same_pair_fails(
        self, runner: VerificationRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A document that announced no conditions holds the pair to the unconditional status, and it fails."""
        monkeypatch.setattr(Conditions, "attach", lambda measures, fields, results: None)
        report = _run(runner, EMITTER, EMITTER_ON_ELECTRIC_HEATING)

        assert _verdict(report, EMITTER_ON_ELECTRIC_HEATING).cells[Stage.MAPPING] is CellState.FAILED
        assert [(issue.code, issue.probe) for issue in report.failures()] == [
            ("status_below_announced", EMITTER_ON_ELECTRIC_HEATING)
        ]

    def test_a_pair_worse_than_its_condition_fails(
        self, runner: VerificationRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A condition that promised more than the combination reports is a failure naming the condition."""
        promise = {"when": [{"path": GENERATOR_PATH, "in": ["electric_heating"]}],
                   "status": "approximated", "note": "a promise the pair does not keep"}
        monkeypatch.setattr(
            Announcements, "field", lambda self, path, value, document: Announced("approximated", (promise,))
        )
        report = _run(runner, EMITTER_ON_ELECTRIC_HEATING)
        verdict = _verdict(report, EMITTER_ON_ELECTRIC_HEATING)

        assert verdict.cells[Stage.MAPPING] is CellState.FAILED
        assert f"announces approximated (where {GENERATOR_PATH}" in verdict.remarks[Stage.MAPPING]
        assert IssueCode.STATUS_BELOW_ANNOUNCED in [issue.code for issue in report.failures()]

    def test_a_single_change_below_the_announced_status_still_fails(
        self, runner: VerificationRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The panes are not_implemented_yet; announced as used, their field probe is ✖ and a failure, not a finding."""
        monkeypatch.setattr(Announcements, "field", lambda self, path, value, document: Announced("used"))
        report = _run(runner, PANES)
        verdict = _verdict(report, PANES)

        assert verdict.cells[Stage.MAPPING] is CellState.FAILED
        assert [(issue.code, issue.probe) for issue in report.failures()] == [("status_below_announced", PANES)]
        assert not report.findings()

    def test_a_single_change_approximated_where_used_is_announced_fails(
        self, runner: VerificationRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Owner rule of 2026-09-26: approximated under an announced used is below it, as defaulted would be."""
        monkeypatch.setattr(Announcements, "field", lambda self, path, value, document: Announced("used"))
        report = _run(runner, COMBI)
        verdict = _verdict(report, COMBI)
        (line,) = verdict.stage_two

        assert (line.status, line.announced) == ("approximated", "used")
        assert line.below_announcement
        assert verdict.cells[Stage.MAPPING] is CellState.FAILED
        assert [(issue.code, issue.probe) for issue in report.failures()] == [
            (IssueCode.STATUS_BELOW_ANNOUNCED, COMBI)
        ]

    def test_approximated_as_announced_is_listed_not_failed(self, runner: VerificationRunner) -> None:
        """The same probe against the document's own announcement, approximated: ◐ and no failure."""
        report = _run(runner, COMBI)
        verdict = _verdict(report, COMBI)

        assert (verdict.stage_two[0].status, verdict.stage_two[0].announced) == ("approximated", "approximated")
        assert verdict.cells[Stage.MAPPING] is CellState.AS_LISTED
        assert not report.failures()


@pytest.mark.base
class TestCompleteness:
    """Every settable leaf and value of the two contracts has a probe that changes it."""

    def test_a_probed_value_is_covered_and_its_other_value_is_named(self) -> None:
        """Checked against the resolved inventory document and the catalogue, never against the probe tables."""
        gaps = Completeness.missing(ProbeBases.build(_probes(PANES)))
        panes = "home_inventory.already_performed_measures.windows.glazing_panes"

        assert MissingProbe(panes, "1") in gaps
        assert MissingProbe(panes, "3") not in gaps
        assert MissingProbe("package.measures[id=external_insulation]", "on") in gaps

    def test_a_subset_does_not_check_completeness_by_default(self, runner: VerificationRunner) -> None:
        """A handful of probes is incomplete on purpose."""
        report = _run(runner, PANES)

        assert not report.completeness_checked
        assert not report.missing

    def test_the_whole_set_leaves_no_settable_leaf_unprobed(self) -> None:
        """hisim-qzyv: every leaf of the inventory, every occurrence key and option and the catalogue has a probe that changes it."""
        assert not Completeness.missing(ProbeBases.build())

    def test_every_field_probe_changes_exactly_its_own_leaf(self) -> None:
        """Its base is its prelude, or a sibling where the prelude already carries the value: one change either way.

        A leaf of an occurrence its base states as ``{}`` also shows the ``{}`` it fills, which is structure, as the
        empty ``options`` block of a measure is: that change is the occurrence's own path, from ``{}`` to absent. A
        probe that replaces a whole occurrence (``windows=<null>``) shows the leaves it removes, all under its subject.
        """
        for probe in ProbeBases.build():
            if probe.probe.kind is not ProbeKind.FIELD:
                continue
            subject = str(probe.probe.subject)
            changes = [
                change.path for change in probe.stage_one
                if not (change.before == {} and change.after is ABSENT and RequestLeaves.is_under(subject, change.path))
            ]
            assert subject in changes and all(RequestLeaves.is_under(path, subject) for path in changes), probe.name

    def test_an_applicant_and_a_cost_leaf_are_measured_from_their_preludes(self) -> None:
        """The applicant needs no prelude; a cost bound needs the priced measure with a band that stays valid."""
        role, cost = ProbeBases.build(
            _probes("field:applicant.role=tenant", "field:package.measures[id=external_insulation].cost.max_in_euro_per_m2=0")
        )

        assert role.base_name == "anchor"
        assert role.category == "applicant"
        (change,) = cost.stage_one
        assert (change.path, change.before, change.after) == (
            "package.measures[id=external_insulation].cost.max_in_euro_per_m2", 70, 0
        )
        assert cost.category == "measure:external_insulation"


@pytest.mark.base
class TestTheReport:
    """report.json, index.html and one page per probe, and the exit code."""

    def test_the_files_are_written_and_say_the_same(self, runner: VerificationRunner, tmp_path: Path) -> None:
        """The pages are rendered from the JSON, so they cannot disagree."""
        document = ReportWriter.write(_run(runner, "anchor", THICKNESS, PANES), tmp_path)
        written: Dict[str, Any] = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
        index = (tmp_path / "index.html").read_text(encoding="utf-8")

        assert written == document
        assert written["summary"]["probes"] == 3
        for probe in written["probes"]:
            page = tmp_path / probe["page"]
            assert page.is_file()
            assert ":" not in page.name
            assert probe["page"] in index
            assert probe["stage4"] == "not run (tier 2)"
        thickness = next(probe for probe in written["probes"] if probe["name"] == THICKNESS)
        assert "facade_u_value_in_watt_per_m2_per_kelvin" in (tmp_path / thickness["page"]).read_text(encoding="utf-8")
        assert "◐" in index

    def test_two_runs_write_the_same_bytes(self, runner: VerificationRunner, tmp_path: Path) -> None:
        """No clock in any file, so a report is a function of the commit."""
        ReportWriter.write(_run(runner, PANES), tmp_path / "one")
        ReportWriter.write(_run(runner, PANES), tmp_path / "two")

        assert (tmp_path / "one" / "report.json").read_bytes() == (tmp_path / "two" / "report.json").read_bytes()
        assert (tmp_path / "one" / "index.html").read_bytes() == (tmp_path / "two" / "index.html").read_bytes()

    def test_an_absent_side_is_a_missing_key(self, runner: VerificationRunner) -> None:
        """So a consumer tells an absent leaf from a null one."""
        verdict = _verdict(_run(runner, THICKNESS), THICKNESS)

        assert verdict.stage_one[0].before is ABSENT
        assert "before" not in verdict.stage_one[0].to_json()

    def test_findings_alone_never_fail_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A no-effect finding and a pair held to its condition, no failure: exit 0, the finding in the report."""
        original_write = translate_module._TranslationState.write  # pylint: disable=protected-access

        def ignoring_the_rating(self: Any, component: str, field_name: str, *arguments: Any, **keywords: Any) -> bool:
            if field_name == Targets.STANDARDIZED_SCOP_W35:
                return True
            return bool(original_write(self, component, field_name, *arguments, **keywords))

        monkeypatch.setattr(
            translate_module._TranslationState, "write", ignoring_the_rating  # pylint: disable=protected-access
        )
        original_run = VerificationRunner.run

        def a_subset(self: VerificationRunner, probes: Any = None, completeness: Any = None) -> VerificationReport:
            del probes, completeness
            return original_run(self, _probes(RATING, EMITTER, EMITTER_ON_ELECTRIC_HEATING), completeness=False)

        monkeypatch.setattr(VerificationRunner, "run", a_subset)

        assert verify(tmp_path) is VerifyExitCode.PASSED
        written = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
        assert written["failures"] == []
        assert [finding["code"] for finding in written["findings"]] == ["no_effect"]
        assert all(not IssueCode(finding["code"]).is_failure for finding in written["findings"])

    def test_the_run_logs_under_the_report_and_restores_the_logger(self, tmp_path: Path) -> None:
        """hisim.log writes to ../logs of the working directory unless set up; verify points it at DIR/logs."""
        before = (log.logger.logging_path, log.logger.before_result_dir_created)
        with hisim_log_in(tmp_path / LOG_DIRECTORY):
            log.information("written by the path-verification test")
            assert log.logger.logging_path == str(tmp_path / LOG_DIRECTORY)
        assert (log.logger.logging_path, log.logger.before_result_dir_created) == before
        assert "written by the path-verification test" in (
            tmp_path / LOG_DIRECTORY / "hisim_simulation.log"
        ).read_text(encoding="utf-8")

    def test_the_report_types_refuse_impossible_states(self) -> None:
        """Artefacts are one of refused, raised or translated; gaps are listed only when completeness was checked."""
        refusal = Refusal(problems=(), structural=False)
        with pytest.raises(ValueError):
            Artefacts(request_hash="x", refusal=refusal, error="E: both")
        with pytest.raises(ValueError):
            Artefacts(request_hash="x", refusal=refusal, report={})
        with pytest.raises(ValueError):
            Artefacts(request_hash="x")
        with pytest.raises(ValueError):
            VerificationReport(
                verdicts=(), missing=(MissingProbe("home_inventory.x", "any value"),), completeness_checked=False,
                translations=0, lookups=0,
            )

    def test_verify_exits_four_on_a_failure_and_zero_without(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """The command's exit code is the report's verdict; findings never fail it."""
        original = VerificationRunner.run
        chosen = {"probes": _probes(PANES)}

        def a_subset(self: VerificationRunner, probes: Any = None, completeness: Any = None) -> VerificationReport:
            del probes, completeness
            return original(self, chosen["probes"], completeness=False)

        monkeypatch.setattr(VerificationRunner, "run", a_subset)
        assert verify(tmp_path / "passing") is VerifyExitCode.PASSED

        chosen["probes"] = [
            Probe(name="broken", kind=ProbeKind.FIELD, subject="home_inventory.building_config.general.construction_year",
                  inventory={"building_config.general.construction_year": 2100, "building_config.general.tabula_building_type": "TH"})
        ]
        assert verify(tmp_path / "failing") is VerifyExitCode.FAILED
        assert (tmp_path / "failing" / "index.html").is_file()

        chosen["probes"] = _probes(EMITTER, EMITTER_ON_ELECTRIC_HEATING)
        assert verify(tmp_path / "conditional") is VerifyExitCode.PASSED
        written = json.loads((tmp_path / "conditional" / "report.json").read_text(encoding="utf-8"))
        assert written["failures"] == [] and written["findings"] == []
        pages = "".join(
            page.read_text(encoding="utf-8") for page in (tmp_path / "conditional").rglob("*.html")
        )
        assert f"(where {GENERATOR_PATH} = &quot;electric_heating&quot;)" in pages


@pytest.mark.renovisor_probes
class TestTheWholeProbeSet:
    """The renovisor-probes job runs the whole set once, for both the document and the path report."""

    def test_the_whole_probe_set_verifies_without_failure(self, verification_report: VerificationReport) -> None:
        """Every probe path holds on the shared pass; the report and its log are on disk as the CI artifact."""
        written = json.loads((REPORT_DIRECTORY / ReportWriter.JSON_FILE).read_text(encoding="utf-8"))

        assert len(verification_report.verdicts) == len(ProbeSet.build())
        assert verification_report.completeness_checked
        assert written["failures"] == []
        assert verification_report.failures() == ()
        assert (REPORT_DIRECTORY / LOG_DIRECTORY / "hisim_simulation.log").is_file()
