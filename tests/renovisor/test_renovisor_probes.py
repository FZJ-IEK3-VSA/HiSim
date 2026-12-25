"""Single-process collection point for every RenoVisor test that reads the shared ``probe_build`` session fixture.

Pants runs one pytest process per test file. Gathering every ``@pytest.mark.renovisor_probes`` test class into this
single test module ensures the session-scoped ``probe_build`` fixture runs once per Pants invocation instead of once
per test file, while keeping the individual base unit-test modules (``test_capabilities.py``, ``test_map.py``,
``test_report.py``, ``test_request_bounds.py``, ``test_verify.py``) fast and cacheable on their own.
"""

import pytest

from hisim.renovisor.capabilities import CapabilityDocument
from tests.renovisor import probe_document_cases, probe_map_and_verify_cases, probe_numeric_and_condition_cases
from tests.renovisor.probe_document_cases import (
    TestANoteFollowsTheStatusItExplainsProbes,
    TestTheDocumentProbes,
    TestTheListIsHonestInBothDirectionsProbes,
    TestTheResultsSectionProbes,
    TestTheRunnerProbes,
    TestTheSchemaIsStrict,
)
from tests.renovisor.probe_map_and_verify_cases import (
    TestD35PublishedBounds,
    TestHiSimCommitCapabilityDocument,
    TestTheCommittedPageIsCurrent,
    TestTheResultPane,
    TestTheWholeProbeSet,
    TestWhatThePageShows,
)
from tests.renovisor.probe_numeric_and_condition_cases import (
    TestAnUnsupportedValueIsRefusedInEveryRequestProbes,
    TestEveryConditionHolds,
    TestNumericFieldsProbes,
    TestNumericOptionsProbes,
    TestTheVersionSixDocumentProbes,
)

__all__ = [
    "TestANoteFollowsTheStatusItExplainsProbes",
    "TestAnUnsupportedValueIsRefusedInEveryRequestProbes",
    "TestD35PublishedBounds",
    "TestEveryConditionHolds",
    "TestHiSimCommitCapabilityDocument",
    "TestNumericFieldsProbes",
    "TestNumericOptionsProbes",
    "TestTheCommittedPageIsCurrent",
    "TestTheDocumentProbes",
    "TestTheListIsHonestInBothDirectionsProbes",
    "TestTheResultPane",
    "TestTheResultsSectionProbes",
    "TestTheRunnerProbes",
    "TestTheSchemaIsStrict",
    "TestTheVersionSixDocumentProbes",
    "TestTheWholeProbeSet",
    "TestWhatThePageShows",
]


@pytest.fixture(scope="module", name="document")
def fixture_document(capability_document: CapabilityDocument) -> CapabilityDocument:
    """The session's capability document (``conftest.py``); every test in this module shares one probe run."""
    return capability_document


@pytest.fixture(scope="module", name="page")
def fixture_page(translation_map_page: str) -> str:
    """The session's translation-map render (``conftest.py``); every map test shares the same render."""
    return translation_map_page


@pytest.mark.base
def test_every_class_of_the_helper_modules_is_collected_here() -> None:
    """Catches a new test class that this module does not import: pytest does not look into the helper modules, so it would never run."""
    modules = (probe_document_cases, probe_map_and_verify_cases, probe_numeric_and_condition_cases)
    defined = {name for module in modules for name, value in vars(module).items() if name.startswith("Test") and getattr(value, "__module__", "") == module.__name__}
    assert defined == set(__all__)
