"""Tests for the pylpg service source (hisim/lpg/service.py) against a local stand-in; nothing here reaches the real service."""

import contextlib
import io
import json
import os
import pathlib
import socket
import ssl
import time
import traceback
import types
from typing import Any, ClassVar, Dict, List, cast

import pytest
from pylpg import lpg_execution

from hisim import log
from hisim.loadtypes import LpgSourceKind
from hisim.lpg import service as service_module
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.result_files import LpgResultFileNames, LpgResultReader
from hisim.lpg.service import LpgServiceClient, LpgServiceError, PylpgServiceSource, ServiceJob
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from hisim.lpg.workspace import PylpgWorkspace
from hisim.simulationparameters import SimulationParameters
from scripts.compare_lpg_profiles import ProfileComparison
from tests.lpg.service_stand_in import Disturbance, PylpgServiceStandIn, ScriptedJob
from tests.lpg.test_calcspec import chr01_calcspec
from tests.lpg.test_result_files import SyntheticResultFolder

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
    def read(cls, source: PylpgServiceSource, cache_directory: pathlib.Path, *seeds: int) -> List[Any]:
        """Read every household of a batch, checking that one folder is on disk at a time, and return the profiles."""
        profiles = []
        with source.result_files_of(cls.calcspecs(*seeds), str(cache_directory)) as result_files:
            for files in result_files:
                assert len(cls.on_disk(cache_directory)) == 1
                profiles.append(LpgResultReader.household_result(files))
        assert not cls.on_disk(cache_directory)
        return profiles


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


def test_a_job_computed_before_is_downloaded_without_a_wait_and_not_counted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a cached job counted as newly computed, which the cap of a CI run would then stop."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(cached=True)}
    with service.install(monkeypatch) as source:
        assert len(Batch.read(source, tmp_path / "cache", 1, 2)) == 2

    assert service.submissions_and_polls()[:3] == ["submit", "submit", "ask 2"]
    assert [calcspec.random_seed for calcspec in source.newly_computed] == [2]


def test_failed_jobs_are_reported_together_after_every_job_has_ended(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the first failure hiding the second, a retry, or the wait for a good job given up."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {
        1: ScriptedJob(error={"type": "simulation_error", "message": "DataIntegrityException: no affordance"}),
        2: ScriptedJob(polls_until_it_ends=4),
        3: ScriptedJob(error={"type": "infrastructure_error", "message": "the worker was lost"}),
        4: ScriptedJob(cached=True, error={"type": "simulation_error", "message": "as before"}),
        5: ScriptedJob(refused_with=400),
    }
    with service.install(monkeypatch) as source:
        with pytest.raises(LpgServiceError) as failure:
            Batch.read(source, tmp_path / "cache", 1, 2, 3, 4, 5)

    message = str(failure.value)
    assert "no profile for 4 of 5 households" in message
    assert "CHR01 Couple both at Work (seed 1): simulation_error: DataIntegrityException: no affordance (job job-1; the same request fails again)" in message
    assert "(seed 3): infrastructure_error: the worker was lost (job job-3; a new run submits it again)" in message
    assert "(seed 4): simulation_error: as before" in message
    assert "(seed 5): POST /api/v1/pylpg/pylpg-20261221-1/simulations: the pylpg service answered 400" in message
    assert "(seed 2)" not in message
    asked = service.submissions_and_polls()
    assert asked.count("submit") == 5 and asked.count("ask 2") == 4 and asked.count("ask 1") == 1
    assert not Batch.on_disk(tmp_path / "cache")


