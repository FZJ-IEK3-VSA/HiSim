"""Base tests for capability document determinism and shared verification cache equivalence."""

from pathlib import Path
from typing import Tuple

import pytest

from hisim.renovisor.capabilities import CapabilityDocument, Probe, ProbeKind, ProbeRunner
from hisim.renovisor.map import TranslationMap
from hisim.renovisor.verify.runner import ArtefactCache, VerificationRunner

pytestmark = pytest.mark.base

#: The fixed two-probe subset of the determinism and equivalence tests: two ordinary inventory probes,
#: built directly so the test does not depend on the full probe set's construction.
FIXED_PROBES: Tuple[Probe, ...] = (
    Probe(
        name="field:building_config.general.construction_year=1990",
        kind=ProbeKind.FIELD,
        inventory={"building_config.general.construction_year": 1990},
        subject="home_inventory.building_config.general.construction_year",
        value=1990,
    ),
    Probe(
        name="field:building_config.general.tabula_building_type=TH",
        kind=ProbeKind.FIELD,
        inventory={"building_config.general.tabula_building_type": "TH"},
        subject="home_inventory.building_config.general.tabula_building_type",
        value="TH",
    ),
)


class TestCapabilityDocumentCache:
    """Determinism and single-pass ``ArtefactCache`` equivalence on a fixed probe subset."""

    def test_a_fixed_probe_subset_serialises_identically_without_a_clock(self, tmp_path: Path) -> None:
        """The backend hashes the file for a strong, immutable ETag; a clock in it would break that (H18).

        Two independent runs of a fixed two-probe subset assemble and write the same JSON and render
        the same HTML, with no ``generated_at`` in either. This subset check is the accepted
        replacement for the session-wide second build (owner amendment 2026-12-19, Option C); no
        nightly double build exists because ``test_map.py`` pins full-set byte-identity against the
        committed translation map on every PR.
        """

        def build(tag: str) -> Tuple[Path, CapabilityDocument, str]:
            """Run the fixed probe subset and serialize both JSON and HTML."""
            runner = ProbeRunner()
            document = CapabilityDocument.assemble(runner.run(FIXED_PROBES), runner.whitelist)
            path = tmp_path / f"{tag}.json"
            assert document.write(path) == 0
            return path, document, TranslationMap.render(document=document)

        first_path, first_document, first_page = build("first")
        second_path, second_document, second_page = build("second")

        assert second_document is not first_document
        assert first_path.read_bytes() == second_path.read_bytes()
        assert first_page.encode("utf-8") == second_page.encode("utf-8")
        assert "generated_at" not in first_document.body["translator"]
        assert "generated_at" not in first_page
        assert first_path.read_text(encoding="utf-8").endswith("\n")

    def test_the_shared_verification_pass_assembles_the_standalone_document_byte_for_byte(
        self, tmp_path: Path
    ) -> None:
        """The capability document from the shared path-verification cache equals ``CapabilityDocument.build()``."""
        runner = VerificationRunner(cache=ArtefactCache())
        report = runner.run(FIXED_PROBES, completeness=False)
        assert not report.failures()
        shared = CapabilityDocument.from_results(runner.results, runner.whitelist)
        standalone = CapabilityDocument.build(probes=FIXED_PROBES)
        shared_path = tmp_path / "shared.json"
        standalone_path = tmp_path / "standalone.json"

        assert shared.write(shared_path) == 0
        assert standalone.write(standalone_path) == 0
        assert shared_path.read_bytes() == standalone_path.read_bytes()
