"""Tests for the pylpg service source (hisim/lpg/service.py) against a local stand-in; nothing here reaches the real service."""

import contextlib
import dataclasses
import http.client
import http.server
import io
import json
import os
import pathlib
import re
import socket
import socketserver
import ssl
import threading
import time
import traceback
import types
import urllib.parse
from typing import Any, ClassVar, Dict, List, Optional, Union, cast

import pytest
from pylpg import lpg_execution

from hisim import log
from hisim.components.lpg_household import LpgHouseholdConfig
from hisim.loadtypes import LpgSourceKind
from hisim.lpg import service as service_module
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgHouseholdResult
from hisim.lpg.result_files import LpgResultFileNames, LpgResultReader
from hisim.lpg.service import LpgServiceClient, LpgServiceError, PylpgServiceSource, ServiceAnswer, ServiceJob
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.step import FailedRequest
from hisim.simulationparameters import SimulationParameters
from scripts.compare_lpg_profiles import ProfileComparison
from tests.lpg.service_stand_in import Disturbance, PylpgServiceStandIn, ScriptedJob
from tests.lpg.test_calcspec import chr01_calcspec
from tests.lpg.test_result_files import SyntheticResultFolder
from tests.preparation.doubles import parameters_with_cache

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Batch:
    """Runs a batch through a source the way the store does, and shows what lies on disk."""

    @staticmethod
    def calcspecs(*seeds: int) -> List[LpgCalcSpec]:
        """Return CHR01 with each of the seeds."""
        return [chr01_calcspec(seed) for seed in seeds]

    @staticmethod
    def on_disk(cache_directory: pathlib.Path) -> List[str]:
        """Return the names of the folders the source works in that exist."""
        root = PylpgWorkspace.work_root(str(cache_directory))
        return sorted(path.name for path in root.iterdir()) if root.is_dir() else []

    @classmethod
    def answers(cls, source: PylpgServiceSource, cache_directory: pathlib.Path, *seeds: int) -> List[Union[LpgHouseholdResult, FailedRequest]]:
        """Read every household of a batch, checking that one folder is on disk at a time, and return the profiles and failures."""
        answers: List[Union[LpgHouseholdResult, FailedRequest]] = []
        with source.result_files_of(cls.calcspecs(*seeds), str(cache_directory)) as result_files:
            for files in result_files:
                assert len(cls.on_disk(cache_directory)) == 1
                answers.append(files if isinstance(files, FailedRequest) else LpgResultReader.household_result(files))
        assert not cls.on_disk(cache_directory)
        assert len(answers) == len(seeds)
        return answers

    @classmethod
    def read(cls, source: PylpgServiceSource, cache_directory: pathlib.Path, *seeds: int) -> List[LpgHouseholdResult]:
        """Return the profiles of a batch in which no household fails."""
        answers = cls.answers(source, cache_directory, *seeds)
        profiles = [answer for answer in answers if isinstance(answer, LpgHouseholdResult)]
        assert len(profiles) == len(answers), answers
        return profiles

    @classmethod
    def failure(cls, source: PylpgServiceSource, cache_directory: pathlib.Path, *seeds: int) -> FailedRequest:
        """Return the failure of a batch's first household, checking that it names the household and carries the source's own error."""
        failed = cls.answers(source, cache_directory, *seeds)[0]
        assert isinstance(failed, FailedRequest)
        assert isinstance(failed.error, LpgServiceError)
        assert failed.message == f"CHR01 Couple both at Work (seed {seeds[0]}): LpgServiceError: {failed.error}"
        return failed


@pytest.fixture(name="no_local_calculation", autouse=True)
def fixture_no_local_calculation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test in which a household is computed locally: the service source has no fallback."""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a household was computed locally")

    monkeypatch.setattr(LocalPylpgSource, "result_folder_of", refuse)


def test_new_jobs_are_all_submitted_before_the_first_wait_and_downloaded_one_after_the_other(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a household submitted only after the one before it ended, or two households on disk at once."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(polls_until_it_ends=2)}
    with service.install(monkeypatch) as source:
        profiles = Batch.read(source, tmp_path / "cache", 1, 2)

    assert service.submissions_and_polls() == ["submit", "submit", "ask 1", "ask 2", "ask 1", "manifest 1", "download 1", "manifest 2", "download 2"]
    assert [calcspec.random_seed for calcspec in source.newly_computed] == [1, 2]
    assert [profile.electricity_per_minute_in_kwh for profile in profiles] == [[0.25, 0.125]] * 2


def test_a_job_computed_before_is_downloaded_without_a_wait_and_not_counted_as_new(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a cached job counted as newly computed, or held back until the jobs behind it have ended."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(cached=True)}
    with service.install(monkeypatch) as source:
        assert len(Batch.read(source, tmp_path / "cache", 1, 2)) == 2

    assert service.submissions_and_polls() == ["submit", "submit", "manifest 1", "download 1", "ask 2", "manifest 2", "download 2"]
    assert [calcspec.random_seed for calcspec in source.newly_computed] == [2]


def test_a_batch_without_a_household_does_not_contact_the_service(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an empty batch refused because its households name no LoadProfileGenerator release."""
    service = PylpgServiceStandIn(tmp_path / "service")
    with service.install(monkeypatch) as source:
        assert not Batch.answers(source, tmp_path / "cache")
    assert not service.requests


