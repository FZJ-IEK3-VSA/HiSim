"""A local stand-in for the backend's pylpg service: the routes of its client guide, answered from a script in memory.

No test talks to the real service. The stand-in listens on this machine only, either on a TCP port, to which
:meth:`PylpgServiceStandIn.install` redirects a client of an ``https`` address, or on a Unix socket, which the client
reaches through its real ``unix`` address.
"""

import contextlib
import enum
import fnmatch
import hashlib
import http.client
import http.server
import io
import json
import pathlib
import socketserver
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from typing import Any, ClassVar, Dict, Iterator, List, Optional, Tuple

import pytest

from hisim.lpg.service import LpgServiceClient, PylpgServiceSource
from tests.lpg.test_result_files import SyntheticResultFolder

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@dataclass
class ScriptedJob:
    """What the stand-in does with the calcspec of one random seed."""

    #: Whether the job was computed before: the submission answers ``200`` with ``cached: true`` instead of ``202``.
    cached: bool = False
    #: How often the job is still running when asked for; ``None`` for a job that never ends.
    polls_until_it_ends: Optional[int] = 1
    #: The ``error`` of a job that ends as failed.
    error: Optional[Dict[str, Any]] = None
    #: An HTTP status the submission answers with instead of a job.
    refused_with: Optional[int] = None
    #: An HTTP status asking for the job answers with.
    asking_answers: Optional[int] = None
    #: Files left out of the zip.
    files_left_out: Tuple[str, ...] = ()
    #: Fields of the manifest replaced.
    manifest: Dict[str, Any] = field(default_factory=dict)
    #: Fields of the job's description replaced in the answer to the submission.
    submission: Dict[str, Any] = field(default_factory=dict)
    #: How long the service takes to answer a question for the job, in seconds.
    asking_takes_in_seconds: float = 0.0
    #: Fields of the job's description replaced in the answers to the questions for it.
    description: Dict[str, Any] = field(default_factory=dict)


class Disturbance(enum.Enum):
    """What goes wrong on the way of one answer."""

    #: The connection closes without an answer.
    DROPPED = "dropped"
    #: The connection closes after half of the answer.
    CUT = "cut"
    #: The proxy in front of the service answers instead of it: ``502``.
    BAD_GATEWAY = "bad gateway"
    #: The proxy got no answer from the service in time: ``504``.
    GATEWAY_TIMEOUT = "gateway timeout"


