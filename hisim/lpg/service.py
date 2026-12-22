"""LoadProfileGenerator households computed by the backend's pylpg service: the HTTP client and the profile source.

The service runs a calcspec on the backend's workers and answers with a zip of the LoadProfileGenerator's result files.
It caches by the calcspec, so a household computed once for anybody is
a download afterwards. :class:`PylpgServiceSource` stands beside :class:`hisim.lpg.sources.LocalPylpgSource` and hands over
the same files; ``SimulationParameters.lpg_source`` chooses between them.

Two rules hold throughout:

- **No fallback.** Whatever goes wrong raises :class:`LpgServiceError`. Nothing is computed locally instead, because a run
  that quietly takes minutes per household, or another release's profile, hides the fault.
- **The key stays in the environment.** :class:`LpgServiceClient` reads it for each request, sends it only over
  ``https`` in the ``X-Api-Key`` header, keeps it in no attribute, and blanks it out of every answer and error it reads.
"""

import contextlib
import fnmatch
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import tempfile
import time
import urllib.parse
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, Generator, Iterator, List, Optional, Sequence, Set, Tuple, TypeVar, Union, cast

from pylpg import lpg_execution

from hisim import log
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.result_files import LpgResultFileNames, LpgResultFiles
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.step import FailedRequest

AnswerT = TypeVar("AnswerT")


class LpgServiceError(RuntimeError):
    """The pylpg service could not deliver what was asked of it: the message says which request failed and why.

    ``may_pass`` says that the same request may succeed a little later: the connection broke, or the proxy in front of the
    service did not reach it or got no answer in time.
    """

    def __init__(self, message: str, may_pass: bool = False) -> None:
        """Builds the error.

        Args:
            message: what failed and why.
            may_pass: whether the same request may succeed a little later.
        """
        super().__init__(message)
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

    #: How much of a value an error message quotes, in characters.
    QUOTED_CHARACTERS: ClassVar[int] = 200

    status: int
    content: Dict[str, Any]

    @classmethod
    def object_in(cls, content: Dict[str, Any], name: str) -> Dict[str, Any]:
        """Return the JSON object an answer holds under a name, an empty one if the answer holds none.

        Example: ``object_in({"channels": {"prod": "pylpg-1"}}, "channels")`` gives ``{"prod": "pylpg-1"}``; with
        ``{"channels": ["pylpg-1"]}`` it is refused.

        Args:
            content: the answer, or an object in it.
            name: the name.

        Returns:
            Dict[str, Any]: the object.

        Raises:
            LpgServiceError: if something else stands there; the message quotes it.
        """
        value = content.get(name)
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise LpgServiceError(f"The pylpg service's answer holds no object under {name!r} but {cls.quoted(value)}.")
        return value

    @classmethod
    def word_in(cls, content: Dict[str, Any], name: str) -> str:
        """Return the word an answer holds under a name: a version, a status or a path, printable ASCII without a blank.

        Args:
            content: the answer, or an object in it.
            name: the name.

        Returns:
            str: the word.

        Raises:
            LpgServiceError: if there is none, or something that is no such word, which ``http.client`` could not send as
                part of a path either; the message quotes it.
        """
        value = content.get(name)
        if not isinstance(value, str) or not value or not all("!" <= character <= "~" for character in value):
            raise LpgServiceError(f"The pylpg service's answer holds no word under {name!r} but {cls.quoted(value)}.")
        return value

    @classmethod
    def quoted(cls, value: Any) -> str:
        """Return a value as an error message quotes it, cut to :attr:`QUOTED_CHARACTERS`."""
        return repr(value)[: cls.QUOTED_CHARACTERS]