def test_a_failed_job_is_its_households_answer_and_the_others_are_delivered(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a failure that costs another household its profile, a retry, or a reason that does not reach the message."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {
        1: ScriptedJob(error={"type": "simulation_error", "message": "DataIntegrityException: no affordance"}),
        2: ScriptedJob(polls_until_it_ends=4),
        3: ScriptedJob(error={"type": "infrastructure_error", "message": "the worker was lost"}),
        4: ScriptedJob(cached=True, error={"type": "simulation_error", "message": "as before"}),
        5: ScriptedJob(refused_with=400),
    }
    with service.install(monkeypatch) as source:
        answers = Batch.answers(source, tmp_path / "cache", 1, 2, 3, 4, 5, 6)

    assert [isinstance(answer, FailedRequest) for answer in answers] == [True, False, True, True, True, False]
    messages = [answer.message if isinstance(answer, FailedRequest) else "" for answer in answers]
    assert messages[0] == (
        "CHR01 Couple both at Work (seed 1): LpgServiceError: simulation_error: DataIntegrityException: no affordance "
        "(job job-1; the same request fails again)"
    )
    assert "(seed 3): LpgServiceError: infrastructure_error: the worker was lost (job job-3; a new run submits it again)" in messages[2]
    assert "(seed 4): LpgServiceError: simulation_error: as before" in messages[3]
    assert "(seed 5): LpgServiceError: POST /api/v1/pylpg/pylpg-20261221-1/simulations: the pylpg service answered 400" in messages[4]
    asked = service.submissions_and_polls()
    assert asked[:6] == ["submit"] * 6 and asked.count("submit") == 6
    assert asked.count("ask 2") == 4 and asked.count("ask 1") == 1


@pytest.mark.parametrize("job", [ScriptedJob(asking_answers=504), ScriptedJob(refused_with=504)])
def test_a_504_is_a_failed_job_and_is_not_asked_for_again(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, job: ScriptedJob) -> None:
    """Catches a retry after the service gave up on a job, at the submission or while waiting."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: job, 2: ScriptedJob(polls_until_it_ends=3)}
    with service.install(monkeypatch) as source:
        answers = Batch.answers(source, tmp_path / "cache", 1, 2)

    request = "GET /api/v1/pylpg/pylpg-20261221-1/simulations/job-1" if job.asking_answers else "POST /api/v1/pylpg/pylpg-20261221-1/simulations"
    detail = "job-1 waited 30 minutes for a worker" if job.asking_answers else "the calcspec of seed 1 is refused"
    assert isinstance(answers[0], FailedRequest)
    assert answers[0].message == (
        f"CHR01 Couple both at Work (seed 1): LpgServiceError: {request}: the pylpg service answered 504: "
        f'{{"title": "Gateway Timeout", "status": 504, "detail": "{detail}"}}'
    )
    assert isinstance(answers[1], LpgHouseholdResult)
    asked = service.submissions_and_polls()
    assert asked.count("submit") == (2 if job.asking_answers else 5) and asked.count("ask 1") == (4 if job.asking_answers else 0) and asked.count("ask 2") == 3


def test_a_job_that_does_not_end_in_time_fails_with_where_it_stands(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a run waiting for ever, or a timeout that does not say that no worker is there."""
    monkeypatch.setattr(PylpgServiceSource, "DEADLINE_IN_SECONDS", 0.2)
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(polls_until_it_ends=None)}
    with service.install(monkeypatch) as source:
        answers = Batch.answers(source, tmp_path / "cache", 1, 2)

    assert isinstance(answers[0], FailedRequest)
    assert "(seed 1): LpgServiceError: not ended after 0.2 s (status running, queue_position 3, workers_active 0; job job-1" in answers[0].message
    assert isinstance(answers[1], LpgHouseholdResult), "the second job ended in time"


