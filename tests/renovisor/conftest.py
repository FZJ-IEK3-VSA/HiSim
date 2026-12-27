"""The RenoVisor builds every test module reads, made once per test session, and the CI job of the tests that read them.

One ``VerificationRunner`` pass over the whole probe set translates it once through one
``ArtefactCache`` (about 250 s measured in one process): the tier-1 path-verification
report, the capability document assembled from the same retained probe results, and the
translation map rendered from that document all come from that single pass. The tests that read
them share :func:`fixture_verification_report`, :func:`fixture_capability_document` and
:func:`fixture_translation_map_page`. A test that needs a build under a patch makes its own.

**The marker.** Every test that reads one of these fixtures, directly or through another
fixture, carries the marker ``renovisor_probes`` and not ``base``. The ``renovisor-probes`` job of
``tests.yml`` runs them in one process, so the probe set is translated once per CI run; in the
``base`` job each of its four xdist workers that picked up one of these modules built it again.
:class:`ProbeTier` checks the marking at collection time in every run.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, FrozenSet, Iterable, Iterator, List

import pytest

from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
from hisim.renovisor.capabilities import CapabilityDocument
from hisim.renovisor.map import TranslationMap
from hisim.renovisor.tabula import ArchetypeEnvelope
from hisim.renovisor.verify import LOG_DIRECTORY, hisim_log_in
from hisim.renovisor.verify.render import ReportWriter
from hisim.renovisor.verify.runner import ArtefactCache, VerificationReport, VerificationRunner
from hisim.renovisor.whitelist import Whitelist

#: Where the ``renovisor-probes`` CI job writes the tier-1 report artifact from its single probe pass.
REPORT_DIRECTORY = Path(__file__).resolve().parents[2] / "results" / "path-verification-report"


@dataclass(frozen=True)
class ProbeBuild:
    """The single probe pass the RenoVisor tests share.

    Args:
        verification_report: Tier 1 over the whole probe set.
        capability_document: The document assembled from the same retained probe results.
    """

    verification_report: VerificationReport
    capability_document: CapabilityDocument


@pytest.fixture(name="row_with_unclear_roof")
def fixture_row_with_unclear_roof(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Make the roof of the mockup's TABULA row unclear, and return the row's code.

    The rows TABULA itself leaves unclear are French, Hungarian and Serbian, and no request may name these countries. So the
    Irish row gets what they have: the roof type of an upper ceiling beside an estimated roof area.
    """
    code = "IE.N.SFH.05.Gen.ReEx.001.001"
    frame = TabulaBuildingDerivation.read_housing_reference_dataframe().copy()
    frame.loc[frame["Code_BuildingVariant"] == code, ["Code_RoofType", "A_Estim_Roof"]] = ["UC", 143.1]
    monkeypatch.setattr(TabulaBuildingDerivation, "_housing_reference_dataframe", frame)
    ArchetypeEnvelope._cached.cache_clear()  # pylint: disable=protected-access
    yield code
    ArchetypeEnvelope._cached.cache_clear()  # pylint: disable=protected-access