@pytest.mark.parametrize("job", [ScriptedJob(asking_answers=504), ScriptedJob(refused_with=504)])
def test_a_504_is_a_failed_job_and_is_not_asked_for_again(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, job: ScriptedJob) -> None:
    """Catches a retry after the service gave up on a job, at the submission or while waiting."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: job, 2: ScriptedJob(polls_until_it_ends=3)}
    with service.install(monkeypatch) as source:
        with pytest.raises(LpgServiceError, match=r"1 of 2 households: CHR01 Couple both at Work \(seed 1\): .* answered 504: .*seed 1|job-1"):
            Batch.read(source, tmp_path / "cache", 1, 2)

    asked = service.submissions_and_polls()
    assert asked.count("submit") == 2 and asked.count("ask 1") <= 1 and asked.count("ask 2") == 3


def test_a_job_that_does_not_end_in_time_fails_with_where_it_stands(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a run waiting for ever, or a timeout that does not say that no worker is there."""
    monkeypatch.setattr(PylpgServiceSource, "DEADLINE_IN_SECONDS", 0.2)
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(polls_until_it_ends=None)}
    with service.install(monkeypatch) as source:
        with pytest.raises(LpgServiceError, match=r"seed 1\): not ended after 0.2 s \(status running, queue_position 3, workers_active 0; job job-1"):
            Batch.read(source, tmp_path / "cache", 1, 2)
    assert "download 2" not in service.submissions_and_polls()