@pytest.mark.parametrize("asking_takes_in_seconds", [0.15, 30.0])
def test_the_wait_for_a_batch_ends_in_time_also_within_a_round_of_questions(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, asking_takes_in_seconds: float
) -> None:
    """Catches the deadline looked at between two rounds only, or one slow answer waited for beyond it.

    A round over eight jobs of 0.15 s takes 1.2 s; the one answer of 30 s would hold a request for the 300 s it may take.
    """
    monkeypatch.setattr(PylpgServiceSource, "DEADLINE_IN_SECONDS", 0.5)
    service = PylpgServiceStandIn(tmp_path / "service")
    seeds = range(1, 9)
    service.jobs = {seed: ScriptedJob(polls_until_it_ends=None, asking_takes_in_seconds=asking_takes_in_seconds) for seed in seeds}
    with service.install(monkeypatch) as source:
        monkeypatch.setattr(http.server.ThreadingHTTPServer, "block_on_close", False)
        started = time.monotonic()
        answers = Batch.answers(source, tmp_path / "cache", *seeds)
        waited_in_seconds = time.monotonic() - started

    assert waited_in_seconds < 1.0
    assert all(isinstance(answer, FailedRequest) and "not ended after 0.5 s (status" in answer.message for answer in answers)
    assert service.submissions_and_polls().count("ask 8") == 0


def test_a_request_waits_no_longer_than_the_time_left() -> None:
    """Catches a request sent when the time is over, or one given more than the longest wait."""
    assert LpgServiceClient.timeout_in_seconds(None) == LpgServiceClient.REQUEST_TIMEOUT_IN_SECONDS == 300.0
    assert LpgServiceClient.timeout_in_seconds(time.monotonic() + 1000) == 300.0
    assert 39.0 < LpgServiceClient.timeout_in_seconds(time.monotonic() + 40) <= 40.0
    with pytest.raises(LpgServiceError, match="is over, so the request was not sent"):
        LpgServiceClient.timeout_in_seconds(time.monotonic() - 1)


def test_a_service_that_does_not_answer_fails_the_batch(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a refused connection or an answer that never comes ending in anything but the source's own error."""
    monkeypatch.setattr(LpgServiceClient, "REQUEST_TIMEOUT_IN_SECONDS", 0.05)
    monkeypatch.setattr(LpgServiceClient, "PAUSES_BEFORE_REPEATS_IN_SECONDS", (0.001,))
    with PylpgServiceStandIn.socket_path() as path, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        source = PylpgServiceSource(LpgServiceClient(f"unix://{path}"))
        reason = "GET /api/v1/pylpg/versions: the pylpg service gave no complete answer"
        assert f"{reason} (FileNotFoundError" in Batch.failure(source, tmp_path, 1, 2).message

        listener.bind(path)
        listener.listen()
        assert f"{reason} (TimeoutError" in Batch.failure(source, tmp_path, 1, 2).message


@pytest.mark.parametrize("lpg_version", ["11.1.0", "10.10.0", None])
def test_a_service_of_another_release_is_refused_before_anything_is_submitted(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, lpg_version: Any
) -> None:
    """Catches a profile of another release filed under the release the calcspec names."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.lpg_version = lpg_version
    with service.install(monkeypatch) as source:
        message = Batch.failure(source, tmp_path / "cache", 1).message
    assert f"runs LPG{lpg_version}, but the households ask for LPG11.0.0" in message and "Nothing was submitted" in message
    assert not service.submitted
    assert not source.newly_computed


@pytest.mark.parametrize(
    ("manifest", "reason"),
    [
        ({"lpg_version": "11.1.0"}, "states 'LPG11.1.0' as the LoadProfileGenerator release, not 'LPG11.0.0'"),
        ({"random_seed": 2}, "states 2 as the random seed, not 1"),
        ({"results_zip": {"sha256": "0" * 64}}, "as the zip's sha256"),
        ({"results_zip": None}, "states None as the zip's sha256"),
    ],
)
def test_a_result_that_is_not_the_one_asked_for_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, manifest: Dict[str, Any], reason: str
) -> None:
    """Catches a damaged zip, or the profile of another release or seed, read as the household's."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(manifest=manifest)}
    with service.install(monkeypatch) as source:
        assert reason in Batch.failure(source, tmp_path / "cache", 1).message


@pytest.mark.parametrize("wrong", [5, ["list"], [[{}]], True, {"nested": 1}, None, "", "n\u00f6", "a b"])
@pytest.mark.parametrize("place", ["status when submitted", "links", "self", "status when asked", "error", "result", "results_zip", "random_seed", "lpg_version"])
def test_a_malformed_answer_fails_its_household_alone(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, place: str, wrong: Any) -> None:
    """Catches an answer of another form than the service's guide ending the batch in an error that names no household."""
    path = f"/api/v1/pylpg/{PylpgServiceStandIn.VERSION}/simulations/job-1"
    monkeypatch.setattr(PylpgServiceSource, "DEADLINE_IN_SECONDS", 5.0)
    job = {
        "status when submitted": ScriptedJob(submission={"status": wrong}),
        "links": ScriptedJob(submission={"links": wrong}),
        "self": ScriptedJob(submission={"links": {"self": wrong, "result": f"{path}/result"}}),
        "status when asked": ScriptedJob(description={"status": wrong}),
        "error": ScriptedJob(error={"type": "simulation_error", "message": "no"}, description={"error": wrong}),
        "result": ScriptedJob(description={"links": {"self": path, "result": wrong}}),
        "results_zip": ScriptedJob(manifest={"results_zip": wrong}),
        "random_seed": ScriptedJob(manifest={"random_seed": 2 if wrong is True else wrong}),
        "lpg_version": ScriptedJob(manifest={"lpg_version": wrong}),
    }[place]
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: job}
    with service.install(monkeypatch) as source:
        answers = Batch.answers(source, tmp_path / "cache", 1, 2)

    assert isinstance(answers[0], FailedRequest) and isinstance(answers[0].error, LpgServiceError)
    assert answers[0].message.startswith("CHR01 Couple both at Work (seed 1): LpgServiceError: ")
    assert isinstance(answers[1], LpgHouseholdResult)


