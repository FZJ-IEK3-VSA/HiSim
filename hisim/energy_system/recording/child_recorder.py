"""Spawning the recorder in a child interpreter: the one place that knows how it is invoked.

Nothing records a setup in the process that asked for it. A setup mutates module state, HiSim
singletons and the local load-profile-generator index, so two setups recorded in one interpreter
would record each other's leftovers; every caller therefore spawns a child, and this module is the
child's whole invocation. The child is this repository's own command line rather than a private
worker module, so that a fleet-wide run, a probe of one setup and a contributor recording a single
setup by hand all go through the same code and cannot drift apart.

Two callers use it — the fleet-wide driver in ``scripts/record_all_setups.py`` and
:class:`~hisim.energy_system.recording.probe_session.ProbeRunner` — and they share exactly four
decisions: which command records, which environment variable must not reach the child, how the
subprocess is run, and the machine-wide slot pool that bounds complete-system children across
processes. What comes back is the plain ``CompletedProcess``, because the two callers are
answerable for different things: the driver turns a nonzero exit into a per-setup outcome the run
summarises, the probe runner turns it into a refusal naming the column, and neither reading belongs
to the spawn.
"""

from __future__ import annotations

import errno
import math
import os
import subprocess  # nosec B404 - the only child is this repository's own command line
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar, Dict, Iterator, Optional, Sequence, TextIO, Tuple

import hisim