class LpgServiceClient:
    """Sends single requests to the pylpg service and turns everything but a success into an :class:`LpgServiceError`.

    Example: ``LpgServiceClient("https://its11205.its.kfa-juelich.de/renoapi").call("GET", "/api/v1/pylpg/versions")``
    gives the service's versions and channels. Over ``https`` the key of :attr:`KEY_ENVIRONMENT_VARIABLE` goes with every
    request; over ``unix`` (``unix:///run/renovisor/backend.sock``) none does, because the worker adds its own.

    A request that breaks off is repeated after each of :attr:`PAUSES_BEFORE_REPEATS_IN_SECONDS`, a submission too: the service
    names a job by a hash of the engine, the version and the calcspec, so the same submission gives the same job.
    """

    #: The environment variable that holds the key. It is read for each request and stored nowhere.
    KEY_ENVIRONMENT_VARIABLE: ClassVar[str] = "RENOVISOR_LPG_KEY"

    #: What stands in place of the key in an answer that repeats it.
    BLANKED_KEY: ClassVar[str] = "<RENOVISOR_LPG_KEY>"

    #: How long one request waits for the service, in seconds; the value of the backend's guide.
    REQUEST_TIMEOUT_IN_SECONDS: ClassVar[float] = 300.0

    #: The pauses before a request that broke off is sent again, in seconds: one repeat for each. Together they outlast a
    #: restart of the backend of about a minute.
    PAUSES_BEFORE_REPEATS_IN_SECONDS: ClassVar[Tuple[float, ...]] = (5.0, 20.0, 60.0)

    #: How much of an answer is read at once, in bytes.
    PIECE_IN_BYTES: ClassVar[int] = 1024 * 1024

    #: How much of an answer an error message quotes, in characters.
    QUOTED_CHARACTERS: ClassVar[int] = 600

    #: The statuses with which a proxy says that it did not reach the service, or got no answer from it in time.
    STATUSES_OF_A_PROXY: ClassVar[Tuple[int, ...]] = (http.client.BAD_GATEWAY, http.client.GATEWAY_TIMEOUT)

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

    @classmethod
    def without_key(cls, text: str) -> str:
        r"""Return a text with the key of the environment, should the text repeat it, replaced by :attr:`BLANKED_KEY`.

        A JSON answer may hold a character of the key as an escape and a quoted address as a percent code, so each
        character is found in every spelling. Example: the key ``a"b`` is blanked in ``unknown key a\"b``, in
        ``unknown key a\u0022b`` and in ``/renoapi?key=a%22b``.

        Args:
            text: the text.

        Returns:
            str: the text without the key.
        """
        key = os.environ.get(cls.KEY_ENVIRONMENT_VARIABLE, "")
        spellings = (rf"(?:\\?{re.escape(character)}|(?i:\\u{ord(character):04x}|%{ord(character):02x}))" for character in key)
        return re.sub("".join(spellings), lambda _match: cls.BLANKED_KEY, text) if key else text

    def connection(self, timeout_in_seconds: float) -> http.client.HTTPConnection:
        """Return a new, unopened connection that waits so long for each answer; the service takes one request per connection."""
        if self.uses_socket:
            return UnixSocketConnection(self.base_path, timeout_in_seconds)
        return http.client.HTTPSConnection(self.host, timeout=timeout_in_seconds)

    @classmethod
    def timeout_in_seconds(cls, until: Optional[float]) -> float:
        """Return how long a request may wait for the service: :attr:`REQUEST_TIMEOUT_IN_SECONDS`, or the time left if that is less.

        Example: 40 s before ``until`` a request waits 40 s, not 300 s.

        Args:
            until: the moment (``time.monotonic``) the request must have ended, or ``None``.

        Returns:
            float: the time, in seconds.

        Raises:
            LpgServiceError: if no time is left.
        """
        if until is None:
            return cls.REQUEST_TIMEOUT_IN_SECONDS
        left_in_seconds = until - time.monotonic()
        if left_in_seconds <= 0:
            raise LpgServiceError("The time to wait for the pylpg service is over, so the request was not sent.")
        return min(cls.REQUEST_TIMEOUT_IN_SECONDS, left_in_seconds)

    @contextlib.contextmanager
    def answer_to(
        self, method: str, path: str, body: Optional[Dict[str, Any]] = None, until: Optional[float] = None
    ) -> Iterator[http.client.HTTPResponse]:
        """Send one request and hand over its answer, which is read inside the block, if it is a success.

        A redirect is not followed: the key goes to the configured host only.

        Args:
            method: ``GET`` or ``POST``.
            path: the request's path below the service's address.
            body: the JSON object to send, if any.
            until: the moment (``time.monotonic``) the wait for the answer ends at the latest, or ``None``.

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
        with contextlib.closing(self.connection(self.timeout_in_seconds(until))) as connection:
            failure: Optional[LpgServiceError] = None
            try:
                connection.request(
                    method,
                    path if self.uses_socket else self.base_path + path,
                    body=None if body is None else json.dumps(body).encode("utf-8"),
                    headers=headers,
                )
                answer = connection.getresponse()
            except (OSError, http.client.HTTPException) as error:
                failure = self.no_answer(method, path, error)
            if failure is not None:
                raise failure  # not in the except block, which would chain the cause and with it words that may repeat the key
            if not 200 <= answer.status < 300:
                raise self.refusal(method, path, answer.status, self.body_of_refusal(answer))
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
        failure: Optional[LpgServiceError] = None
        while failure is None:
            try:
                piece = answer.read(self.PIECE_IN_BYTES)
                if not piece and answer.length:
                    # http.client takes a connection closed in the middle for the end of the answer.
                    raise http.client.IncompleteRead(b"", answer.length)
            except (OSError, http.client.HTTPException) as error:
                failure = self.no_answer(method, path, error)
                continue
            if not piece:
                return
            yield piece
        raise failure  # not in the except block, as in answer_to

    @classmethod
    def body_of_refusal(cls, answer: http.client.HTTPResponse) -> bytes:
        """Return as much of an unsuccessful answer's body as arrives; the status says what went wrong, the body only explains it.

        Example: a ``401`` whose connection closes after half of the problem details gives that half, so that the error is
        still about the key and not about a broken connection.

        Args:
            answer: the unread answer.

        Returns:
            bytes: the body, or its beginning.
        """
        pieces: List[bytes] = []
        try:
            while piece := answer.read(cls.PIECE_IN_BYTES):
                pieces.append(piece)
        except (OSError, http.client.HTTPException):
            pass
        return b"".join(pieces)

    @classmethod
    def no_answer(cls, method: str, path: str, error: Exception) -> LpgServiceError:
        """Return the error for a request the service did not answer, or not to the end.

        The cause stands in the message, the key blanked out: ``http.client`` quotes a line it cannot read, and a server
        may repeat the key in it. The failure may pass, unless the server showed a certificate this machine does not trust.

        Args:
            method: the request's method.
            path: the request's path.
            error: what broke the request off.

        Returns:
            LpgServiceError: the error, not raised.
        """
        return LpgServiceError(
            cls.without_key(
                f"{method} {path}: the pylpg service gave no complete answer ({type(error).__name__}: {error}). Jobs already "
                "submitted go on there, and a new run finds their results."
            ),
            may_pass=not isinstance(error, ssl.SSLCertVerificationError),
        )

    def repeated(self, send: Callable[[], AnswerT], until: Optional[float] = None) -> AnswerT:
        """Return the result of a request, sending it again while its failure may pass and pauses are left.

        Example: with the pauses 5, 20 and 60 s a request whose first two attempts break off is answered by the third,
        25 s later. A refusal, a wrong key for one, is raised at once.

        Args:
            send: sends the request once.
            until: the moment (``time.monotonic``) after which nothing is sent again, or ``None``.

        Returns:
            AnswerT: what ``send`` returns.

        Raises:
            LpgServiceError: the failure of the last attempt.
        """
        for number, pause_in_seconds in enumerate(self.PAUSES_BEFORE_REPEATS_IN_SECONDS, start=1):
            try:
                return send()
            except LpgServiceError as error:
                if not error.may_pass or (until is not None and time.monotonic() + pause_in_seconds >= until):
                    raise
                log.warning(f"{error} Asking again in {pause_in_seconds:g} s ({number} of {len(self.PAUSES_BEFORE_REPEATS_IN_SECONDS)}).")
            time.sleep(pause_in_seconds)
        return send()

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
            may_pass=status in self.STATUSES_OF_A_PROXY,
        )

    def call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, until: Optional[float] = None) -> ServiceAnswer:
        """Send a request, again if it breaks off (:meth:`repeated`), and return the answer with the key blanked out.

        Args:
            method: the request's method.
            path: the request's path.
            body: the JSON object to send, if any.
            until: the moment (``time.monotonic``) the wait for the answer ends at the latest, or ``None``.

        Returns:
            ServiceAnswer: the status and the JSON object.

        Raises:
            LpgServiceError: as :meth:`call_once`, for the last attempt.
        """
        return self.repeated(lambda: self.call_once(method, path, body, until), until)

    def call_once(self, method: str, path: str, body: Optional[Dict[str, Any]], until: Optional[float]) -> ServiceAnswer:
        """Send one request once and return its status and JSON object, the key blanked out; the arguments are :meth:`call`'s.

        Raises:
            LpgServiceError: as :meth:`answer_to`, or if the answer is not a JSON object.
        """
        with self.answer_to(method, path, body, until) as answer:
            text = self.without_key(b"".join(self.pieces_of(answer, method, path)).decode("utf-8", errors="replace"))
        try:
            content = json.loads(text)
        except (ValueError, RecursionError):  # no JSON, or lists nested too deep to be read
            content = None
        if not isinstance(content, dict):
            raise LpgServiceError(f"{method} {path}: the pylpg service answered no JSON object: {text[: self.QUOTED_CHARACTERS]}")
        return ServiceAnswer(answer.status, content)

    def download(self, path: str, target: Path) -> str:
        """Stream the answer of a ``GET`` into a file and return the sha256 of what arrived; one that breaks off starts anew.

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
        link = ServiceAnswer.word_in(ServiceAnswer.object_in(self.description, "links"), name)
        if not link.startswith("/"):
            raise LpgServiceError(f"The pylpg service describes the job without the path of its {name!r}: {ServiceAnswer.quoted(link)}.")
        return link

    def reported_failure(self) -> str:
        """Return the service's reason for a failed job, and whether asking again can help.

        The LoadProfileGenerator is deterministic, so the service answers a failed job from its cache; only an
        ``infrastructure_error`` (a worker that crashed or was lost) is computed again.

        Raises:
            LpgServiceError: if the service gives the reason in no form it describes; the message quotes it.
        """
        error = ServiceAnswer.object_in(self.description, "error")
        kind = error.get("type", "no error type")
        again = "a new run submits it again" if kind == "infrastructure_error" else "the same request fails again"
        return f"{kind}: {error.get('message', 'no message')} (job {self.description.get('job_id')}; {again})"