@pytest.mark.parametrize("channels", [5, "prod", ["prod"], None, {}, {"prod": None}, {"prod": ["a"]}, {"prod": "a b"}])
def test_a_service_without_a_usable_version_fails_every_household(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, channels: Any) -> None:
    """Catches a list of versions of another form surfacing as a ``TypeError``, or a household submitted all the same."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.channels = channels
    with service.install(monkeypatch) as source:
        answers = Batch.answers(source, tmp_path / "cache", 1, 2)

    messages = [answer.message if isinstance(answer, FailedRequest) else "" for answer in answers]
    assert all("(seed" in message and ("'channels'" in message or "'prod'" in message) for message in messages)
    assert not service.submitted


def test_an_object_and_a_word_of_an_answer_are_read_or_refused_by_name() -> None:
    """Catches a value of another type passed on, an absent object refused, or a long value quoted whole."""
    content = {"channels": {"prod": "pylpg-1"}, "links": None, "error": "x" * 5000}
    assert ServiceAnswer.object_in(content, "channels") == {"prod": "pylpg-1"}
    assert ServiceAnswer.object_in(content, "links") == ServiceAnswer.object_in(content, "absent") == {}
    assert ServiceAnswer.word_in({"status": "completed"}, "status") == "completed"
    with pytest.raises(LpgServiceError, match="no object under 'error' but 'xxx") as refusal:
        ServiceAnswer.object_in(content, "error")
    assert len(str(refusal.value)) < 300
    with pytest.raises(LpgServiceError, match="no word under 'status' but None"):
        ServiceAnswer.word_in({}, "status")


def test_a_result_without_a_required_file_is_refused_by_name(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a missing file surfacing as a reader's error that does not say whose fault it is."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(files_left_out=(LpgResultFileNames.WARM_WATER,))}
    with service.install(monkeypatch) as source:
        assert "lacks Results/SumProfiles.HH1.Warm Water.csv" in Batch.failure(source, tmp_path / "cache", 1).message


@pytest.mark.parametrize("request_name", ["versions", "measures", "submit", "ask 1", "manifest 1", "download 1"])
@pytest.mark.parametrize("disturbance", list(Disturbance))
def test_a_request_that_breaks_off_is_sent_again(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture, request_name: str, disturbance: Disturbance
) -> None:
    """Catches one dropped connection in half an hour of waiting failing a household, half a zip taken for the whole, or a silent repeat."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {request_name: [disturbance] * 3}
    # A simulation of an earlier test in this process may have left the logger at a level that prints no warning.
    monkeypatch.setattr(log.current_logger(), "logging_level", log.LogPrio.WARNING)
    with service.install(monkeypatch) as source:
        profile = Batch.read(source, tmp_path / "cache", 1)[0]

    asked = [service.name_of(method, path) for method, path in service.requests]
    assert asked.count(request_name) == 4 and asked.count("submit") == (4 if request_name == "submit" else 1)
    assert profile.electricity_per_minute_in_kwh == [0.25, 0.125]
    printed = capfd.readouterr()
    assert [f"({number} of 3)" in printed.out + printed.err for number in (1, 2, 3)] == [True] * 3
    assert service.KEY not in printed.out + printed.err


