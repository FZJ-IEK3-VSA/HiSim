"""Tests for the rules of a test session about LoadProfileGenerator households (tests/lpg_session.py), which are in force here too."""

import json
import pathlib
import re
import types
from typing import Any, List, Optional

import pytest

from hisim.components.lpg_household import LpgHouseholdConfig
from hisim.loadtypes import LpgSourceKind
from hisim.lpg.service import LpgServiceClient, LpgServiceError, PylpgServiceSource, ServiceJob
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.step import FailedRequest
from hisim.simulationparameters import SimulationParameters
from scripts.ci_lpg_profile_cap import ProfileCap
from tests import test_lpg_local_smoke
from tests.lpg.test_calcspec import chr01_calcspec
from tests.lpg_session import LocalComputationRefusedError, LpgSession

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Sessions:
    """Sessions of the plugin beside the one that runs these tests."""

    @staticmethod
    def with_options(key_required: bool = False, counts_out: Optional[pathlib.Path] = None) -> LpgSession:
        """Return a session as pytest builds it from the options."""
        options = {"--lpg-key-required": key_required, "--lpg-counts-out": str(counts_out) if counts_out else None}
        return LpgSession(types.SimpleNamespace(getoption=options.__getitem__))  # type: ignore[arg-type]  # all a session reads

    @staticmethod
    def test(nodeid: str, *markers: str) -> Any:
        """Return a stand-in of a collected test with markers."""
        return types.SimpleNamespace(nodeid=nodeid, get_closest_marker=lambda name: name if name in markers else None)


def test_the_sessions_households_come_from_the_service() -> None:
    """Catches the switch to the service lost: a run of a test that names no source would compute its household on the runner."""
    parameters = SimulationParameters.one_day_only(year=2021)

    assert parameters.lpg_source is LpgSourceKind.PYLPG_SERVICE
    assert isinstance(LpgProfileStore.source_for(parameters), PylpgServiceSource)
    assert LpgSession.SHIPPED_DEFAULT_SOURCE is LpgSourceKind.LOCAL_PYLPG, "a plain run needs no key"


def test_a_local_computation_is_refused_with_the_test_and_the_household(tmp_path: pathlib.Path) -> None:
    """Catches a test that computes a household on the runner, by naming the local source, without anybody noticing."""
    parameters = SimulationParameters.one_day_only(year=2021)
    parameters.lpg_source = LpgSourceKind.LOCAL_PYLPG
    parameters.cache_directories = [str(tmp_path)]

    [answer] = PreparedDiskCache.resolve(LpgHouseholdConfig.PREPARATION_STEPS[0], [chr01_calcspec(1)], parameters)

    assert isinstance(answer, FailedRequest) and isinstance(answer.error, LocalComputationRefusedError), "the preparation phase stops the run with it"
    assert re.search(r"test_lpg_session.py::test_a_local_computation.* would compute CHR01 Couple both at Work \(seed 1\)", answer.message)
    assert not list(tmp_path.rglob("*.jsonl")), "nothing was computed, so nothing is counted"


def test_without_a_key_a_test_is_skipped_unless_one_is_required(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Catches a fork's pull request failing for want of a key, or CI passing with every test on real households skipped."""
    monkeypatch.delenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, raising=False)
    client = LpgServiceClient(SimulationParameters.DEFAULT_LPG_SERVICE_ADDRESS)
    running_session = request.config.pluginmanager.get_plugin(LpgSession.PLUGIN_NAME)

    for key_required, expected in ((False, pytest.skip.Exception), (True, LpgServiceError)):
        monkeypatch.setattr(running_session, "key_required", key_required)
        with pytest.raises(expected, match="RENOVISOR_LPG_KEY"):  # type: ignore[call-overload]  # Skipped is a BaseException
            client.key()


def test_what_was_computed_is_counted_with_the_tests_name(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a household the cap job cannot attribute, a cached one counted, or a stand-in's taken for the service's."""
    session = Sessions.with_options(counts_out=tmp_path)

    def submitted(source: PylpgServiceSource, version: str, calcspec: Any, end: float) -> ServiceJob:
        """Answer 202 for the odd seeds and 200 for the even ones."""
        del version, end
        if calcspec.random_seed % 2:
            source.newly_computed.append(calcspec)
        return ServiceJob(calcspec, {})

    monkeypatch.setattr(PylpgServiceSource, "submitted", submitted)
    monkeypatch.setattr(LocalPylpgSource, "result_folder_of", lambda *_arguments: "folder")
    session.install(monkeypatch)
    protocol = session.pytest_runtest_protocol(Sessions.test("tests/test_x.py::test_y", LpgSession.LOCAL_MARKER))
    next(protocol)
    for address in (SimulationParameters.DEFAULT_LPG_SERVICE_ADDRESS, "https://pylpg.invalid/renoapi", "unix:///backend.sock"):
        source = PylpgServiceSource(LpgServiceClient(address))
        for seed in (1, 2):
            source.submitted("version", chr01_calcspec(seed), end=0.0)
    assert LocalPylpgSource(1).result_folder_of(1, chr01_calcspec(3), "cache") == "folder"

    assert not list(tmp_path.iterdir()), "HiSim's write guard refuses the file while a calculation runs, so it is written after the test"
    assert not list(protocol), "pytest runs the hook to its end when the test has ended"
    assert session.current_test is None
    written = list(tmp_path.glob("*.jsonl"))
    assert len(written) == 1, "the hook writes the test's households when it has ended"
    text = written[0].read_text(encoding="utf-8")
    session.write_counts()
    assert written[0].read_text(encoding="utf-8") == text, "a household is written once"
    lines = [json.loads(line) for line in text.splitlines()]
    assert [(line["calcspec"]["random_seed"], line["source"], line["test"]) for line in lines] == [
        (1, "PYLPG_SERVICE", "tests/test_x.py::test_y"),
        (3, "LOCAL_PYLPG", "tests/test_x.py::test_y"),
    ]


def test_exactly_one_test_computes_a_household_locally(request: pytest.FixtureRequest) -> None:
    """Catches a second test with the marker, or a smoke test renamed without the cap script, which then stops every run."""
    smoke = test_lpg_local_smoke.test_the_local_load_profile_generator_computes_one_household
    assert [mark.name for mark in smoke.pytestmark] == [LpgSession.LOCAL_MARKER]  # type: ignore[attr-defined]  # set by the decorator
    assert ProfileCap.LOCAL_TEST == f"tests/{pathlib.Path(test_lpg_local_smoke.__file__).name}::{smoke.__name__}"
    assert request.config.pluginmanager.has_plugin(LpgSession.PLUGIN_NAME)

    tests: List[Any] = [Sessions.test("a", LpgSession.LOCAL_MARKER), Sessions.test("b", "base")]
    LpgSession.check_one_local_test(tests)
    with pytest.raises(pytest.UsageError, match="2 tests carry the marker local_lpg.*: a, c"):
        LpgSession.check_one_local_test([*tests, Sessions.test("c", LpgSession.LOCAL_MARKER)])