class PylpgServiceSource:
    """Computes households on the backend's pylpg service: submits every calcspec, then downloads each once its job has ended.

    It hands over the same files as :class:`hisim.lpg.sources.LocalPylpgSource`, from the same request. A profile belongs to
    the LoadProfileGenerator release its calcspec names, so a service that runs another release is refused before anything is
    submitted. A household that fails is answered with its failure and the others are delivered all the same; none is
    submitted again or computed locally.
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

    #: The files the service packs into a household's zip, as paths of the result folder; ``*`` stands for any part of a file
    #: name. Without the list it packs everything, which fails a household with two cars on the service's limit of 190 MB.
    #: The list is part of the service's job id, so changing it has every household computed again. The two ``NoFlex``
    #: files of warm water and heat gains are not read yet; they are in it for the component that will run the flexible
    #: appliances (renovisorissues #146).
    REQUESTED_RESULT_FILES: ClassVar[Tuple[str, ...]] = (
        LpgResultFileNames.ELECTRICITY,
        LpgResultFileNames.ELECTRICITY_WITHOUT_FLEXIBLE_APPLIANCES,
        LpgResultFileNames.WARM_WATER,
        LpgResultFileNames.INNER_DEVICE_HEAT_GAINS,
        "Results/SumProfiles.NoFlex.HH1.Warm Water.csv",
        "Results/SumProfiles.NoFlex.HH1.Inner Device Heat Gains.csv",
        LpgResultFileNames.HIGH_ACTIVITY,
        LpgResultFileNames.LOW_ACTIVITY,
        LpgResultFileNames.FLEXIBILITY_EVENTS,
        LpgResultFileNames.CAR_LOCATIONS_PATTERN,
        LpgResultFileNames.DRIVING_DISTANCES_PATTERN,
    )

    #: The channel whose pylpg version computes the households.
    CHANNEL: ClassVar[str] = "prod"

    #: How long to wait between two rounds of asking for the open jobs, in seconds.
    POLL_INTERVAL_IN_SECONDS: ClassVar[float] = 5.0

    #: How long to wait for all jobs of a batch, in seconds, from the first request on; no question for a job outlasts it.
    #: The download of a job that ended in time is not bound by it. A little more than the 30 minutes after which the
    #: worker's socket answers 504, so that the service's own reason is what a run reports.
    DEADLINE_IN_SECONDS: ClassVar[float] = 2100.0

    def __init__(self, client: LpgServiceClient) -> None:
        """Bind the source to a client.

        Args:
            client: the client of the service.
        """
        self.client = client
        #: The calcspecs of the last batch the service had to compute: a new job, not one it had cached.
        self.newly_computed: List[LpgCalcSpec] = []

    @contextlib.contextmanager
    def result_files_of(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Iterator[Iterator[Union[LpgResultFiles, FailedRequest]]]:
        """Yield the answers to the calcspecs, in their order: the paths of a household's result files, or its failure.

        Taking the first answer submits every calcspec. Each household is waited for and downloaded when its answer is
        taken, and its files are deleted when the next answer is taken or the block ends, so one household is on disk at a
        time and the caller can save it before the wait for the next one goes on.

        Args:
            calcspecs: the households to compute.
            cache_directory: the cache directory the files are unpacked below.

        Yields:
            Iterator: per calcspec the paths of its result files, or its failure (:meth:`answer_of`).
        """
        self.newly_computed = []
        with contextlib.closing(self.answers_one_at_a_time(calcspecs, cache_directory)) as answers:
            yield answers

    def has_computed(self, calcspec: LpgCalcSpec) -> bool:
        """Return whether the service computed a calcspec for the last batch; one it had cached was computed before."""
        return calcspec in self.newly_computed

    def answers_one_at_a_time(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Generator[Union[LpgResultFiles, FailedRequest], None, None]:
        """Submit the calcspecs, then wait for one job after the other and yield its answer.

        A service without a usable version fails every household with that reason, and nothing is submitted. Without any
        calcspec the service is not contacted.

        Args:
            calcspecs: the households to compute.
            cache_directory: the cache directory the files are unpacked below.

        Yields:
            Union[LpgResultFiles, FailedRequest]: the paths of one calcspec's result files, or its failure.
        """
        if not calcspecs:
            return
        end = time.monotonic() + self.DEADLINE_IN_SECONDS
        try:
            version = self.version_for({calcspec.lpg_release for calcspec in calcspecs}, end)
        except LpgServiceError as error:
            jobs = [ServiceJob(calcspec, {}, failure=str(error)) for calcspec in calcspecs]
        else:
            jobs = [self.submitted(version, calcspec, end) for calcspec in calcspecs]
        # Beside the working directories of local runs: the CI cache keeps neither.
        root = PylpgWorkspace.work_root(cache_directory)
        root.mkdir(parents=True, exist_ok=True)
        for job in jobs:
            self.wait_for(job, jobs, end)
            with tempfile.TemporaryDirectory(prefix="service_", dir=root) as folder:
                yield self.answer_of(job, Path(folder))

    def answer_of(self, job: ServiceJob, folder: Path) -> Union[LpgResultFiles, FailedRequest]:
        """Download the result of a job that has ended and return the paths of its files, or the job's failure.

        Example: the service reports ``simulation_error`` for the second of three households; its answer is a
        ``FailedRequest`` naming the household and the service's reason, and the third is downloaded all the same.

        Args:
            job: the job, after the wait for it.
            folder: the empty folder the files go to.

        Returns:
            Union[LpgResultFiles, FailedRequest]: the paths, or the failure with its exception.
        """
        try:
            reason = self.failure_of(job)
            if reason:
                raise LpgServiceError(reason)
            self.fetch(job, folder)
        except (LpgServiceError, OSError) as error:  # an OSError is this machine's, a full disk for one
            return FailedRequest(f"{job.household}: {type(error).__name__}: {error}", error)
        return LpgResultFileNames.in_folder(str(folder))

    def version_for(self, releases: Set[str], end: float) -> str:
        """Return the pylpg version of :attr:`CHANNEL`, if it runs the release the calcspecs name.

        Example: ``version_for({"LPG11.0.0"}, end)`` gives ``"pylpg-20261221-1"``, whose ``lpg_version`` is ``11.0.0``.

        Args:
            releases: the LoadProfileGenerator releases the calcspecs name, one in every real batch.
            end: the moment (``time.monotonic``) the wait for the batch ends.

        Returns:
            str: the version's name.

        Raises:
            LpgServiceError: if the channel names no version or the version runs another release. The profiles would be
                filed under a release that did not compute them.
        """
        versions = self.client.call("GET", f"{self.ROUTE}/versions", until=end).content
        version = ServiceAnswer.word_in(ServiceAnswer.object_in(versions, "channels"), self.CHANNEL)
        measures = self.client.call("GET", f"{self.ROUTE}/{version}/measures", until=end).content
        release = f"LPG{measures.get('lpg_version')}"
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

        Example: the request of CHR01 holds ``House``, ``CalcSpec`` with ``RandomSeed``, ``StartDate`` and ``EndDate``, and
        ``ResultFiles``, the list :attr:`REQUESTED_RESULT_FILES`. It holds neither ``PathToDatabase`` nor
        ``CalcSpec.OutputDirectory``, which the service sets itself.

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
        content["ResultFiles"] = list(PylpgServiceSource.REQUESTED_RESULT_FILES)
        return content

    def submitted(self, version: str, calcspec: LpgCalcSpec, end: float) -> ServiceJob:
        """Submit one calcspec and return its job, counting it if the service has to compute it.

        A submission that fails is a failed job: its household is answered with the reason, and the others are submitted. One
        whose connection breaks is sent again (:meth:`LpgServiceClient.repeated`). If the lost one made the job and it ended
        before the repeat, the service answers that it was computed before, and it is counted as such.

        Args:
            version: the pylpg version.
            calcspec: the household.
            end: the moment (``time.monotonic``) the wait for the batch ends.

        Returns:
            ServiceJob: the job.
        """
        try:
            answer = self.client.call("POST", f"{self.ROUTE}/{version}/simulations", {"parameters": self.request_json_of(calcspec)}, end)
            ServiceAnswer.word_in(answer.content, "status")
        except LpgServiceError as error:
            return ServiceJob(calcspec, {}, failure=str(error))
        job = ServiceJob(calcspec, answer.content)
        if answer.status == http.client.ACCEPTED:
            self.newly_computed.append(calcspec)
        log.information(
            f"LPG service: {job.household} is job {answer.content.get('job_id')}, "
            f"{'to be computed' if answer.status == http.client.ACCEPTED else 'computed before'}."
        )
        return job

    def wait_for(self, job: ServiceJob, jobs: Sequence[ServiceJob], end: float) -> None:
        """Ask for the open jobs, round after round, until one of them has ended or the time for the batch is over.

        Every open job of the batch is asked for in each round, so that a job that ended in time is known to have, also
        when the wait for the one before it used up the time.

        Args:
            job: the job waited for.
            jobs: the jobs of the batch, this one among them.
            end: the moment (``time.monotonic``) the wait for the batch ends.
        """
        while job.is_open and time.monotonic() < end:
            time.sleep(self.POLL_INTERVAL_IN_SECONDS)
            for open_job in [one for one in jobs if one.is_open]:
                if time.monotonic() >= end:
                    return
                self.update(open_job, end)

    def update(self, job: ServiceJob, end: float) -> None:
        """Ask the service for a job's status once.

        Args:
            job: the open job, which gets the new description, or its failure if the service cannot be asked. It stays open
                if the answer did not come before the wait for the batch ended.
            end: the moment (``time.monotonic``) the wait for the batch ends.
        """
        try:
            answer = self.client.call("GET", job.link("self"), until=end)
            ServiceAnswer.word_in(answer.content, "status")
        except LpgServiceError as error:
            if time.monotonic() < end:
                job.failure = str(error)
            return
        job.description = {**job.description, **answer.content}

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
        manifest = self.client.call("GET", f"{job.link('result')}?type=manifest").content
        digest = self.client.download(job.link("result"), archive)
        expected = {
            "the zip's sha256": (ServiceAnswer.object_in(manifest, "results_zip").get("sha256"), digest),
            "the LoadProfileGenerator release": (f"LPG{manifest.get('lpg_version')}", job.calcspec.lpg_release),
            "the random seed": (manifest.get("random_seed"), job.calcspec.random_seed),
        }
        for what, (stated, right) in expected.items():
            if stated != right:
                raise LpgServiceError(
                    f"The pylpg service's result is not the one asked for: its manifest states {ServiceAnswer.quoted(stated)} as {what}, not {right!r} "
                    f"(job {job.description.get('job_id')})."
                )
        try:
            self.unpack(archive, folder)
        except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError) as error:  # RuntimeError: an encrypted zip or an unknown compression
            raise LpgServiceError(f"The pylpg service's result cannot be unpacked: {type(error).__name__}: {error}") from error
        missing = [name for name in LpgResultFileNames.required() if not (folder / name).is_file()]
        if missing:
            raise LpgServiceError(f"The pylpg service's result lacks {', '.join(missing)} (job {job.description.get('job_id')}).")
        log.information(f"LPG service: the result of {job.household} is downloaded.")

    @classmethod
    def unpack(cls, archive: Path, folder: Path) -> None:
        """Unpack the files the reader reads and delete the archive.

        The zip holds the files of :attr:`REQUESTED_RESULT_FILES`, two of which the reader does not read yet; they stay packed.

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

        Example: ``Results/SumProfiles.HH1.Electricity.csv`` and ``Results/CarLocation.Car 2, 22kW.HH1.json`` are read,
        ``Results.HH1/TransportationDeviceStates.json`` is not.

        Args:
            name: the file's path in the result folder.

        Returns:
            bool: whether it is one of the files :class:`hisim.lpg.result_files.LpgResultFileNames` names.
        """
        patterns: Tuple[str, ...] = (
            LpgResultFileNames.CAR_LOCATIONS_PATTERN,
            LpgResultFileNames.DRIVING_DISTANCES_PATTERN,
        )
        return name in (*LpgResultFileNames.required(), LpgResultFileNames.FLEXIBILITY_EVENTS) or any(
            fnmatch.fnmatchcase(name, pattern) for pattern in patterns
        )