def test_a_read_that_keeps_breaking_off_fails_after_the_last_pause(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a run that asks for ever, or pauses that do not grow."""
    pauses_in_seconds: List[float] = []
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {"versions": [Disturbance.DROPPED] * 9}
    with service.install(monkeypatch) as source:
        monkeypatch.setattr(service_module, "time", types.SimpleNamespace(sleep=pauses_in_seconds.append, monotonic=time.monotonic))
        assert "gave no complete answer (RemoteDisconnected" in Batch.failure(source, tmp_path / "cache", 1).message

    assert pauses_in_seconds == [0.001, 0.002, 0.003]
    assert len(service.requests) == 4


def test_a_submission_that_keeps_breaking_off_fails_its_household_alone(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a repeat that asks for another calcspec, or one lost submission ending the batch."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {"submit": [Disturbance.DROPPED] * 4}
    with service.install(monkeypatch) as source:
        answers = Batch.answers(source, tmp_path / "cache", 1, 2)

    assert isinstance(answers[0], FailedRequest)
    assert "POST /api/v1/pylpg/pylpg-20261221-1/simulations: the pylpg service gave no complete answer (RemoteDisconnected" in answers[0].message
    assert isinstance(answers[1], LpgHouseholdResult)
    assert [calcspec["CalcSpec"]["RandomSeed"] for calcspec in service.submitted] == [1, 1, 1, 1, 2]
    assert all(calcspec == service.submitted[0] for calcspec in service.submitted[:4])


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410])
def test_a_refused_submission_is_not_sent_again(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """Catches a calcspec the service cannot take, or a wrong key, submitted four times."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(refused_with=status)}
    with service.install(monkeypatch) as source:
        assert f"answered {status}" in Batch.failure(source, tmp_path / "cache", 1).message

    assert service.submissions_and_polls() == ["submit"]


@pytest.mark.parametrize("request_name", ["submit", "ask 1"])
def test_no_request_is_sent_again_after_the_wait_for_the_batch_has_ended(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, request_name: str
) -> None:
    """Catches the pauses stretching the wait for a batch beyond its deadline."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {request_name: [Disturbance.DROPPED] * 9}
    with service.install(monkeypatch) as source:
        monkeypatch.setattr(LpgServiceClient, "PAUSES_BEFORE_REPEATS_IN_SECONDS", (0.001, PylpgServiceSource.DEADLINE_IN_SECONDS))
        assert ": the pylpg service gave no complete answer" in Batch.failure(source, tmp_path / "cache", 1).message

    assert service.submissions_and_polls().count(request_name) == 2


@pytest.mark.parametrize("status", [401, 403, 404, 410, 500, 503])
def test_a_refusal_is_final(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """Catches a wrong key or a retired version asked for again."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(asking_answers=status)}
    with service.install(monkeypatch) as source:
        assert f"answered {status}" in Batch.failure(source, tmp_path / "cache", 1).message

    assert service.submissions_and_polls() == ["submit", "ask 1"]


@pytest.mark.parametrize("piece_in_bytes", [8, 1024 * 1024])
def test_a_refusal_whose_text_is_cut_off_keeps_its_status(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, piece_in_bytes: int) -> None:
    """Catches a wrong key told, and asked for again, as a broken connection because the text that explains it did not arrive whole."""
    monkeypatch.setattr(LpgServiceClient, "PIECE_IN_BYTES", piece_in_bytes)
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {"versions": [Disturbance.CUT]}
    with service.install(monkeypatch) as source:
        monkeypatch.setenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, "another-key")
        message = Batch.failure(source, tmp_path / "cache", 1).message

    assert "the pylpg service answered 401: {" in message and "is unknown or revoked" in message
    assert len(service.requests) == 1


def test_a_refusal_whose_text_never_comes_keeps_its_status() -> None:
    """Catches the wait for the text of a refusal ending in the error of the wait."""

    class Silent:
        """An answer that sends one piece and then nothing in time."""

        pieces: ClassVar = [b"half"]

        def read(self, _size: int) -> bytes:
            """Return the piece, then run out of time."""
            if not self.pieces:
                raise TimeoutError("timed out")
            return self.pieces.pop()

    assert LpgServiceClient.body_of_refusal(cast(Any, Silent())) == b"half"


def test_an_untrusted_certificate_is_final() -> None:
    """Catches a server that cannot prove who it is offered the key again and again."""
    refused = LpgServiceClient.no_answer("GET", "/versions", ssl.SSLCertVerificationError("self-signed certificate"))

    assert not refused.may_pass
    assert LpgServiceClient.no_answer("GET", "/versions", ConnectionResetError()).may_pass


class KeyWatch:
    """Looks for a key everywhere it must not be."""

    @staticmethod
    def told_by(error: BaseException) -> str:
        """Return everything a traceback of an error prints, its causes included."""
        return "".join(traceback.format_exception(error))

    @staticmethod
    def files_holding(folder: pathlib.Path, key: str) -> List[str]:
        """Return the files below a folder that hold the key."""
        return [str(path) for path in folder.rglob("*") if path.is_file() and key.encode("utf-8") in path.read_bytes()]


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("", "RENOVISOR_LPG_KEY is not set"),
        ("a-wrong-key", "answered 401: .*unknown key <RENOVISOR_LPG_KEY>.* is unknown or revoked"),
        ("a-broken\nkey", "holds a blank, a line break or a non-ASCII character"),
        ("a-kéy", "holds a blank, a line break or a non-ASCII character"),
    ],
)
def test_a_missing_wrong_or_broken_key_fails_without_being_repeated(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture, key: str, reason: str
) -> None:
    """Catches a key told in an error, in its causes or in the log, also when the service or ``http.client`` would repeat it."""
    service = PylpgServiceStandIn(tmp_path / "service")
    with service.install(monkeypatch) as source:
        monkeypatch.setenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, key)
        failed = Batch.failure(source, tmp_path / "cache", 1)

    assert re.search(reason, failed.message)
    assert failed.error is not None
    printed = capfd.readouterr()
    assert not service.submitted
    if key:
        for told in (failed.message, KeyWatch.told_by(failed.error), printed.out, printed.err, repr(vars(source.client))):
            assert key not in told and repr(key)[1:-1] not in told


