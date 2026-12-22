"""LoadProfileGenerator households computed by the backend's pylpg service: the HTTP client and the profile source.

The service runs a calcspec on the backend's workers and answers with a zip of the LoadProfileGenerator's result files
(renovisorissues #146, the backend's client guide). It caches by the calcspec, so a household computed once for anybody is
a download afterwards. :class:`PylpgServiceSource` stands beside :class:`hisim.lpg.sources.LocalPylpgSource` and hands over
the same files; ``SimulationParameters.lpg_source`` chooses between them (``roadmap/preparation_phase_spec.md`` §4.7).

Two rules hold throughout:

- **No fallback.** Whatever goes wrong raises :class:`LpgServiceError`. Nothing is computed locally instead, because a run
  that quietly takes minutes per household, or another release's profile, hides the fault.
- **The key stays in the environment.** :class:`LpgServiceClient` reads it for each request, sends it only over
  ``https`` in the ``X-Api-Key`` header, keeps it in no attribute, and blanks it out of every answer it reads.
"""

import contextlib
import fnmatch
import hashlib
import http.client
import json
import os
import socket
import ssl
import tempfile
import time
import urllib.parse
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, Generator, Iterator, List, Optional, Sequence, Set, Tuple, TypeVar, cast

from pylpg import lpg_execution

from hisim import log
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.result_files import LpgResultFileNames, LpgResultFiles
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.workspace import PylpgWorkspace

AnswerT = TypeVar("AnswerT")


class LpgServiceError(RuntimeError):
    """The pylpg service could not deliver what was asked of it: the message says which request failed and why.

    ``status`` is the HTTP status of the service's answer, ``None`` where the failure is not one (no connection, a failed
    LoadProfileGenerator job, a damaged download). ``may_pass`` says that the same request may succeed a little later: the
    connection broke, or the proxy in front of the service did not reach it.
    """

    def __init__(self, message: str, status: Optional[int] = None, may_pass: bool = False) -> None:
        """Builds the error.

        Args:
            message: what failed and why.
            status: the HTTP status, if the service answered with one.
            may_pass: whether the same request may succeed a little later.
        """
        super().__init__(message)
        self.status = status
        self.may_pass = may_pass


class UnixSocketConnection(http.client.HTTPConnection):
    """An HTTP connection over a Unix socket, the way out a RenoVisor worker gives a container without a network."""

    def __init__(self, socket_path: str, timeout: float) -> None:
        """Remember the socket; the connection opens with the first request.

        Args:
            socket_path: the path of the socket.
            timeout: how long to wait for an answer, in seconds.
        """
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        """Open the connection to the socket."""
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


@dataclass(frozen=True)
class ServiceAnswer:
    """The status and the decoded JSON object of one answer of the service."""

    status: int
    content: Dict[str, Any]