class PylpgServiceStandIn:
    """The scripted service: which jobs it knows, what it was asked, and whether the key was right."""

    #: The key the stand-in takes. It opens nothing.
    KEY: ClassVar[str] = "stand-in-key-that-opens-nothing"
    #: The address the clients of the ``https`` tests are given; nothing answers there.
    HTTPS_ADDRESS: ClassVar[str] = "https://pylpg.invalid/renoapi"
    #: The pylpg version of the channel ``prod``.
    VERSION: ClassVar[str] = "pylpg-20261221-1"

    def __init__(self, folder: pathlib.Path, over_socket: bool = False) -> None:
        """Prepare a service whose jobs all succeed after one poll.

        Args:
            folder: a scratch folder of the test, for the result files.
            over_socket: whether it is reached over a Unix socket, without a key and without the path prefix.
        """
        self.folder = folder
        self.over_socket = over_socket
        self.lpg_version = "11.0.0"
        self.channels: Any = {"prod": self.VERSION}
        self.jobs: Dict[int, ScriptedJob] = {}
        #: Every request in order: the method and the path with its query.
        self.requests: List[Tuple[str, str]] = []
        #: The ``X-Api-Key`` header of every request.
        self.keys: List[Optional[str]] = []
        #: The calcspecs submitted, as the service got them.
        self.submitted: List[Dict[str, Any]] = []
        self.polls: Dict[int, int] = {}
        #: The address every answer with a status of 300 to 399 names as the new place, if any.
        self.redirects_to: Optional[str] = None
        #: What goes wrong with the next answers to a request, by the request's :meth:`name_of`.
        self.disturbances: Dict[str, List[Disturbance]] = {}

    @staticmethod
    def name_of(method: str, path: str) -> str:
        """Return a request's name: ``versions``, ``measures``, ``submit``, ``ask 1``, ``manifest 1`` or ``download 1``, by seed."""
        words = {"": "ask", "result": "download", "result?type=manifest": "manifest"}
        _before, found, rest = path.partition("/simulations")
        if not found:
            return path.rpartition("/")[2]
        seed, _slash, tail = rest.removeprefix("/job-").partition("/")
        return "submit" if method == "POST" else f"{words[tail]} {seed}"

    def submissions_and_polls(self) -> List[str]:
        """Return the names of the requests about jobs, in order."""
        names = [self.name_of(method, path) for method, path in self.requests]
        return [name for name in names if name not in ("versions", "measures")]

    def answer(self, method: str, path: str, key: Optional[str], body: bytes) -> Tuple[int, bytes]:
        """Answer one request with a status and a body, as the client guide describes them."""
        self.requests.append((method, path))
        self.keys.append(key)
        if not self.over_socket:
            assert path.startswith("/renoapi/"), "a request without the prefix of the service's address"
            path = path.removeprefix("/renoapi")
            if key != self.KEY:
                return self.problem(401, f"unknown key {key}")
        route, _question, query = path.removeprefix("/api/v1/pylpg/").partition("?")
        if route == "versions":
            return self.content(200, {"versions": [{"version": self.VERSION}], "channels": self.channels})
        if route == f"{self.VERSION}/measures":
            return self.content(200, {"pylpg_version": "0.2.0", "lpg_version": self.lpg_version})
        if route == f"{self.VERSION}/simulations" and method == "POST":
            return self.submit(json.loads(body)["parameters"])
        seed = int(route.removeprefix(f"{self.VERSION}/simulations/job-").split("/")[0])
        if route.endswith("/result"):
            return self.result(seed, query)
        return self.status_of(seed)

    @staticmethod
    def content(status: int, content: Dict[str, Any]) -> Tuple[int, bytes]:
        """Return an answer holding a JSON object."""
        return status, json.dumps(content).encode("utf-8")

    @classmethod
    def problem(cls, status: int, detail: str) -> Tuple[int, bytes]:
        """Return the problem details of a refusal."""
        return cls.content(status, {"title": http.client.responses[status], "status": status, "detail": detail})

    def description(self, seed: int, status: str) -> Dict[str, Any]:
        """Return the service's description of a job."""
        path = f"/api/v1/pylpg/{self.VERSION}/simulations/job-{seed}"
        described: Dict[str, Any] = {"job_id": f"job-{seed}", "status": status, "links": {"self": path, "result": f"{path}/result"}}
        if status == "failed":
            described["error"] = self.jobs[seed].error
        elif status != "completed":
            described.update(queue_position=3, workers_active=0)
        return described

    def submit(self, calcspec: Dict[str, Any]) -> Tuple[int, bytes]:
        """Take a calcspec: ``202`` for a new job, ``200`` for one computed before, or the scripted refusal."""
        self.submitted.append(calcspec)
        seed = calcspec["CalcSpec"]["RandomSeed"]
        job = self.jobs.setdefault(seed, ScriptedJob())
        if job.refused_with is not None:
            return self.problem(job.refused_with, f"the calcspec of seed {seed} is refused")
        if job.cached:
            return self.content(200, {**self.description(seed, "failed" if job.error else "completed"), "cached": True, **job.submission})
        return self.content(202, {**self.description(seed, "waiting"), **job.submission})

    def status_of(self, seed: int) -> Tuple[int, bytes]:
        """Tell how far a job is, as its script says."""
        job = self.jobs[seed]
        time.sleep(job.asking_takes_in_seconds)
        if job.asking_answers is not None:
            return self.problem(job.asking_answers, f"job-{seed} waited 30 minutes for a worker")
        self.polls[seed] = self.polls.get(seed, 0) + 1
        if job.polls_until_it_ends is None or self.polls[seed] < job.polls_until_it_ends:
            return self.content(200, {**self.description(seed, "running"), **job.description})
        return self.content(200, {**self.description(seed, "failed" if job.error else "completed"), **job.description})

    def result(self, seed: int, query: str) -> Tuple[int, bytes]:
        """Give a job's zip or its manifest. The zip holds the files the request names, and one the reader does not read."""
        job = self.jobs[seed]
        folder = self.folder / f"job-{seed}"
        SyntheticResultFolder.write(folder)
        requested = next(request["ResultFiles"] for request in self.submitted if request["CalcSpec"]["RandomSeed"] == seed)
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            for path in sorted(path for path in folder.rglob("*") if path.is_file()):
                name = path.relative_to(folder).as_posix()
                if name not in job.files_left_out and any(fnmatch.fnmatchcase(name, pattern) for pattern in requested):
                    archive.writestr(zipfile.ZipInfo(name), path.read_bytes())
            archive.writestr(zipfile.ZipInfo("Results.HH1/TransportationDeviceStates.json"), "[]")
        zipped = packed.getvalue()
        if query != "type=manifest":
            return 200, zipped
        manifest = {"lpg_version": self.lpg_version, "random_seed": seed, "results_zip": {"sha256": hashlib.sha256(zipped).hexdigest()}}
        return self.content(200, {**manifest, **job.manifest})

    @staticmethod
    @contextlib.contextmanager
    def socket_path() -> Iterator[str]:
        """Yield a free path for a Unix socket in a short folder of its own: the path may have at most 107 characters."""
        with tempfile.TemporaryDirectory() as folder:
            yield str(pathlib.Path(folder) / "backend.sock")

    @contextlib.contextmanager
    def running(self, server_class: Any, address: Any) -> Iterator[Any]:
        """Serve the stand-in in a thread of its own until the block ends."""
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            """Hands every request to the stand-in."""

            def respond(self) -> None:
                """Answer one request; the names of the methods below are the base class's."""
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                status, content = service.answer(self.command, self.path, self.headers.get("X-Api-Key"), body)
                ahead = service.disturbances.get(service.name_of(self.command, self.path), [])
                disturbance = ahead.pop(0) if ahead else None
                if disturbance is Disturbance.DROPPED:
                    return
                if disturbance is Disturbance.BAD_GATEWAY:
                    status, content = service.problem(502, "the backend is starting")
                if disturbance is Disturbance.GATEWAY_TIMEOUT:
                    status, content = service.problem(504, "the backend is busy")
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                if service.redirects_to is not None and 300 <= status < 400:
                    self.send_header("Location", service.redirects_to)
                self.end_headers()
                self.wfile.write(content[: len(content) // 2] if disturbance is Disturbance.CUT else content)

            do_GET = respond  # noqa: N815  # the name the base class calls
            do_POST = respond  # noqa: N815  # likewise

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002  # BaseHTTPRequestHandler names this parameter 'format'
                """Print nothing."""

            def address_string(self) -> str:
                """A Unix socket has no client address."""
                return "client"

        with server_class(address, Handler) as server:
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
            try:
                yield server
            finally:
                server.shutdown()

    @contextlib.contextmanager
    def install(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[PylpgServiceSource]:
        """Run the stand-in and yield a source that talks to it, with the key set and no time spent waiting.

        Args:
            monkeypatch: pytest's monkeypatch fixture.

        Yields:
            PylpgServiceSource: the source.
        """
        monkeypatch.setattr(PylpgServiceSource, "POLL_INTERVAL_IN_SECONDS", 0.001)
        monkeypatch.setattr(LpgServiceClient, "PAUSES_BEFORE_REPEATS_IN_SECONDS", (0.001, 0.002, 0.003))
        if self.over_socket:
            monkeypatch.delenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, raising=False)
            with self.socket_path() as path, self.running(socketserver.ThreadingUnixStreamServer, path):
                yield PylpgServiceSource(LpgServiceClient(f"unix://{path}"))
            return
        monkeypatch.setenv(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE, self.KEY)
        with self.running(http.server.ThreadingHTTPServer, ("127.0.0.1", 0)) as server:
            port = server.server_address[1]
            monkeypatch.setattr(
                LpgServiceClient, "connection", lambda client, timeout_in_seconds: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_in_seconds)
            )
            yield PylpgServiceSource(LpgServiceClient(self.HTTPS_ADDRESS))