def test_a_service_that_does_not_answer_fails_the_batch(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a refused connection or an answer that never comes ending in anything but the source's own error."""
    monkeypatch.setattr(LpgServiceClient, "REQUEST_TIMEOUT_IN_SECONDS", 0.05)
    monkeypatch.setattr(LpgServiceClient, "PAUSES_BEFORE_REPEATS_IN_SECONDS", (0.001,))
    with PylpgServiceStandIn.socket_path() as path, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        source = PylpgServiceSource(LpgServiceClient(f"unix://{path}"))
        with pytest.raises(LpgServiceError, match="GET /api/v1/pylpg/versions: the pylpg service gave no complete answer .FileNotFoundError"):
            Batch.read(source, tmp_path, 1)

        listener.bind(path)
        listener.listen()
        with pytest.raises(LpgServiceError, match="gave no complete answer .TimeoutError"):
            Batch.read(source, tmp_path, 1)


@pytest.mark.parametrize("lpg_version", ["11.1.0", "10.10.0", None])
def test_a_service_of_another_release_is_refused_before_anything_is_submitted(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, lpg_version: Any
) -> None:
    """Catches a profile of another release filed under the release the calcspec names."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.lpg_version = lpg_version
    with service.install(monkeypatch) as source:
        with pytest.raises(LpgServiceError, match=f"runs LPG{lpg_version}, but the households ask for LPG11.0.0.*Nothing was submitted"):
            Batch.read(source, tmp_path / "cache", 1)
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
        with pytest.raises(LpgServiceError, match=reason):
            Batch.read(source, tmp_path / "cache", 1)
    assert not Batch.on_disk(tmp_path / "cache")


def test_a_result_without_a_required_file_is_refused_by_name(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a missing file surfacing as a reader's error that does not say whose fault it is."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(files_left_out=(LpgResultFileNames.WARM_WATER,))}
    with service.install(monkeypatch) as source:
        with pytest.raises(LpgServiceError, match="lacks Results/SumProfiles.HH1.Warm Water.csv"):
            Batch.read(source, tmp_path / "cache", 1)


@pytest.mark.parametrize("request_name", ["versions", "measures", "ask 1", "manifest 1", "download 1"])
@pytest.mark.parametrize("disturbance", list(Disturbance))
def test_a_read_that_breaks_off_is_sent_again(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture, request_name: str, disturbance: Disturbance
) -> None:
    """Catches one dropped connection in half an hour of waiting failing the run, half a zip taken for the whole, or a silent repeat."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {request_name: [disturbance] * 3}
    with service.install(monkeypatch) as source:
        profile = Batch.read(source, tmp_path / "cache", 1)[0]

    asked = [service.name_of(method, path) for method, path in service.requests]
    assert asked.count(request_name) == 4 and asked.count("submit") == 1
    assert profile.electricity_per_minute_in_kwh == [0.25, 0.125]
    printed = capfd.readouterr()
    assert [f"({number} of 3)" in printed.out + printed.err for number in (1, 2, 3)] == [True] * 3
    assert service.KEY not in printed.out + printed.err


def test_a_read_that_keeps_breaking_off_fails_after_the_last_pause(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a run that asks for ever, or pauses that do not grow."""
    pauses: List[float] = []
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {"versions": [Disturbance.DROPPED] * 9}
    with service.install(monkeypatch) as source:
        monkeypatch.setattr(service_module, "time", types.SimpleNamespace(sleep=pauses.append, monotonic=time.monotonic))
        with pytest.raises(LpgServiceError, match="gave no complete answer .RemoteDisconnected"):
            Batch.read(source, tmp_path / "cache", 1)

    assert pauses == [0.001, 0.002, 0.003]
    assert len(service.requests) == 4


@pytest.mark.parametrize("disturbance", list(Disturbance))
def test_a_submission_whose_answer_is_lost_is_not_sent_again(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, disturbance: Disturbance) -> None:
    """Catches a repeated submission: its answer would not say whether the lost one had made a new job, which the CI cap counts."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {"submit": [disturbance]}
    with service.install(monkeypatch) as source:
        with pytest.raises(LpgServiceError, match="POST /api/v1/pylpg/pylpg-20261221-1/simulations"):
            Batch.read(source, tmp_path / "cache", 1, 2)

    assert service.submissions_and_polls() == ["submit"]


def test_no_read_is_sent_again_after_the_wait_for_the_batch_has_ended(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the pauses stretching the wait for a batch beyond its deadline."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.disturbances = {"ask 1": [Disturbance.DROPPED] * 9}
    with service.install(monkeypatch) as source:
        monkeypatch.setattr(LpgServiceClient, "PAUSES_BEFORE_REPEATS_IN_SECONDS", (0.001, PylpgServiceSource.DEADLINE_IN_SECONDS))
        with pytest.raises(LpgServiceError, match="GET .*job-1: the pylpg service gave no complete answer"):
            Batch.read(source, tmp_path / "cache", 1)

    assert service.submissions_and_polls() == ["submit", "ask 1", "ask 1"]


@pytest.mark.parametrize("status", [401, 403, 404, 410, 500, 503, 504])
def test_a_refusal_is_final(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """Catches a wrong key, a retired version or a job the service gave up on asked for again."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(asking_answers=status)}
    with service.install(monkeypatch) as source:
        with pytest.raises(LpgServiceError, match=f"answered {status}"):
            Batch.read(source, tmp_path / "cache", 1)

    assert service.submissions_and_polls() == ["submit", "ask 1"]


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
        with pytest.raises(LpgServiceError, match=reason) as failure:
            Batch.read(source, tmp_path / "cache", 1)

    printed = capfd.readouterr()
    assert not service.submitted
    if key:
        for told in (KeyWatch.told_by(failure.value), printed.out, printed.err, repr(vars(source.client))):
            assert key not in told and repr(key)[1:-1] not in told


def test_the_key_goes_with_every_https_request_and_nowhere_else(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture
) -> None:
    """Catches the key in the log, in the request's body, in a cache entry, its metadata or the count of new profiles."""
    service = PylpgServiceStandIn(tmp_path / "service")
    with service.install(monkeypatch) as source:
        LpgProfileStore(str(tmp_path / "cache"), source).results_of(Batch.calcspecs(1, 2))

    printed = capfd.readouterr()
    assert set(service.keys) == {service.KEY}
    assert service.KEY not in printed.out + printed.err + json.dumps(service.submitted) + repr(vars(source.client))
    assert (tmp_path / "cache" / "lpg" / "newly_computed").is_dir()
    assert not KeyWatch.files_holding(tmp_path, service.KEY)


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
    connection = LpgServiceClient(PylpgServiceStandIn.HTTPS_ADDRESS).connection()
    assert type(connection).__name__ == "HTTPSConnection" and connection.host == "pylpg.invalid"


@pytest.mark.parametrize("link", [None, "https://elsewhere.invalid/job-1"])
def test_a_link_that_is_no_path_is_refused(link: Any) -> None:
    """Catches the key sent wherever the service's answer points."""
    with pytest.raises(LpgServiceError, match="without the path of its 'self'"):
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
    assert request == local
    assert (request["CalcSpec"]["RandomSeed"], request["CalcSpec"]["StartDate"], request["CalcSpec"]["EndDate"]) == (7, "2021-01-01", "2022-01-01")


def test_the_files_read_are_the_readers_and_none_is_scratch() -> None:
    """Catches a file the reader needs left packed, 3 GB of others unpacked, or one read that the service leaves out of its zip."""
    read = [*LpgResultFileNames.required(), LpgResultFileNames.FLEXIBILITY_EVENTS]
    read += [f"Results/{kind}.Car 2, 22kW Charging Power, avg. Speed 30 km_h.HH1.json" for kind in ("CarLocation", "DrivingDistance")]

    unread = ("Results.HH1/TransportationDeviceStates.json", "Results/Sum.Electricity.HH1.json", "Results/Carstate.Car 2, 22kW.HH1.json")

    assert all(PylpgServiceSource.is_read(name) for name in read)
    assert not any(PylpgServiceSource.is_read(name) for name in unread)
    assert not any(name.startswith("Temporary Files/") or name.endswith(".db3") for name in read)


def test_a_profile_of_the_service_equals_the_one_read_from_the_same_files_locally(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a value or a file lost on the way through the zip. The real parity needs the real service (§6 of the spec)."""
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
    def counted_seeds(cache_directory: pathlib.Path) -> List[int]:
        """Return the seeds of the profiles counted as newly computed, checking the source each line names."""
        count = cache_directory / "lpg" / "newly_computed" / f"{os.getpid()}.jsonl"
        lines = [json.loads(line) for line in count.read_text(encoding="utf-8").splitlines()] if count.exists() else []
        assert all(line["source"] == "PYLPG_SERVICE" for line in lines)
        return [line["calcspec"]["random_seed"] for line in lines]


def test_a_run_with_the_service_as_its_source_counts_only_what_the_service_computed_and_then_needs_no_key(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the parameter ignored, a ``200`` counted, or a key asked for when every household is in the local cache."""
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {2: ScriptedJob(cached=True)}
    parameters = ServiceRuns.parameters(tmp_path / "cache")
    with service.install(monkeypatch):
        cold = LpgProfileStore.produce_household_results(Batch.calcspecs(*ServiceRuns.SEEDS), parameters)
    monkeypatch.delenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE)
    warm = LpgProfileStore.produce_household_results(Batch.calcspecs(*ServiceRuns.SEEDS), parameters)

    assert warm == cold
    assert ServiceRuns.counted_seeds(tmp_path / "cache") == [1]


def test_a_failure_of_the_service_is_raised_beside_its_own_guidance_and_what_it_computed_is_counted(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a fallback to a local calculation (the autouse fixture fails it), the local source's advice, or a new job not counted."""
    told: List[str] = []
    monkeypatch.setattr(log, "error", told.append)
    service = PylpgServiceStandIn(tmp_path / "service")
    service.jobs = {1: ScriptedJob(error={"type": "simulation_error", "message": "no"})}
    with service.install(monkeypatch):
        with pytest.raises(LpgServiceError, match="1 of 2 households"):
            LpgProfileStore.produce_household_results(Batch.calcspecs(*ServiceRuns.SEEDS), ServiceRuns.parameters(tmp_path / "cache"))

    assert told == [PylpgServiceSource.FAILURE_GUIDANCE]
    assert "Nothing was computed locally instead" in told[0] and "lpg_source: LOCAL_PYLPG" in told[0]
    assert ServiceRuns.counted_seeds(tmp_path / "cache") == ServiceRuns.SEEDS


def test_the_source_follows_the_parameters() -> None:
    """Catches the service used without being asked for, or the address of the parameters lost."""
    day = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    assert isinstance(LpgProfileStore.source_for(day), LocalPylpgSource)

    source = LpgProfileStore.source_for(ServiceRuns.parameters(pathlib.Path("/cache")))
    assert isinstance(source, PylpgServiceSource)
    assert (source.client.host, source.client.base_path) == ("pylpg.invalid", "/renoapi")