class LpgServiceClient:
    """Sends single requests to the pylpg service and turns everything but a success into an :class:`LpgServiceError`.

    Example: ``LpgServiceClient("https://its11205.its.kfa-juelich.de/renoapi").get("/api/v1/pylpg/versions")``
    gives the service's versions and channels. Over ``https`` the key of :attr:`KEY_ENVIRONMENT_VARIABLE` goes with every
    request; over ``unix`` (``unix:///run/renovisor/backend.sock``) none does, because the worker adds its own.

    A ``GET`` that breaks off is repeated after each of :attr:`PAUSES_BEFORE_REPEATS_IN_SECONDS`, because it changes nothing on
    the service. A ``POST`` is sent once: when its answer is lost, nobody knows whether it made a new job.
    """

    #: The environment variable that holds the key. It is read for each request and stored nowhere.
    KEY_ENVIRONMENT_VARIABLE: ClassVar[str] = "RENOVISOR_LPG_KEY"

    #: What stands in place of the key in an answer that repeats it.
    BLANKED_KEY: ClassVar[str] = "<RENOVISOR_LPG_KEY>"

    #: How long one request waits for the service, in seconds; the value of the backend's guide.
    REQUEST_TIMEOUT_IN_SECONDS: ClassVar[float] = 300.0

    #: The pauses before a ``GET`` that broke off is sent again, in seconds: one repeat for each. Together they outlast a
    #: restart of the backend of about a minute.
    PAUSES_BEFORE_REPEATS_IN_SECONDS: ClassVar[Tuple[float, ...]] = (5.0, 20.0, 60.0)

    #: How much of an answer is read at once, in bytes.
    PIECE_IN_BYTES: ClassVar[int] = 1024 * 1024

    #: How much of an answer an error message quotes, in characters.
    QUOTED_CHARACTERS: ClassVar[int] = 600

    #: What to do about a status the service gives a meaning of its own.
    ADVICE: ClassVar[Dict[int, str]] = {
        401: f"The key in {KEY_ENVIRONMENT_VARIABLE} is unknown or revoked; the backend's admin hands out LPG keys.",
        403: f"The key in {KEY_ENVIRONMENT_VARIABLE} is not an LPG key.",
        404: "The service knows no such version or job.",
        410: "The service has retired this pylpg version.",
        503: "The pylpg engine is switched off on this server.",
    }

    def __init__(self, address: str) -> None:
        """Bind the client to the service's address; nothing is sent yet.

        Args:
            address: ``https://host/prefix`` or ``unix:///path/of/the.sock`` (``SimulationParameters.lpg_service_address``,
                which refuses any other form).

        Raises:
            ValueError: for another scheme. Plain ``http`` would send the key unencrypted.
        """
        parts = urllib.parse.urlsplit(address)
        if parts.scheme not in ("https", "unix"):
            raise ValueError(f"The pylpg service is reached over https or unix, not over {parts.scheme!r}.")
        self.uses_socket = parts.scheme == "unix"
        self.host = parts.netloc
        #: The socket's path, or the path every request's path is appended to.
        self.base_path = parts.path if self.uses_socket else parts.path.rstrip("/")

    def key(self) -> str:
        """Return the key from the environment, or refuse a missing or unusable one without repeating it.

        Raises:
            LpgServiceError: if the variable is unset or empty, or holds a character that cannot be in a key (a line
                break or a blank from copying, say), which ``http.client`` would quote in an error of its own.
        """
        key = os.environ.get(self.KEY_ENVIRONMENT_VARIABLE, "")
        if not key:
            raise LpgServiceError(
                f"The pylpg service needs a key, and {self.KEY_ENVIRONMENT_VARIABLE} is not set. Set it in the environment or "
                "in the .env file, or let the households be computed locally (lpg_source: LOCAL_PYLPG)."
            )
        if not all("!" <= character <= "~" for character in key):
            raise LpgServiceError(f"{self.KEY_ENVIRONMENT_VARIABLE} holds a blank, a line break or a non-ASCII character, so it is no key.")
        return key

    def without_key(self, text: str) -> str:
        """Return a text of the service with the key, should it repeat it, replaced by :attr:`BLANKED_KEY`."""
        key = os.environ.get(self.KEY_ENVIRONMENT_VARIABLE, "")
        return text.replace(key, self.BLANKED_KEY) if key else text

    def connection(self) -> http.client.HTTPConnection:
        """Return a new, unopened connection; the service takes one request per connection."""
        if self.uses_socket:
            return UnixSocketConnection(self.base_path, self.REQUEST_TIMEOUT_IN_SECONDS)
        return http.client.HTTPSConnection(self.host, timeout=self.REQUEST_TIMEOUT_IN_SECONDS)

    @contextlib.contextmanager
    def answer_to(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Iterator[http.client.HTTPResponse]:
        """Send one request and hand over its answer, which is read inside the block, if it is a success.

        A redirect is not followed: the key goes to the configured host only.

        Args:
            method: ``GET`` or ``POST``.
            path: the request's path below the service's address.
            body: the JSON object to send, if any.

        Yields:
            http.client.HTTPResponse: the unread answer, its status 200 to 299.

        Raises:
            LpgServiceError: if there is no answer in time, the connection breaks, or the status is no success.
        """
        headers = {"User-Agent": "hisim-lpg-client"}
        if not self.uses_socket:
            headers["X-Api-Key"] = self.key()
        if body is not None:
            headers["Content-Type"] = "application/json"
        with contextlib.closing(self.connection()) as connection:
            try:
                connection.request(
                    method,
                    path if self.uses_socket else self.base_path + path,
                    body=None if body is None else json.dumps(body).encode("utf-8"),
                    headers=headers,
                )
                answer = connection.getresponse()
            except (OSError, http.client.HTTPException) as error:
                raise self.no_answer(method, path, error) from error
            if not 200 <= answer.status < 300:
                raise self.refusal(method, path, answer.status, b"".join(self.pieces_of(answer, method, path)))
            yield answer

    def pieces_of(self, answer: http.client.HTTPResponse, method: str, path: str) -> Iterator[bytes]:
        """Read an answer piece by piece, so that a broken connection is told apart from a disk that cannot take the pieces.

        Args:
            answer: the unread answer.
            method: the request's method, for the error.
            path: the request's path, likewise.

        Yields:
            bytes: the next piece.

        Raises:
            LpgServiceError: if the connection breaks, the next piece does not come in time or the answer ends early.
        """
        while True:
            try:
                piece = answer.read(self.PIECE_IN_BYTES)
                if not piece and answer.length:
                    # http.client takes a connection closed in the middle for the end of the answer.
                    raise http.client.IncompleteRead(b"", answer.length)
            except (OSError, http.client.HTTPException) as error:
                raise self.no_answer(method, path, error) from error
            if not piece:
                return
            yield piece

    @staticmethod
    def no_answer(method: str, path: str, error: Exception) -> LpgServiceError:
        """Return the error for a request the service did not answer, or not to the end.

        It may pass, unless the server showed a certificate this machine does not trust.
        """
        return LpgServiceError(
            f"{method} {path}: the pylpg service gave no complete answer ({type(error).__name__}: {error}). Jobs already "
            "submitted go on there, and a new run finds their results.",
            may_pass=not isinstance(error, ssl.SSLCertVerificationError),
        )

    def repeated(self, get: Callable[[], AnswerT], until: Optional[float] = None) -> AnswerT:
        """Return the result of a ``GET``, sending it again while its failure may pass and pauses are left.

        Example: with the pauses 5, 20 and 60 s a request whose first two attempts break off is answered by the third,
        25 s later. A refusal, a ``504`` or a wrong key among them, is raised at once.

        Args:
            get: sends the request once.
            until: the moment (``time.monotonic``) after which nothing is sent again, or ``None``.

        Returns:
            AnswerT: what ``get`` returns.

        Raises:
            LpgServiceError: the failure of the last attempt.
        """
        for number, pause in enumerate(self.PAUSES_BEFORE_REPEATS_IN_SECONDS, start=1):
            try:
                return get()
            except LpgServiceError as error:
                if not error.may_pass or (until is not None and time.monotonic() + pause >= until):
                    raise
                log.warning(self.without_key(f"{error} Asking again in {pause:g} s ({number} of {len(self.PAUSES_BEFORE_REPEATS_IN_SECONDS)})."))
            time.sleep(pause)
        return get()

    def refusal(self, method: str, path: str, status: int, content: bytes) -> LpgServiceError:
        """Return the error for an answer that is no success: the request, the status, the service's words and what to do.

        Args:
            method: the request's method.
            path: the request's path.
            status: the answer's status.
            content: the answer's body, normally the problem details as JSON.

        Returns:
            LpgServiceError: the error, not raised.
        """
        words = self.without_key(content.decode("utf-8", errors="replace"))[: self.QUOTED_CHARACTERS]
        advice = self.ADVICE.get(status, "")
        return LpgServiceError(
            f"{method} {path}: the pylpg service answered {status}: {words or '(no text)'}{' ' + advice if advice else ''}",
            status,
            may_pass=status == http.client.BAD_GATEWAY,
        )

    def get(self, path: str, until: Optional[float] = None) -> Dict[str, Any]:
        """Ask for a JSON object, again if the connection breaks (:meth:`repeated`), and return it with the key blanked out.

        Args:
            path: the request's path.
            until: the moment (``time.monotonic``) after which the request is not sent again, or ``None``.

        Returns:
            Dict[str, Any]: the object.

        Raises:
            LpgServiceError: as :meth:`send`, for the last attempt.
        """
        return self.repeated(lambda: self.send("GET", path).content, until)

    def send(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> ServiceAnswer:
        """Send one request once and return its status and JSON object, the key blanked out.

        Args:
            method: the request's method.
            path: the request's path.
            body: the JSON object to send, if any.

        Returns:
            ServiceAnswer: the answer.

        Raises:
            LpgServiceError: as :meth:`answer_to`, or if the answer is not a JSON object.
        """
        with self.answer_to(method, path, body) as answer:
            text = self.without_key(b"".join(self.pieces_of(answer, method, path)).decode("utf-8", errors="replace"))
        try:
            content = json.loads(text)
        except ValueError:
            content = None
        if not isinstance(content, dict):
            raise LpgServiceError(f"{method} {path}: the pylpg service answered no JSON object: {text[: self.QUOTED_CHARACTERS]}")
        return ServiceAnswer(answer.status, content)

    def download(self, path: str, target: Path) -> str:
        """Stream the answer of a ``GET`` into a file and return the sha256 of what arrived; a download that breaks off starts anew.

        Args:
            path: the request's path.
            target: the file to write.

        Returns:
            str: the hexadecimal digest.

        Raises:
            LpgServiceError: as :meth:`answer_to`, for the last attempt.
        """
        return self.repeated(lambda: self.download_once(path, target))

    def download_once(self, path: str, target: Path) -> str:
        """Stream the answer of a ``GET`` into a file, replacing what is there, and return the sha256 of what arrived."""
        digest = hashlib.sha256()
        with self.answer_to("GET", path) as answer, open(target, "wb") as file:
            for piece in self.pieces_of(answer, "GET", path):
                digest.update(piece)
                file.write(piece)
        return digest.hexdigest()


@dataclass
class ServiceJob:
    """One calcspec at the service: where its job is, what the service last said about it, and why it failed."""

    #: The household of the job.
    calcspec: LpgCalcSpec
    #: The service's last description of the job: ``job_id``, ``status``, ``links``, ``error`` and so on.
    description: Dict[str, Any]
    #: Why the job delivers nothing, or an empty string.
    failure: str = ""

    @property
    def is_open(self) -> bool:
        """Whether the job still waits or runs."""
        return not self.failure and self.description.get("status") not in ("completed", "failed")

    @property
    def household(self) -> str:
        """The household and its seed, as messages name the job."""
        return f"{self.calcspec.household.name} (seed {self.calcspec.random_seed})"

    def link(self, name: str) -> str:
        """Return one of the job's links, a path on the service.

        Raises:
            LpgServiceError: if the service gave no such link, or one that is not a path.
        """
        link = (self.description.get("links") or {}).get(name)
        if not isinstance(link, str) or not link.startswith("/"):
            raise LpgServiceError(f"The pylpg service describes the job of {self.household} without the path of its {name!r}: {link!r}.")
        return link

    def reported_failure(self) -> str:
        """Return the service's reason for a failed job, and whether asking again can help.

        The LoadProfileGenerator is deterministic, so the service answers a failed job from its cache; only an
        ``infrastructure_error`` (a worker that crashed or was lost) is computed again.
        """
        error = self.description.get("error") or {}
        kind = error.get("type", "no error type")
        again = "a new run submits it again" if kind == "infrastructure_error" else "the same request fails again"
        return f"{kind}: {error.get('message', 'no message')} (job {self.description.get('job_id')}; {again})"


class PylpgServiceSource:
    """Computes households on the backend's pylpg service: submits every calcspec, waits for all, then downloads each.

    It hands over the same files as :class:`hisim.lpg.sources.LocalPylpgSource`, from the same request. A profile belongs to
    the LoadProfileGenerator release its calcspec names, so a service that runs another release is refused before anything is
    submitted. Failed jobs are reported together once every job has ended; none is submitted again or computed locally.
    """

    #: The source's name, as the store's count of newly computed profiles records it.
    NAME: ClassVar[str] = "PYLPG_SERVICE"

    #: Logged beside a failure of the source, never in place of it.
    FAILURE_GUIDANCE: ClassVar[str] = (
        "Occupancy profile could not be obtained from the pylpg service; the underlying error follows this message.\n"
        "Nothing was computed locally instead. To compute the households on this machine, minutes each, set\n"
        "lpg_source: LOCAL_PYLPG in the simulation parameters."
    )

    #: The routes of the pylpg engine.
    ROUTE: ClassVar[str] = "/api/v1/pylpg"

    #: The channel whose pylpg version computes the households.
    CHANNEL: ClassVar[str] = "prod"

    #: How long to wait between two rounds of asking for the open jobs, in seconds.
    POLL_INTERVAL_IN_SECONDS: ClassVar[float] = 5.0

    #: How long to wait for all jobs of a batch, in seconds. A little more than the 30 minutes after which the
    #: worker's socket answers 504, so that the service's own reason is what a run reports.
    DEADLINE_IN_SECONDS: ClassVar[float] = 2100.0

    def __init__(self, client: LpgServiceClient) -> None:
        """Bind the source to a client.

        Args:
            client: the client of the service.
        """
        self.client = client
        #: The calcspecs of the last batch the service had to compute: a new job, not one it had cached (D6).
        self.newly_computed: List[LpgCalcSpec] = []

    @contextlib.contextmanager
    def result_files_of(self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> Iterator[Iterator[LpgResultFiles]]:
        """Hand over the paths of each calcspec's result files in turn, in the order of the calcspecs.

        Asking for the first submits every calcspec and waits for all of them. Each household is downloaded when its files
        are asked for and deleted when the next is asked for or the block ends, so one household is on disk at a time.

        Args:
            calcspecs: the households to compute.
            cache_directory: the cache directory the files are unpacked below.

        Yields:
            Iterator[LpgResultFiles]: one set of paths per calcspec.
        """
        self.newly_computed = []
        with contextlib.closing(self.files_one_calcspec_at_a_time(calcspecs, cache_directory)) as result_files:
            yield result_files

    def files_one_calcspec_at_a_time(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Generator[LpgResultFiles, None, None]:
        """Submit the calcspecs, wait for every job, and yield one household's files after the other.

        Args:
            calcspecs: the households to compute.
            cache_directory: the cache directory the files are unpacked below.

        Yields:
            LpgResultFiles: the paths of one calcspec's result files.
        """
        version = self.version_for({calcspec.lpg_release for calcspec in calcspecs})
        jobs = [self.submitted(version, calcspec) for calcspec in calcspecs]
        self.wait_for(jobs)
        # Beside the working directories of local runs: the CI cache keeps neither.
        root = PylpgWorkspace.work_root(cache_directory)
        root.mkdir(parents=True, exist_ok=True)
        for job in jobs:
            with tempfile.TemporaryDirectory(prefix="service_", dir=root) as folder:
                self.fetch(job, Path(folder))
                yield LpgResultFileNames.in_folder(folder)

    def version_for(self, releases: Set[str]) -> str:
        """Return the pylpg version of :attr:`CHANNEL`, if it runs the release the calcspecs name.

        Example: ``version_for({"LPG11.0.0"})`` gives ``"pylpg-20261221-1"``, whose ``lpg_version`` is ``11.0.0``.

        Args:
            releases: the LoadProfileGenerator releases the calcspecs name, one in every real batch.

        Returns:
            str: the version's name.

        Raises:
            LpgServiceError: if the channel names no version or the version runs another release. The profiles would be
                filed under a release that did not compute them.
        """
        version = (self.client.get(f"{self.ROUTE}/versions").get("channels") or {}).get(self.CHANNEL)
        if not isinstance(version, str) or not version:
            raise LpgServiceError(f"The pylpg service names no version for its channel {self.CHANNEL!r}.")
        release = f"LPG{self.client.get(f'{self.ROUTE}/{version}/measures').get('lpg_version')}"
        if releases != {release}:
            raise LpgServiceError(
                f"The pylpg service's version {version} runs {release}, but the households ask for {', '.join(sorted(releases))}, "
                "the release of the installed pylpg. Nothing was submitted. Install the pylpg that has the service's release, or "
                "compute the households locally (lpg_source: LOCAL_PYLPG)."
            )
        return version

    @staticmethod
    def request_json_of(calcspec: LpgCalcSpec) -> Dict[str, Any]:
        """Return a calcspec's request as the service takes it: the local source's request without this machine's paths.

        Example: the request of CHR01 holds ``House`` and ``CalcSpec`` with ``RandomSeed``, ``StartDate`` and ``EndDate``, but
        neither ``PathToDatabase`` nor ``CalcSpec.OutputDirectory``, which the service sets itself.

        Args:
            calcspec: the household.

        Returns:
            Dict[str, Any]: the JSON object of the request.
        """
        # Not constructed: the constructor would download the binaries, which this source does without. The default
        # settings read only the directory they name the database in, and that name is dropped below.
        executor = lpg_execution.LPGExecutor.__new__(lpg_execution.LPGExecutor)
        executor.calculation_src_directory = Path()
        with contextlib.redirect_stdout(None):
            request = LocalPylpgSource.request_of(executor, calcspec)
        # The dataclass_json decorator adds to_json, which pylpg's type information does not show.
        content: Dict[str, Any] = json.loads(cast(Any, request).to_json())
        del content["PathToDatabase"]
        del content["CalcSpec"]["OutputDirectory"]
        return content

    def submitted(self, version: str, calcspec: LpgCalcSpec) -> ServiceJob:
        """Submit one calcspec and return its job, counting it if the service has to compute it.

        A calcspec the service refuses (``400``) or has no time for (``504``) is a failed job, reported with the others. Any other
        failure concerns every request, a wrong key for one, and is raised at once.

        A submission is sent once, also when its answer is lost. The service would give the same job again (the backend's
        guide, §1: "Submitting the same request again while it waits or runs gives the same job"), but the repeat's answer
        does not say whether the lost one had made the job new, and the cap of a CI run counts the new ones.

        Args:
            version: the pylpg version.
            calcspec: the household.

        Returns:
            ServiceJob: the job.
        """
        try:
            answer = self.client.send("POST", f"{self.ROUTE}/{version}/simulations", {"parameters": self.request_json_of(calcspec)})
        except LpgServiceError as error:
            if error.status not in (400, 504):
                raise
            return ServiceJob(calcspec, {}, failure=str(error))
        job = ServiceJob(calcspec, answer.content)
        if answer.status == http.client.ACCEPTED:
            self.newly_computed.append(calcspec)
        log.information(
            f"LPG service: {job.household} is job {answer.content.get('job_id')}, "
            f"{'to be computed' if answer.status == http.client.ACCEPTED else 'computed before'}."
        )
        return job

    def wait_for(self, jobs: Sequence[ServiceJob]) -> None:
        """Ask for the open jobs until every one has ended, then raise one error if any failed or did not end in time.

        A ``504`` for a job is its failure, as the service gave up on it. No failure stops the wait for the others, so a new
        run after the fix finds them computed.

        Args:
            jobs: the jobs of the batch.

        Raises:
            LpgServiceError: listing every household without a result and its reason; or at once if the service cannot be
                asked.
        """
        end = time.monotonic() + self.DEADLINE_IN_SECONDS
        while any(job.is_open for job in jobs) and time.monotonic() < end:
            time.sleep(self.POLL_INTERVAL_IN_SECONDS)
            for job in jobs:
                if job.is_open:
                    self.update(job, end)
        failed = [(job, self.failure_of(job)) for job in jobs]
        listed = "; ".join(f"{job.household}: {reason}" for job, reason in failed if reason)
        if listed:
            raise LpgServiceError(f"The pylpg service delivers no profile for {sum(1 for _job, reason in failed if reason)} of {len(jobs)} households: {listed}")

    def update(self, job: ServiceJob, end: float) -> None:
        """Ask the service how a job stands.

        Args:
            job: the open job, which gets the new description, or its failure if the service answers ``504``.
            end: the moment the wait for the batch ends (``time.monotonic``), after which nothing is asked again.

        Raises:
            LpgServiceError: for any other answer that is no success.
        """
        try:
            description = self.client.get(job.link("self"), end)
        except LpgServiceError as error:
            if error.status != http.client.GATEWAY_TIMEOUT:
                raise
            job.failure = str(error)
            return
        job.description = {**job.description, **description}

    def failure_of(self, job: ServiceJob) -> str:
        """Return why a job delivers nothing, or an empty string for a completed one.

        Args:
            job: the job, after the wait.

        Returns:
            str: the refusal, the service's reason, or that the job did not end within :attr:`DEADLINE_IN_SECONDS`.
        """
        if job.failure:
            return job.failure
        if job.is_open:
            seen = {name: job.description.get(name) for name in ("status", "queue_position", "workers_active")}
            return (
                f"not ended after {self.DEADLINE_IN_SECONDS:g} s ({', '.join(f'{name} {value}' for name, value in seen.items())}; "
                f"job {job.description.get('job_id')}, which goes on there)"
            )
        return job.reported_failure() if job.description.get("status") == "failed" else ""

    def fetch(self, job: ServiceJob, folder: Path) -> None:
        """Download a completed job's zip, check it against its manifest and unpack the files the reader reads.

        Args:
            job: the completed job.
            folder: the empty folder the files go to, laid out like the LoadProfileGenerator's result folder.

        Raises:
            LpgServiceError: if the zip is not the manifest's, was computed by another release or with another seed than
                the calcspec states, or lacks a required file.
        """
        archive = folder / "results.zip"
        manifest = self.client.get(f"{job.link('result')}?type=manifest")
        digest = self.client.download(job.link("result"), archive)
        expected = {
            "the zip's sha256": ((manifest.get("results_zip") or {}).get("sha256"), digest),
            "the LoadProfileGenerator release": (f"LPG{manifest.get('lpg_version')}", job.calcspec.lpg_release),
            "the random seed": (manifest.get("random_seed"), job.calcspec.random_seed),
        }
        for what, (stated, right) in expected.items():
            if stated != right:
                raise LpgServiceError(
                    f"The pylpg service's result for {job.household} is not the one asked for: its manifest states {stated!r} as {what}, not {right!r} "
                    f"(job {job.description.get('job_id')})."
                )
        try:
            self.unpack(archive, folder)
        except (zipfile.BadZipFile, OSError) as error:
            raise LpgServiceError(f"The pylpg service's result for {job.household} cannot be unpacked: {type(error).__name__}: {error}") from error
        missing = [name for name in LpgResultFileNames.required() if not (folder / name).is_file()]
        if missing:
            raise LpgServiceError(f"The pylpg service's result for {job.household} lacks {', '.join(missing)} (job {job.description.get('job_id')}).")
        log.information(f"LPG service: the result of {job.household} is downloaded.")

    @classmethod
    def unpack(cls, archive: Path, folder: Path) -> None:
        """Unpack the files the reader reads and delete the archive.

        A household with a car has 3.5 GB of result files, of which the reader reads 0.1 GB, so the others stay packed.

        Args:
            archive: the zip.
            folder: the folder the files go to.
        """
        with zipfile.ZipFile(archive) as packed:
            for name in packed.namelist():
                if cls.is_read(name):
                    packed.extract(name, folder)
        archive.unlink()

    @staticmethod
    def is_read(name: str) -> bool:
        """Return whether the reader reads a file of the result folder.

        Example: ``Results/SumProfiles.HH1.Electricity.csv`` and ``Results/Carstate.Car 2, 22kW.HH1.json`` are read,
        ``Results.HH1/TransportationDeviceStates.json`` is not.

        Args:
            name: the file's path in the result folder.

        Returns:
            bool: whether it is one of the files :class:`hisim.lpg.result_files.LpgResultFileNames` names.
        """
        patterns: Tuple[str, ...] = (
            LpgResultFileNames.CAR_STATES_PATTERN,
            LpgResultFileNames.CAR_LOCATIONS_PATTERN,
            LpgResultFileNames.DRIVING_DISTANCES_PATTERN,
        )
        return name in (*LpgResultFileNames.required(), LpgResultFileNames.FLEXIBILITY) or any(
            fnmatch.fnmatchcase(name, pattern) for pattern in patterns
        )