@pytest.mark.parametrize(
    "repeated", ["{key}", "{json}", "{url}", "{unicode}", "{mixed}"],
)
def test_the_key_is_blanked_in_every_spelling(monkeypatch: pytest.MonkeyPatch, repeated: str) -> None:
    """Catches the key told through a JSON escape or a percent code, which a search for the key itself passes over."""
    key = 'r"v\\l+/<a.b>'
    monkeypatch.setenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, key)
    unicode_escapes = "".join(f"\\u{ord(character):04X}" for character in key)
    spellings = {
        "key": key, "json": json.dumps(key)[1:-1], "url": urllib.parse.quote(key, safe=""), "unicode": unicode_escapes,
        "mixed": "".join(f"%{ord(character):02x}" if number % 2 else character for number, character in enumerate(key)),
    }

    assert LpgServiceClient.without_key(f"before {repeated.format(**spellings)} after") == "before <RENOVISOR_LPG_KEY> after"
    assert LpgServiceClient.without_key("rvl and another text") == "rvl and another text"
    monkeypatch.delenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE)
    assert LpgServiceClient.without_key("no key, no change") == "no key, no change"


@pytest.mark.parametrize("job", [None, ScriptedJob(error={"type": "simulation_error", "message": 'the key was a"b\\c'})])
def test_a_key_that_json_escapes_is_told_by_no_refusal_and_no_failed_job(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture, job: Optional[ScriptedJob]
) -> None:
    """Catches the key blanked in the answer's text only as it is, so that decoding the JSON brings it back."""
    key = 'a"b\\c'
    service = PylpgServiceStandIn(tmp_path / "service")
    if job is not None:
        monkeypatch.setattr(PylpgServiceStandIn, "KEY", key)
        service.jobs = {1: job}
    with service.install(monkeypatch) as source:
        monkeypatch.setenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, key)
        failed = Batch.failure(source, tmp_path / "cache", 1)

    assert "key <RENOVISOR_LPG_KEY>" in failed.message or "key was <RENOVISOR_LPG_KEY>" in failed.message
    assert failed.error is not None
    printed = capfd.readouterr()
    for told in (failed.message, KeyWatch.told_by(failed.error), printed.out, printed.err):
        assert key not in told and json.dumps(key)[1:-1] not in told


class RepeatingHandler(socketserver.StreamRequestHandler):
    """Answers a request with the line that holds its key, which is no HTTP answer."""

    def handle(self) -> None:
        """Read the request's header and send the key back where a status belongs."""
        for line in iter(self.rfile.readline, b"\r\n"):
            if line.startswith(b"X-Api-Key: "):
                self.wfile.write(line.removeprefix(b"X-Api-Key: "))