class ChildRecorder:
    """The recorder's child command, its environment and the subprocess call that runs it.

    Held as a class of constants and classmethods rather than as loose functions so that the
    command line, the variable stripped from the environment and the call's settings are stated
    once and read together. Callers supply what genuinely differs between them: the interpreter,
    the argument tail after the verb, and the working directory.
    """

    #: The child command that records one setup or one probe, completed with the paths the caller
    #: appends. Spelled as ``-m hisim.cli`` so that the child is the installed command line of this
    #: checkout and not a copy of it.
    COMMAND: ClassVar[Tuple[str, ...]] = ("-m", "hisim.cli", "energy-system", "record")

    #: Environment variable naming the local load-profile-generator working directory. It is
    #: cleared from every child's environment rather than set, so a machine with a stale setting
    #: records the same thing as a clean one and no recording run is pinned to a fixed directory.
    #: Cleared, ``PylpgWorkspace.default_base_index()`` derives the index from the child's own
    #: process, which is what keeps a recording out of the way of anything else using local
    #: profiles on the same machine -- the collisions #611 exists to prevent. Pinning it to a
    #: constant would reintroduce them for the length of a fleet-wide run, the better part of an
    #: hour.
    LPG_INDEX_VARIABLE: ClassVar[str] = "HISIM_LOCAL_LPG_CALC_INDEX"

    #: Environment variable naming the interpreter's extra import path. The child's copy of it is
    #: prefixed with the parent's own package root so that the two processes run the same code;
    #: see :meth:`environment`.
    PATH_VARIABLE: ClassVar[str] = "PYTHONPATH"

    #: Environment variable that suppresses writing compiled bytecode (set in ``Dockerfile.test``).
    #: A fleet or grouped recording spawns dozens of child interpreters in sequence; when an
    #: out-of-tree bytecode cache prefix is available, the child clears this variable so successive
    #: children reuse compiled modules instead of recompiling HiSim from source on every probe.
    BYTECODE_DISABLE_VARIABLE: ClassVar[str] = "PYTHONDONTWRITEBYTECODE"

    #: Environment variable naming where the interpreter stores compiled bytecode. Pointing it at
    #: a per-user directory below the system temporary directory avoids writing cache files into
    #: the repository working tree.
    BYTECODE_CACHE_VARIABLE: ClassVar[str] = "PYTHONPYCACHEPREFIX"

    #: Base name of the per-user bytecode cache directory below the system temporary directory.
    BYTECODE_CACHE_DIRECTORY: ClassVar[str] = "hisim-python-bytecode"

    #: Environment variable overriding the automatic resource-aware recording slot limit with a
    #: positive integer for explicit tuning or tests.
    SLOT_LIMIT_VARIABLE: ClassVar[str] = "HISIM_RECORDING_SLOT_LIMIT"

    #: Estimated peak working-set memory per complete-system recording child, in bytes (~1.5 GiB).
    #: On a 4-core / 7 GiB CI runner this budgets 4 concurrent children, while larger workstations
    #: and self-hosted runners scale up automatically with available CPU and RAM.
    ESTIMATED_CHILD_MEMORY_BYTES: ClassVar[int] = 1536 * 1024 * 1024

    #: Upper sentinel above which Linux cgroup v1 memory limits mean "unlimited".
    _CGROUP_V1_UNLIMITED_BYTES: ClassVar[int] = 1 << 60

    #: Base name of the per-user directory below the system temporary directory whose lock files
    #: are the machine-wide recording slots.
    SLOT_DIRECTORY_PREFIX: ClassVar[str] = "hisim-recording-probe-slots"

    #: How often a waiting worker checks whether a recording slot has been released.
    SLOT_POLL_SECONDS: ClassVar[float] = 0.05

    #: Maximum time a worker waits for a recording slot before failing loudly instead of hanging.
    SLOT_WAIT_TIMEOUT_SECONDS: ClassVar[float] = 1800.0

    @classmethod
    def _read_text_if_exists(cls, path: Path) -> Optional[str]:
        """Return stripped UTF-8 text of ``path``, or ``None`` if it cannot be read."""
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return None

    @classmethod
    def effective_cpu_count(cls, cgroup_root: Path = Path("/sys/fs/cgroup")) -> int:
        """Return the effective CPU budget, respecting process affinity and Linux cgroup CPU quotas.

        Args:
            cgroup_root: Root of the Linux cgroup filesystem (overridable in unit tests).

        Returns:
            At least 1 effective CPU core available to this process.
        """
        host_cpus = os.cpu_count() or 1
        if hasattr(os, "sched_getaffinity"):
            try:
                host_cpus = min(host_cpus, max(1, len(os.sched_getaffinity(0))))
            except OSError:
                pass
        budgets = [max(1, host_cpus)]

        # Linux cgroup v2: "<quota> <period>" in microseconds, or "max <period>".
        cpu_max = cls._read_text_if_exists(cgroup_root / "cpu.max")
        if cpu_max:
            parts = cpu_max.split()
            if len(parts) >= 2 and parts[0] != "max":
                try:
                    quota, period = int(parts[0]), int(parts[1])
                except ValueError:
                    quota, period = 0, 0
                if quota > 0 and period > 0:
                    budgets.append(max(1, math.floor(quota / period)))

        # Linux cgroup v1 fallback: cpu.cfs_quota_us / cpu.cfs_period_us.
        quota_text = cls._read_text_if_exists(cgroup_root / "cpu" / "cpu.cfs_quota_us")
        period_text = cls._read_text_if_exists(cgroup_root / "cpu" / "cpu.cfs_period_us")
        if quota_text and period_text:
            try:
                quota_v1, period_v1 = int(quota_text), int(period_text)
            except ValueError:
                quota_v1, period_v1 = 0, 0
            if quota_v1 > 0 and period_v1 > 0:
                budgets.append(max(1, math.floor(quota_v1 / period_v1)))

        return max(1, min(budgets))

    @classmethod
    def available_memory_bytes(
        cls,
        cgroup_root: Path = Path("/sys/fs/cgroup"),
        meminfo_path: Path = Path("/proc/meminfo"),
    ) -> Optional[int]:
        """Return estimated available RAM in bytes from Linux cgroup/meminfo, or ``None`` elsewhere.

        Args:
            cgroup_root: Root of the Linux cgroup filesystem (overridable in unit tests).
            meminfo_path: Path to ``/proc/meminfo`` (overridable in unit tests).

        Returns:
            Available memory in bytes, or ``None`` when the platform exposes neither source.
        """
        candidates: list[int] = []

        # Linux cgroup v2: memory.max - memory.current (when memory.max is numeric).
        mem_max_text = cls._read_text_if_exists(cgroup_root / "memory.max")
        if mem_max_text and mem_max_text != "max":
            try:
                mem_max = int(mem_max_text)
            except ValueError:
                mem_max = 0
            if mem_max > 0:
                mem_cur_text = cls._read_text_if_exists(cgroup_root / "memory.current")
                try:
                    mem_cur = int(mem_cur_text) if mem_cur_text else 0
                except ValueError:
                    mem_cur = 0
                candidates.append(max(0, mem_max - mem_cur))

        # Linux cgroup v1 fallback: memory.limit_in_bytes - memory.usage_in_bytes.
        v1_limit_text = cls._read_text_if_exists(cgroup_root / "memory" / "memory.limit_in_bytes")
        if v1_limit_text:
            try:
                v1_limit = int(v1_limit_text)
            except ValueError:
                v1_limit = 0
            if 0 < v1_limit < cls._CGROUP_V1_UNLIMITED_BYTES:
                v1_usage_text = cls._read_text_if_exists(cgroup_root / "memory" / "memory.usage_in_bytes")
                try:
                    v1_usage = int(v1_usage_text) if v1_usage_text else 0
                except ValueError:
                    v1_usage = 0
                candidates.append(max(0, v1_limit - v1_usage))

        # Host /proc/meminfo: prefer MemAvailable, fall back to MemTotal.
        meminfo_text = cls._read_text_if_exists(meminfo_path)
        if meminfo_text:
            parsed: Dict[str, int] = {}
            for line in meminfo_text.splitlines():
                key, sep, rest = line.partition(":")
                if not sep or key not in ("MemAvailable", "MemTotal"):
                    continue
                tokens = rest.split()
                if tokens:
                    try:
                        parsed[key] = int(tokens[0]) * 1024
                    except ValueError:
                        pass
            if "MemAvailable" in parsed:
                candidates.append(parsed["MemAvailable"])
            elif "MemTotal" in parsed:
                candidates.append(parsed["MemTotal"])

        return min(candidates) if candidates else None

    @classmethod
    def available_slot_limit(
        cls,
        *,
        cgroup_root: Path = Path("/sys/fs/cgroup"),
        meminfo_path: Path = Path("/proc/meminfo"),
    ) -> int:
        """Compute the concurrent recording slot limit from real CPU and memory resources.

        Honors :attr:`SLOT_LIMIT_VARIABLE` when set to a positive integer; otherwise returns
        ``max(1, min(cpu_budget, ram_budget))`` where ``ram_budget`` divides available memory by
        :attr:`ESTIMATED_CHILD_MEMORY_BYTES` (or ``cpu_budget`` alone when memory cannot be probed).

        Args:
            cgroup_root: Root of the Linux cgroup filesystem (overridable in unit tests).
            meminfo_path: Path to ``/proc/meminfo`` (overridable in unit tests).

        Returns:
            Positive slot limit for concurrent complete-system recording children.

        Raises:
            ValueError: When :attr:`SLOT_LIMIT_VARIABLE` is set to a non-integer or value < 1.
        """
        override = os.environ.get(cls.SLOT_LIMIT_VARIABLE, "").strip()
        if override:
            try:
                parsed_override = int(override)
            except ValueError as refusal:
                raise ValueError(
                    f"{cls.SLOT_LIMIT_VARIABLE} must be a positive integer, got {override!r}."
                ) from refusal
            if parsed_override < 1:
                raise ValueError(
                    f"{cls.SLOT_LIMIT_VARIABLE} must be at least 1, got {parsed_override}."
                )
            return parsed_override

        cpu_budget = cls.effective_cpu_count(cgroup_root=cgroup_root)
        available_ram = cls.available_memory_bytes(cgroup_root=cgroup_root, meminfo_path=meminfo_path)
        if available_ram is None:
            return max(1, cpu_budget)
        ram_budget = max(1, available_ram // cls.ESTIMATED_CHILD_MEMORY_BYTES)
        return max(1, min(cpu_budget, ram_budget))

    @classmethod
    def bytecode_cache_prefix(cls) -> Optional[str]:
        """Return a writable, per-user bytecode cache directory outside the checkout, or ``None``.

        Returns:
            The absolute path of the cache directory below the system temporary directory, or
            ``None`` if the temporary directory lies inside the HiSim checkout or cannot be created.
        """
        suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
        candidate = Path(tempfile.gettempdir()).resolve() / f"{cls.BYTECODE_CACHE_DIRECTORY}{suffix}"
        package_root = Path(cls.package_root()).resolve()
        if candidate.is_relative_to(package_root) or candidate.is_symlink():
            return None
        try:
            candidate.mkdir(mode=0o700, parents=True, exist_ok=True)
            if candidate.is_symlink() or not candidate.is_dir():
                return None
            if hasattr(os, "getuid") and candidate.stat().st_uid != os.getuid():
                return None
        except OSError:
            return None
        return str(candidate)

    @classmethod
    def package_root(cls) -> str:
        """The directory the parent's own ``hisim`` package lives in.

        Returns:
            The absolute path of the directory containing the imported ``hisim`` package --
            the worktree root for an editable checkout, the site-packages directory for an
            installed copy.
        """
        return str(Path(hisim.__file__).resolve().parent.parent)

    @classmethod
    def slot_directory(cls, prefix: Optional[str] = None) -> Path:
        """Returns the validated per-user directory holding the machine-wide slot lock files.

        The directory must be a real, owned directory outside the HiSim checkout: a symlink or a
        TMPDIR inside the checkout could redirect the lock files into untracked checkout paths or
        let a foreign directory defeat the bound. The validation mirrors
        :meth:`bytecode_cache_prefix`, but refuses loudly rather than falling back, because a
        recording run without the slot pool would exceed its memory bound.

        Args:
            prefix: Base directory name to use; :attr:`SLOT_DIRECTORY_PREFIX` when omitted.

        Returns:
            The directory, created if needed.

        Raises:
            RuntimeError: When the directory lies inside the checkout, is a symlink, is owned by
                another user, or cannot be created as a real directory.
        """
        suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
        candidate = Path(tempfile.gettempdir()).resolve() / f"{prefix or cls.SLOT_DIRECTORY_PREFIX}{suffix}"
        package_root = Path(cls.package_root()).resolve()
        if candidate.is_relative_to(package_root):
            raise RuntimeError(
                f"The recording slot directory {candidate} lies inside the HiSim checkout "
                f"{package_root}; point TMPDIR outside the checkout."
            )
        if candidate.is_symlink():
            raise RuntimeError(f"The recording slot directory {candidate} is a symlink.")
        try:
            candidate.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as refusal:
            raise RuntimeError(
                f"The recording slot directory {candidate} could not be created: {refusal}"
            ) from refusal
        if candidate.is_symlink() or not candidate.is_dir():
            raise RuntimeError(f"The recording slot directory {candidate} is not a real directory.")
        if hasattr(os, "getuid") and candidate.stat().st_uid != os.getuid():
            raise RuntimeError(
                f"The recording slot directory {candidate} is owned by another user."
            )
        return candidate

    @classmethod
    @contextmanager
    def recording_slot(
        cls,
        limit: Optional[int] = None,
        directory: Optional[Path] = None,
        timeout_seconds: Optional[float] = None,
    ) -> Iterator[None]:
        """Holds one machine-wide recording slot, waiting until one is free.

        Each slot is an advisory lock on its own file in a per-user directory below the system
        temporary directory. The kernel drops a lock when its process exits, so a crashed recorder
        cannot leave a slot blocked; the files themselves carry no state. POSIX uses ``fcntl`` and
        Windows uses ``msvcrt``, both imported lazily so importing this package works on every
        platform.

        Args:
            limit: Number of slots in the pool; :meth:`available_slot_limit` when omitted.
            directory: The slot directory; :meth:`slot_directory` when omitted.
            timeout_seconds: Maximum wait in seconds before raising ``TimeoutError``;
                :attr:`SLOT_WAIT_TIMEOUT_SECONDS` when omitted.

        Yields:
            ``None`` while the slot is held.

        Raises:
            ValueError: When ``limit`` is below one or ``timeout_seconds`` is negative.
            TimeoutError: When no slot becomes free within ``timeout_seconds``.
            RuntimeError: When no file-locking primitive is available on this platform.
        """
        slots = cls.available_slot_limit() if limit is None else limit
        if slots < 1:
            raise ValueError(f"At least one recording slot is required, got {slots}.")
        wait_limit = cls.SLOT_WAIT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        if wait_limit < 0:
            raise ValueError(f"Recording slot timeout must be non-negative, got {wait_limit}.")
        slot_directory = cls.slot_directory() if directory is None else directory
        deadline = time.monotonic() + wait_limit
        while True:
            for index in range(slots):
                handle = open(slot_directory / f"slot-{index}", "a+", encoding="utf-8")  # pylint: disable=consider-using-with
                try:
                    locked = cls._try_lock(handle)
                except BaseException:
                    handle.close()
                    raise
                if not locked:
                    handle.close()
                    continue
                try:
                    yield
                finally:
                    handle.close()
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {wait_limit:g} s waiting for a recording slot in "
                    f"{slot_directory} (limit={slots})."
                )
            time.sleep(min(cls.SLOT_POLL_SECONDS, remaining))

    @staticmethod
    def _try_lock(handle: TextIO) -> bool:
        """Tries to take an exclusive non-blocking advisory lock on one slot file.

        Args:
            handle: The open slot file.

        Returns:
            ``True`` when the lock was taken, ``False`` when another process holds it.

        Raises:
            RuntimeError: When neither ``fcntl`` nor ``msvcrt`` is available.
        """
        try:
            import fcntl  # pylint: disable=import-outside-toplevel
        except ImportError:
            pass
        else:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True
        try:
            import msvcrt  # pylint: disable=import-outside-toplevel
        except ImportError as refusal:
            raise RuntimeError(
                "No file-locking primitive is available (neither fcntl nor msvcrt), so the "
                "recording slot bound cannot be enforced."
            ) from refusal
        locking = getattr(msvcrt, "locking")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(" ")
                handle.flush()
            handle.seek(0)
            locking(handle.fileno(), getattr(msvcrt, "LK_NBLCK"), 1)
        except OSError as refusal:
            contended = {errno.EACCES, errno.EAGAIN, getattr(errno, "EDEADLOCK", errno.EACCES)}
            if refusal.errno in contended:
                return False
            raise
        return True

    @classmethod
    def environment(cls) -> Dict[str, str]:
        """Builds the child's environment: this process's own, plus the code the parent is running.

        The parent's environment is inherited wholesale, because a recording has to see what a
        hand run of the same setup sees — the load profile provider's settings among it — except
        that :attr:`LPG_INDEX_VARIABLE` is removed and, whenever an out-of-tree
        :attr:`BYTECODE_CACHE_VARIABLE` is available (either inherited or created under the system
        temporary directory), :attr:`BYTECODE_DISABLE_VARIABLE` is removed so successive children
        reuse compiled bytecode without writing into the repository tree.

        The child must record the *parent's* HiSim, and it would not by default: a worktree with no
        editable install of its own resolves ``hisim`` to whatever checkout the environment happens
        to have installed, so a run inside worktree B can report every twin fresh while describing
        checkout A's code (P3's F-2, seen twice, each time as a false all-clear on a script whose
        whole job is to keep generated files honest). Prepending the parent's own package root to
        ``PYTHONPATH`` makes the child import what the parent imported, whether or not the operator
        remembered to export anything. An existing ``PYTHONPATH`` is kept behind it rather than
        replaced, so the load profile provider's own path settings survive, and a root already on
        it moves to the front instead of appearing twice.

        Returns:
            A copy of this process's environment, without the local-profile index variable and
            with the parent's package root at the front of ``PYTHONPATH``.
        """
        environment = dict(os.environ)
        environment.pop(cls.LPG_INDEX_VARIABLE, None)
        root = cls.package_root()
        package_root = Path(root).resolve()
        existing_cache = environment.get(cls.BYTECODE_CACHE_VARIABLE, "").strip()
        if existing_cache:
            if not Path(existing_cache).resolve().is_relative_to(package_root):
                environment.pop(cls.BYTECODE_DISABLE_VARIABLE, None)
        else:
            cache_prefix = cls.bytecode_cache_prefix()
            if cache_prefix is not None:
                environment[cls.BYTECODE_CACHE_VARIABLE] = cache_prefix
                environment.pop(cls.BYTECODE_DISABLE_VARIABLE, None)
        inherited = [
            entry for entry in environment.get(cls.PATH_VARIABLE, "").split(os.pathsep)
            if entry and entry != root
        ]
        environment[cls.PATH_VARIABLE] = os.pathsep.join([root, *inherited])
        return environment

    @classmethod
    def run(
        cls,
        arguments: Sequence[str],
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
    ) -> "subprocess.CompletedProcess[str]":
        """Runs the recorder in a child interpreter and hands back what the child did.

        The output is captured as text so that a caller can quote the child in its own error
        message, and a nonzero exit is not raised here: what a failed recording means is the
        caller's decision.

        Args:
            arguments: Everything after the verb — the setup, the parameters file and the options
                the caller wants, already stringified.
            python: The interpreter to record with; this process's own when omitted.
            cwd: The directory the child runs in; the caller's own working directory when omitted.

        Returns:
            The completed process, carrying the exit code and the captured output.
        """
        vector = [python or sys.executable, *cls.COMMAND, *arguments]
        return subprocess.run(  # nosec B603 - fixed argument vector, no shell
            vector,
            cwd=None if cwd is None else str(cwd),
            env=cls.environment(),
            capture_output=True,
            text=True,
            check=False,
        )