@pytest.fixture(name="collector_not_built_beside_oil")
def fixture_collector_not_built_beside_oil(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """List the solar collector as not implemented beside an oil boiler, and return the note.

    The committed list may name no such measure at a given time, and what the translator does with one is tested anyway.
    """
    note = "No collector beside an oil boiler."
    path = tmp_path / "not_implemented_yet.yaml"
    entry = (
        "\n- measure: solar_thermal_system\n"
        "  when: heating.type_of_system in [conventional_oil_heating, condensing_oil_heating]\n"
        f"  note: {note}\n  tracked: hisim-1\n"
    )
    path.write_text(Whitelist.PATH.read_text(encoding="utf-8") + entry, encoding="utf-8")
    monkeypatch.setattr(Whitelist, "PATH", path)
    return note


@pytest.fixture(scope="session", name="probe_build")
def fixture_probe_build() -> ProbeBuild:
    """Run the whole probe set once through one ``ArtefactCache`` for both the report and the document.

    The report is written before the document is assembled, so the CI artifact exists even when a
    translation error makes :meth:`VerificationRunner.results` raise during assembly. The logger is
    pointed at the report's ``logs/`` for the pass and restored afterwards.
    """
    runner = VerificationRunner(cache=ArtefactCache())
    with hisim_log_in(REPORT_DIRECTORY / LOG_DIRECTORY):
        report = runner.run()
    ReportWriter.write(report, REPORT_DIRECTORY)
    document = CapabilityDocument.from_results(runner.results, runner.whitelist)
    return ProbeBuild(verification_report=report, capability_document=document)


@pytest.fixture(scope="session", name="verification_report")
def fixture_verification_report(probe_build: ProbeBuild) -> VerificationReport:
    """Return the tier-1 verification report of the shared probe pass."""
    return probe_build.verification_report


@pytest.fixture(scope="session", name="capability_document")
def fixture_capability_document(probe_build: ProbeBuild) -> CapabilityDocument:
    """Return the capability document assembled from the shared probe pass."""
    return probe_build.capability_document


@pytest.fixture(scope="session", name="translation_map_page")
def fixture_translation_map_page(capability_document: CapabilityDocument) -> str:
    """Render the translation map once, from the shared capability document."""
    return TranslationMap.render(document=capability_document)


class ProbeTier:
    """Keeps the tests that read a probe-set build in the ``renovisor_probes`` job and the others out of it.

    A test reads a build when one of :attr:`FIXTURES` is among its fixtures, counted transitively
    (pytest's ``item.fixturenames``): the module fixture ``document`` of ``test_capabilities.py``
    and ``page`` of ``test_map.py`` read the session builds, so their tests count too.
    """

    #: The marker of the tests that read a build, and the CI job that runs them.
    MARKER: ClassVar[str] = "renovisor_probes"
    #: The marker such a test must not carry: its job runs on four workers and would build the document on each.
    FORBIDDEN: ClassVar[str] = "base"
    #: The session fixtures of this file that build the probe set, or render from such a build.
    FIXTURES: ClassVar[FrozenSet[str]] = frozenset(
        {"probe_build", "verification_report", "capability_document", "translation_map_page"}
    )

    @classmethod
    def reads_a_build(cls, item: pytest.Item) -> bool:
        """Whether a collected test uses one of :attr:`FIXTURES`, directly or through another fixture."""
        return bool(cls.FIXTURES & set(getattr(item, "fixturenames", ())))

    @classmethod
    def faults(cls, items: Iterable[pytest.Item]) -> List[str]:
        """One sentence per test whose markers do not match whether it reads a build.

        Example: a test that asks for ``capability_document`` and is marked ``base`` yields
        ``tests/renovisor/test_x.py::test_y reads a probe-set build but carries 'base'``.

        Args:
            items: The collected tests of the session.

        Returns:
            The faults, empty when every test is marked as it should be.
        """
        found: List[str] = []
        for item in items:
            names = {mark.name for mark in item.iter_markers()}
            if cls.reads_a_build(item):
                if cls.FORBIDDEN in names:
                    found.append(f"{item.nodeid} reads a probe-set build but carries '{cls.FORBIDDEN}'")
                if cls.MARKER not in names:
                    found.append(f"{item.nodeid} reads a probe-set build but lacks '{cls.MARKER}'")
            elif cls.MARKER in names:
                found.append(f"{item.nodeid} carries '{cls.MARKER}' but reads no probe-set build")
        return found

    @classmethod
    def check(cls, items: Iterable[pytest.Item]) -> None:
        """Stops the collection when a test is marked against what it reads.

        Raises:
            pytest.UsageError: When :meth:`faults` finds any, naming every one.
        """
        found = cls.faults(items)
        if found:
            raise pytest.UsageError(
                "A test that reads RenoVisor's capability document or translation map must carry "
                f"'{cls.MARKER}' instead of '{cls.FORBIDDEN}', and only such a test may carry it "
                "(tests/renovisor/conftest.py): " + "; ".join(found)
            )


def pytest_collection_modifyitems(items: List[pytest.Item]) -> None:
    """Checks the ``renovisor_probes`` marking of the whole session.

    It runs before pytest's own ``-m`` selection, so every shard sees every test and a wrongly
    marked one fails the collection in all of them, not only in the shard that would have run it.
    """
    ProbeTier.check(items)