def test_an_answer_that_is_none_and_repeats_the_key_is_told_without_it(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches ``http.client`` quoting the key from a line it cannot read, in the error or in the cause chained to it."""
    service = PylpgServiceStandIn(tmp_path / "service")
    with service.install(monkeypatch) as source, socketserver.TCPServer(("127.0.0.1", 0), RepeatingHandler) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        port = server.server_address[1]
        monkeypatch.setattr(LpgServiceClient, "connection", lambda client, timeout_in_seconds: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_in_seconds))
        failed = Batch.failure(source, tmp_path / "cache", 1)
        server.shutdown()

    assert "gave no complete answer (BadStatusLine: <RENOVISOR_LPG_KEY>" in failed.message
    assert failed.error is not None and failed.error.__cause__ is None and failed.error.__context__ is None
    assert service.KEY not in KeyWatch.told_by(failed.error)


def test_the_key_goes_with_every_https_request_and_nowhere_else(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture
) -> None:
    """Catches the key in the log, in the request's body, in a cache entry, its metadata or the count of new profiles."""
    service = PylpgServiceStandIn(tmp_path / "service")
    with service.install(monkeypatch) as source:
        step = dataclasses.replace(
            LpgHouseholdConfig.PREPARATION_STEPS[0],
            produce_missing=lambda calcspecs, _parameters: LpgProfileStore(source).results_of(calcspecs, str(tmp_path / "cache")),
        )
        PreparedDiskCache.resolve(step, Batch.calcspecs(1, 2), parameters_with_cache(tmp_path / "cache"))

    printed = capfd.readouterr()
    assert set(service.keys) == {service.KEY}
    assert service.KEY not in printed.out + printed.err + json.dumps(service.submitted) + repr(vars(source.client))
    assert (tmp_path / "cache" / "lpg" / "newly_computed").is_dir()
    assert not KeyWatch.files_holding(tmp_path, service.KEY)


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_refused_and_the_key_goes_to_no_other_host(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """Catches the key handed to whatever host an answer names."""
    service, elsewhere = PylpgServiceStandIn(tmp_path / "service"), PylpgServiceStandIn(tmp_path / "elsewhere")
    service.jobs = {1: ScriptedJob(asking_answers=status)}
    with service.install(monkeypatch) as source, elsewhere.running(http.server.ThreadingHTTPServer, ("127.0.0.1", 0)) as other_host:
        service.redirects_to = f"http://127.0.0.1:{other_host.server_address[1]}/renoapi/api/v1/pylpg/versions"
        message = Batch.failure(source, tmp_path / "cache", 1).message

    assert f"job-1: the pylpg service answered {status}" in message
    assert service.submissions_and_polls() == ["submit", "ask 1"]
    assert not elsewhere.requests


def test_over_the_workers_socket_no_key_is_needed_or_sent(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a key demanded on a RenoVisor worker, or the ``unix`` address read as a host."""
    service = PylpgServiceStandIn(tmp_path / "service", over_socket=True)
    with service.install(monkeypatch) as source:
        assert len(Batch.read(source, tmp_path / "cache", 1)) == 1
        monkeypatch.setenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, service.KEY)
        assert len(Batch.read(source, tmp_path / "cache", 1)) == 1
    assert set(service.keys) == {None}


def test_only_https_and_unix_addresses_are_used() -> None:
    """Catches a key sent over plain ``http``."""
    with pytest.raises(ValueError, match="over https or unix, not over 'http'"):
        LpgServiceClient("http://pylpg.invalid/renoapi")
    connection = LpgServiceClient(PylpgServiceStandIn.HTTPS_ADDRESS).connection(7.0)
    assert type(connection).__name__ == "HTTPSConnection" and (connection.host, connection.timeout) == ("pylpg.invalid", 7.0)


@pytest.mark.parametrize("link", [None, "https://elsewhere.invalid/job-1"])
def test_a_link_that_is_no_path_is_refused(link: Any) -> None:
    """Catches the key sent wherever the service's answer points."""
    with pytest.raises(LpgServiceError, match="'self'"):
        ServiceJob(chr01_calcspec(1), {"links": {"self": link}}).link("self")


def test_the_request_is_the_local_sources_without_this_machines_paths() -> None:
    """Catches the two sources asking for different calculations, or a path of this machine in the service's cache key."""
    executor = types.SimpleNamespace(calculation_src_directory="/calculation")
    executor.make_default_lpg_settings = lambda year: lpg_execution.LPGExecutor.make_default_lpg_settings(executor, year)  # type: ignore[arg-type]
    with contextlib.redirect_stdout(io.StringIO()):
        local = json.loads(cast(Any, LocalPylpgSource.request_of(executor, chr01_calcspec(7))).to_json())  # type: ignore[arg-type]

    request = PylpgServiceSource.request_json_of(chr01_calcspec(7))

    assert local.pop("PathToDatabase") == "/calculation/profilegenerator.db3"
    assert local["CalcSpec"].pop("OutputDirectory") == "results"
    assert request.pop("ResultFiles") == list(PylpgServiceSource.REQUESTED_RESULT_FILES)
    assert request == local
    assert (request["CalcSpec"]["RandomSeed"], request["CalcSpec"]["StartDate"], request["CalcSpec"]["EndDate"]) == (7, "2021-01-01", "2022-01-01")


def test_the_requested_files_are_the_agreed_list() -> None:
    """Catches a changed list, which is part of the service's job id: every household would be computed there again."""
    assert PylpgServiceSource.REQUESTED_RESULT_FILES == (
        "Results/SumProfiles.HH1.Electricity.csv",
        "Results/SumProfiles.NoFlex.HH1.Electricity.csv",
        "Results/SumProfiles.HH1.Warm Water.csv",
        "Results/SumProfiles.HH1.Inner Device Heat Gains.csv",
        "Results/SumProfiles.NoFlex.HH1.Warm Water.csv",
        "Results/SumProfiles.NoFlex.HH1.Inner Device Heat Gains.csv",
        "Results/BodilyActivityLevel.High.HH1.json",
        "Results/BodilyActivityLevel.Low.HH1.json",
        "Reports/FlexibilityEvents.HH1.json",
        "Results/CarLocation.Car *.HH1.json",
        "Results/DrivingDistance.Car *.HH1.json",
    )


def test_the_files_read_are_the_readers_and_none_is_scratch() -> None:
    """Catches a file the reader needs left packed, 3 GB of others unpacked, or one read that the service leaves out of its zip."""
    read = [*LpgResultFileNames.required(), LpgResultFileNames.FLEXIBILITY_EVENTS]
    read += [f"Results/{kind}.Car 2, 22kW Charging Power, avg. Speed 30 km_h.HH1.json" for kind in ("CarLocation", "DrivingDistance")]

    unread = ("Results.HH1/TransportationDeviceStates.json", "Results/Sum.Electricity.HH1.json", "Results/Carstate.Car 2, 22kW.HH1.json")

    assert all(PylpgServiceSource.is_read(name) for name in read)
    assert not any(PylpgServiceSource.is_read(name) for name in unread)
    scratch = ("Temporary Files/Sum.csv", f"Temporary Files/{LpgResultFileNames.ELECTRICITY}", "profilegenerator.db3", "Results/Results.HH1.db3")
    assert not any(PylpgServiceSource.is_read(name) for name in scratch)


def test_a_profile_of_the_service_equals_the_one_read_from_the_same_files_locally(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a value or a file lost on the way through the zip. Whether the service computes the same needs the real one."""
    local = LpgResultReader.household_result(SyntheticResultFolder.write(tmp_path / "local"))
    with PylpgServiceStandIn(tmp_path / "service").install(monkeypatch) as source:
        remote = Batch.read(source, tmp_path / "cache", 1)[0]

    assert not ProfileComparison.differences(local, remote)
    assert remote == local


class ServiceRuns:
    """Runs of the preparation phase's producer whose parameters name the service."""

    #: The seeds of the households a run asks for.
    SEEDS: ClassVar[List[int]] = [1, 2]

    @staticmethod
    def parameters(cache_directory: pathlib.Path) -> SimulationParameters:
        """Return the parameters of a one-day run that gets its households from the stand-in's address."""
        day = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        return SimulationParameters(
            day.start_date, day.end_date, 900, cache_directories=[str(cache_directory)],
            lpg_source=LpgSourceKind.PYLPG_SERVICE, lpg_service_address=PylpgServiceStandIn.HTTPS_ADDRESS,
        )

    @staticmethod
    def counted(cache_directory: pathlib.Path) -> Dict[int, bool]:
        """Return the seeds of the profiles counted and whether each was newly computed, checking the source each line names."""
        count = cache_directory / "lpg" / "newly_computed" / f"{os.getpid()}.jsonl"
        lines = [json.loads(line) for line in count.read_text(encoding="utf-8").splitlines()] if count.exists() else []
        assert all(line["source"] == "PYLPG_SERVICE" for line in lines)
        return {line["calcspec"]["random_seed"]: line["newly_computed"] for line in lines}


def test_a_run_with_the_service_as_its_source_counts_what_the_service_computed_or_had_and_then_needs_no_key(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the parameter ignored, a ``200`` counted as newly computed, or a key asked for when every household is in the local cache."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {2: ScriptedJob(cached=True)}
    parameters = ServiceRuns.parameters(tmp_path / "cache")
    lpg_step = LpgHouseholdConfig.PREPARATION_STEPS[0]
    with service.install(monkeypatch):
        cold = PreparedDiskCache.resolve(lpg_step, Batch.calcspecs(*ServiceRuns.SEEDS), parameters)
    monkeypatch.delenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE)
    warm = PreparedDiskCache.resolve(lpg_step, Batch.calcspecs(*ServiceRuns.SEEDS), parameters)

    assert warm == cold
    assert ServiceRuns.counted(tmp_path / "cache") == {1: True, 2: False}


def test_a_failure_of_the_service_is_answered_beside_its_own_guidance_and_the_other_household_is_saved(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a fallback to a local calculation (the autouse fixture fails it), the local source's advice, or a good household lost."""
    told: List[str] = []
    monkeypatch.setattr(log, "error", told.append)
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(error={"type": "simulation_error", "message": "no"})}
    lpg_step = LpgHouseholdConfig.PREPARATION_STEPS[0]
    with service.install(monkeypatch):
        failed, delivered = PreparedDiskCache.resolve(lpg_step, Batch.calcspecs(*ServiceRuns.SEEDS), ServiceRuns.parameters(tmp_path / "cache"))

    assert isinstance(failed, FailedRequest) and "(seed 1): LpgServiceError: simulation_error: no" in failed.message
    assert isinstance(delivered, LpgHouseholdResult)
    assert len(told) == 1
    line = told[0]
    assert failed.message in line and PylpgServiceSource.FAILURE_GUIDANCE in line
    assert "Nothing was computed locally instead" in line and "lpg_source: LOCAL_PYLPG" in line
    assert ServiceRuns.counted(tmp_path / "cache") == {2: True}


def test_the_source_follows_the_parameters() -> None:
    """Catches the service used without being asked for, or the address of the parameters lost."""
    day = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    day.lpg_source = LpgSourceKind.LOCAL_PYLPG
    assert isinstance(LpgProfileStore.source_for(day), LocalPylpgSource)

    source = LpgProfileStore.source_for(ServiceRuns.parameters(pathlib.Path("/cache")))
    assert isinstance(source, PylpgServiceSource)
    assert (source.client.host, source.client.base_path) == ("pylpg.invalid", "/renoapi")
