"""Shared ``renovisor_probes`` test cases for the translation map, verification report, commit provenance, and D35 bounds.

Collected via ``tests/renovisor/test_renovisor_probes.py`` so Pants runs the session-scoped
``probe_build`` fixture once instead of repeating it across five separate test files.
"""

import html
import json
import re
from pathlib import Path
from typing import Set

import pytest

from hisim.hisim_commit import HiSimCommit
from hisim.renovisor.capabilities import CapabilityDocument, ProbeSet
from hisim.renovisor.costs import CostField, CostSchema
from hisim.renovisor.kpis import KpiField, KpiSchema
from hisim.renovisor.map import MapPalette, ResultsPane, TranslationMap
from hisim.renovisor.request import CatalogueTable
from hisim.renovisor.verify import LOG_DIRECTORY
from hisim.renovisor.verify.render import ReportWriter
from hisim.renovisor.verify.runner import VerificationReport
from tests.renovisor.conftest import REPORT_DIRECTORY


@pytest.mark.renovisor_probes
class TestTheCommittedPageIsCurrent:
    """The freshness claim of decision V1."""

    def test_the_committed_file_is_what_the_generator_produces(self, page: str) -> None:
        """Regenerate it with ``python -m hisim.renovisor map`` when this fails."""
        committed = TranslationMap.PATH.read_text(encoding="utf-8")

        assert committed == page, (
            "roadmap/renovisor/translation_map.html is out of date; "
            "run `python -m hisim.renovisor map` and commit the result"
        )

    def test_writing_it_somewhere_else_leaves_the_committed_one_alone(
        self, tmp_path: Path, capability_document: CapabilityDocument
    ) -> None:
        """So that a reviewer can render it without dirtying the repository."""
        before = TranslationMap.PATH.read_text(encoding="utf-8")
        target = tmp_path / "map.html"

        assert TranslationMap.write(target, document=capability_document) == 0

        assert target.read_text(encoding="utf-8") == before


@pytest.mark.renovisor_probes
class TestWhatThePageShows:
    """One row per measure, one per inventory field, and the two kinds of omission apart."""

    def test_it_is_one_self_contained_html_file(self, page: str) -> None:
        """It travels as an attachment to a contract discussion and opens from a file system."""
        assert page.startswith("<!doctype html>")
        assert "<script src=" not in page
        assert "<link rel=" not in page

    def test_every_catalogue_measure_has_a_row(self, page: str) -> None:
        """A measure that fell out of the registry would fall off the page with it."""
        for measure_id in CatalogueTable.ids():
            assert f"<code>{measure_id}</code>" in page

    def test_the_header_counts_the_measures_by_status(self, page: str) -> None:
        """The tally the acceptance criterion names, printed where a reader sees it first."""
        assert re.search(r"measures: \d+ supported, \d+ approximated, \d+ not_implemented_yet", page)

    def test_the_legend_tells_a_substitution_apart_from_a_gap(self, page: str) -> None:
        """The review's D-E: the frontend hides one class and may offer the other."""
        assert "substituted" in page
        assert MapPalette.BY_STATUS["substituted"][2] in page
        assert MapPalette.BY_STATUS["not_implemented_yet"][2] in page

    def test_a_measure_with_no_model_is_marked_as_a_gap(self, page: str) -> None:
        """``window_shading`` has no Building parameter at all, so it is not a substitution."""
        row = page[page.index("<code>window_shading</code>"):][:400]
        assert "not_implemented_yet" in row

    def test_the_worked_example_traces_the_vendored_mockup(self, page: str) -> None:
        """One example, and the page shows all four of its stages."""
        assert "The request (the vendored mockup)" in page
        assert "The house after the package" in page
        assert "The mapping report" in page
        assert "renovisor_" in page

    def test_the_inventory_table_names_request_paths(self, page: str) -> None:
        """A reader looking for one field looks for its own path, not for a HiSim name."""
        assert "home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin" in page
        assert "home_inventory.occupancy_config.residents_count" in page

    def test_every_status_the_document_carries_has_a_colour_and_a_legend_word(
        self, capability_document: CapabilityDocument
    ) -> None:
        """A status word without a palette entry would be drawn grey and left out of the legend."""
        words: Set[str] = set()
        for entry in [*capability_document.body["fields"], *capability_document.body["measures"]]:
            nested = [entry, *entry.get("values", [])]
            for option in entry.get("options", []):
                nested.extend([option, *option.get("values", [])])
            for item in nested:
                words.add(str(item["status"]))
                words.update(str(condition["status"]) for condition in item.get("conditions", []))

        assert "unsupported" in words
        assert words <= set(MapPalette.BY_STATUS)


@pytest.mark.renovisor_probes
class TestTheResultPane:
    """What one finished calculation answers with, printed beside what it accepts."""

    def test_every_payload_field_has_a_row(self, page: str) -> None:
        """A field added to the payload without a row on the page is a failing build."""
        for kpi_field in KpiField:
            assert f"<code>kpis.{kpi_field.value}</code>" in page
        for cost_field in CostField:
            assert f"<code>costs.{cost_field.value}</code>" in page

    def test_a_field_nobody_computes_is_marked_absent_with_its_reason(self, page: str) -> None:
        """The honest answer to 'what will I get here' is printed where the field is."""
        row = page[page.index("<code>costs.grant_in_euro</code>"):][:1600]

        assert "absent" in row
        assert "economics_result.json" in row

    def test_the_provenances_borrow_the_page_own_colours(self, page: str) -> None:
        """One legend serves the page, so a provenance is coloured like the status it matches."""
        for provenance, key in ResultsPane.PALETTE_KEYS.items():
            assert key in MapPalette.BY_STATUS
            assert provenance in page

    def test_the_pane_prints_the_documents_own_section(self, page: str) -> None:
        """Nothing is recomputed here: the page prints what the capability document says."""
        assert "Result payload" in page
        for row in list(KpiSchema.rows()) + list(CostSchema.rows()):
            if row.source:
                assert html.escape(row.source) in page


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


@pytest.mark.renovisor_probes
class TestHiSimCommitCapabilityDocument:
    """Commit provenance on the assembled capability document when no commit source is available."""

    @pytest.fixture(autouse=True)
    def forget_the_git_answer(self):
        """Every case asks git afresh: the lookup is remembered per process, and this case moves it."""
        HiSimCommit.forget()
        yield
        HiSimCommit.forget()

    def test_the_capability_document_stays_valid_without_a_commit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capability_document: CapabilityDocument
    ) -> None:
        """A null commit must not make the document the frontend validates against invalid."""
        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        monkeypatch.delenv(HiSimCommit.COMMIT_VARIABLE, raising=False)
        assert HiSimCommit.of() is None
        document = CapabilityDocument.assemble(capability_document.results, capability_document.whitelist)
        document.validate()
        assert document.body["engine_version"].endswith("unknown")


@pytest.mark.renovisor_probes
class TestD35PublishedBounds:
    """Published D35 bounds in the assembled capability document."""

    def test_d35_bounds_are_published_in_the_capability_document(
        self, capability_document: CapabilityDocument
    ) -> None:
        """Every D35 narrowed/closed bound is published with exact minimum and maximum in the capability document."""
        fields = {entry["path"]: entry for entry in capability_document.body["fields"]}
        stage_zero = "home_inventory.already_performed_measures"
        expected_bounds = {
            "heating_system.scop_en14825_w35": (2.5, 10),
            "heating_system.scop_en14825_w55": (2.0, 10),
            "heating_system.power_in_watt": (2000, 40000),
            "heating_system.power_w35_in_watt": (1000, 40000),
            "heating_system.power_w55_in_watt": (1000, 40000),
            "heating_system.storage_volume_in_liter": (50, 1000),
            "battery_system.power_in_watt": (100, 100000),
            "battery_system.capacity_in_kwh": (0.2, 200),
            "battery_system.state_of_health_in_percent": (4, 100),
        }
        for name, expected in expected_bounds.items():
            entry = fields[f"{stage_zero}.{name}"]
            assert (entry["minimum"], entry["maximum"]) == expected, name
