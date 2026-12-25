"""Tests for the machine-wide slots that bound how many setups are recorded at once.

Every recorded setup is a child interpreter that builds a complete system, so too many at once would need more memory
than the machine has. The tests replace the child with a stand-in and check that a slot blocks another process, that
the fleet driver never runs more children than there are slots, the limit computed from the machine's cores and
memory, the refused arguments, the slot directory and the locking on Windows.
"""

from __future__ import annotations

import errno
import os
import queue
import subprocess
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

# The tests call ChildRecorder's slot helpers directly to pin the lock, the directory and the locking per platform.
# pylint: disable=protected-access

from hisim.energy_system.recording.child_recorder import ChildRecorder
from scripts.record_all_setups import Recorder


@pytest.mark.base
def test_the_fleet_driver_records_as_many_setups_at_once_as_there_are_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the driver counting its children by another limit than the slots they wait for."""
    monkeypatch.setenv(ChildRecorder.SLOT_LIMIT_VARIABLE, "3")
    assert Recorder.default_jobs() == ChildRecorder.available_slot_limit() == 3


@pytest.mark.base
def test_two_recorded_setups_share_one_slot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With one slot the second child starts only after the first has ended; catches a driver that takes no slot."""
    monkeypatch.setenv(ChildRecorder.SLOT_LIMIT_VARIABLE, "1")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    running: List[str] = []
    first_started, second_waits, release_first = threading.Event(), threading.Event(), threading.Event()
    real_try_lock = ChildRecorder._try_lock

    def observing_try_lock(handle: Any) -> bool:
        """Report a child that finds the slot taken."""
        acquired = real_try_lock(handle)
        if not acquired:
            second_waits.set()
        return acquired

    def fake_run(cls: type[ChildRecorder], arguments: List[str], **_: Any) -> subprocess.CompletedProcess[str]:
        """Hold the first child in its slot until the second one waits for it."""
        del cls
        running.append(arguments[0])
        assert len(running) == 1, "two children hold the only slot"
        if not first_started.is_set():
            first_started.set()
            assert release_first.wait(5), "nobody released the first child"
        running.pop()
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(ChildRecorder, "_try_lock", staticmethod(observing_try_lock))
    monkeypatch.setattr(ChildRecorder, "run", classmethod(fake_run))
    with ThreadPoolExecutor(max_workers=2) as pool:
        recordings = [
            pool.submit(Recorder.record, tmp_path / f"{name}.py", tmp_path / "p.simulation.yaml", tmp_path, sys.executable)
            for name in ("first", "second")
        ]
        assert first_started.wait(5) and second_waits.wait(5), "the second child did not wait for the slot"
        release_first.set()
        assert [recording.result(timeout=5).ok for recording in recordings] == [True, True]


@pytest.mark.base
def test_a_slot_blocks_another_process_until_it_is_released(tmp_path: Path) -> None:
    """Catches a no-op slot whose bound only exists inside one process."""
    slots = tmp_path / "slots"
    slots.mkdir()
    child_code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hisim.energy_system.recording.child_recorder import ChildRecorder\n"
        "print('waiting', flush=True)\n"
        "with ChildRecorder.recording_slot(limit=1, directory=Path(sys.argv[1])):\n"
        "    print('acquired', flush=True)\n"
    )
    child: Optional[subprocess.Popen[str]] = None
    lines: queue.Queue[str] = queue.Queue()

    def _read_lines(stream: Any) -> None:
        """Forward lines from child stdout into a queue portably across POSIX and Windows."""
        for line in iter(stream.readline, ""):
            lines.put(line.strip())

    try:
        with ChildRecorder.recording_slot(limit=1, directory=slots):
            child = subprocess.Popen(  # pylint: disable=consider-using-with
                [sys.executable, "-c", child_code, str(slots)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=ChildRecorder.environment(),
            )
            assert child.stdout is not None
            reader = threading.Thread(target=_read_lines, args=(child.stdout,), daemon=True)
            reader.start()
            # Deterministic handshake: wait until the child has imported everything and reached the lock.
            assert lines.get(timeout=10.0) == "waiting"
            # While the parent holds the only slot, the child must not print 'acquired' or exit.
            with pytest.raises(queue.Empty):
                premature = lines.get(timeout=0.15)
                raise AssertionError(f"child acquired the slot while parent held it: {premature!r}")
            assert child.poll() is None, child.communicate()
        assert child is not None
        assert lines.get(timeout=10.0) == "acquired"
        reader.join(timeout=5.0)
        stderr = child.stderr.read() if child.stderr is not None else ""
        assert child.wait(timeout=10.0) == 0, stderr
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()


@pytest.mark.base
def test_recording_slot_validates_limit_timeout_and_releases_on_exception(tmp_path: Path) -> None:
    """Catches invalid limit/timeout arguments, leaked slots after exceptions, or unbounded waits."""
    slots = tmp_path / "slots"
    slots.mkdir()

    for bad_limit in (0, -2):
        with pytest.raises(ValueError, match="At least one recording slot"):
            with ChildRecorder.recording_slot(limit=bad_limit, directory=slots):
                pass

    with pytest.raises(ValueError, match="non-negative"):
        with ChildRecorder.recording_slot(limit=1, directory=slots, timeout_seconds=-0.1):
            pass

    with pytest.raises(RuntimeError, match="spawn boom"):
        with ChildRecorder.recording_slot(limit=1, directory=slots):
            raise RuntimeError("spawn boom")

    # Slot must have been released by the finally clause so immediate re-acquisition succeeds.
    with ChildRecorder.recording_slot(limit=1, directory=slots, timeout_seconds=0.5):
        # While held, a second acquisition with a short timeout fails loudly instead of hanging.
        with pytest.raises(TimeoutError, match="Timed out"):
            with ChildRecorder.recording_slot(limit=1, directory=slots, timeout_seconds=0.05):
                pass


@pytest.mark.base
def test_try_lock_windows_msvcrt_branch_handles_success_contention_and_unexpected_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches regressions in the Windows msvcrt locking branch that Linux CI never runs naturally."""
    monkeypatch.setitem(sys.modules, "fcntl", None)
    calls: List[Tuple[int, int, int]] = []
    mode_to_raise: Dict[str, Optional[OSError]] = {"error": None}

    fake_msvcrt = types.ModuleType("msvcrt")
    setattr(fake_msvcrt, "LK_NBLCK", 2)

    def fake_locking(fd: int, mode: int, nbytes: int) -> None:
        """Record msvcrt.locking arguments and optionally raise a simulated OSError."""
        calls.append((fd, mode, nbytes))
        err = mode_to_raise["error"]
        if err is not None:
            raise err

    setattr(fake_msvcrt, "locking", fake_locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)

    slot_file = tmp_path / "slot-0"
    with slot_file.open("a+", encoding="utf-8") as handle:
        # 1. Empty file gets 1 byte written, rewound to 0, locked for 1 byte -> True.
        assert ChildRecorder._try_lock(handle) is True
        assert handle.tell() == 0
        assert slot_file.read_text(encoding="utf-8") == " "
        assert calls[-1] == (handle.fileno(), 2, 1)

        # 2. Contended errno (EACCES / EAGAIN) -> False.
        for contended_errno in (errno.EACCES, errno.EAGAIN):
            mode_to_raise["error"] = OSError(contended_errno, "locked")
            assert ChildRecorder._try_lock(handle) is False

        # 3. Non-contention OSError (e.g. EBADF) propagates loudly.
        mode_to_raise["error"] = OSError(errno.EBADF, "bad fd")
        with pytest.raises(OSError) as caught:
            ChildRecorder._try_lock(handle)
        assert caught.value.errno == errno.EBADF

    # 4. Cold-start EACCES during flush of a brand-new 0-byte file is treated as contention.
    class _ContendedInitHandle:
        """Stand-in handle raising EACCES on flush during cold-start byte initialization."""

        def seek(self, _offset: int, _whence: int = 0) -> int:
            """Accept seek calls."""
            return 0

        def tell(self) -> int:
            """Report an empty 0-byte file."""
            return 0

        def write(self, _text: str) -> int:
            """Accept the single padding byte."""
            return 1

        def flush(self) -> None:
            """Simulate another worker locking byte 0 before flush completes."""
            raise OSError(errno.EACCES, "contended init")

        def fileno(self) -> int:
            """Return a dummy file descriptor."""
            return 0

    assert ChildRecorder._try_lock(_ContendedInitHandle()) is False  # type: ignore[arg-type]


@pytest.mark.base
def test_slot_directory_creates_private_per_user_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a slot directory shared by every user or created outside the system temp dir."""
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""

    directory = ChildRecorder.slot_directory()

    expected = tmp_path.resolve() / f"{ChildRecorder.SLOT_DIRECTORY_PREFIX}{suffix}"
    assert directory == expected
    assert directory.is_dir()
    assert not directory.is_symlink()
    if hasattr(os, "getuid"):
        assert directory.stat().st_uid == os.getuid()
        assert directory.stat().st_mode & 0o777 == 0o700
    assert ChildRecorder.slot_directory() == directory


@pytest.mark.base
def test_slot_directory_refuses_a_symlink(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches deletion of the fail-loud symlink refusal on the predictable slot path."""
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    target = tmp_path / "target"
    target.mkdir()
    expected = tmp_path.resolve() / f"{ChildRecorder.SLOT_DIRECTORY_PREFIX}{suffix}"
    expected.symlink_to(target)

    with pytest.raises(RuntimeError, match="symlink"):
        ChildRecorder.slot_directory()
    assert not list(target.iterdir())


@pytest.mark.base
def test_slot_directory_refuses_a_path_inside_the_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a TMPDIR inside the checkout leaving untracked lock files in the work tree."""
    del tmp_path
    checkout_inside = Path(ChildRecorder.package_root()).resolve() / "hisim"
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(checkout_inside))

    with pytest.raises(RuntimeError, match="inside the HiSim checkout"):
        ChildRecorder.slot_directory()


@pytest.mark.base
def test_slot_directory_refuses_a_file_or_foreign_owned_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches accepting a non-directory or a directory owned by another user as the slot dir."""
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    expected = tmp_path.resolve() / f"{ChildRecorder.SLOT_DIRECTORY_PREFIX}{suffix}"
    expected.write_text("not a directory", encoding="utf-8")

    with pytest.raises(RuntimeError, match="could not be created"):
        ChildRecorder.slot_directory()

    expected.unlink()
    if not hasattr(os, "getuid"):
        return
    foreign_uid = 999999
    expected.mkdir(mode=0o700)
    monkeypatch.setattr(os, "getuid", lambda: foreign_uid)

    with pytest.raises(RuntimeError, match="owned by another user"):
        ChildRecorder.slot_directory()


@pytest.mark.base
def test_importing_recording_package_does_not_require_fcntl() -> None:
    """Catches a top-level ``import fcntl`` breaking documented Windows imports."""
    probe = (
        "import sys; "
        "sys.modules['fcntl'] = None; "
        "from hisim.energy_system.recording import ChildRecorder; "
        "assert ChildRecorder.available_slot_limit() >= 1"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        check=False,
        capture_output=True,
        text=True,
        env=ChildRecorder.environment(),
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout


@pytest.mark.base
def test_slot_lock_fails_loudly_without_any_locking_primitive(tmp_path: Path) -> None:
    """Catches a silent no-lock fallback that would let the recording bound disappear."""
    slot_file = tmp_path / "slot-0"
    probe = (
        "import sys\n"
        "from pathlib import Path\n"
        "sys.modules['fcntl'] = None\n"
        "sys.modules['msvcrt'] = None\n"
        "from hisim.energy_system.recording.child_recorder import ChildRecorder\n"
        f"handle = Path({str(slot_file)!r}).open('a+', encoding='utf-8')\n"
        "try:\n"
        "    ChildRecorder._try_lock(handle)\n"
        "except RuntimeError as refusal:\n"
        "    assert 'no file-locking primitive' in str(refusal).lower()\n"
        "else:\n"
        "    raise AssertionError('missing locking primitive was not reported')\n"
        "finally:\n"
        "    handle.close()\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        check=False,
        capture_output=True,
        text=True,
        env=ChildRecorder.environment(),
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout


@pytest.mark.base
def test_available_slot_limit_scales_from_real_cpu_memory_and_env_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches hardcoded slot caps ignoring cgroup CPU/RAM limits, meminfo, or env overrides."""
    monkeypatch.delenv(ChildRecorder.SLOT_LIMIT_VARIABLE, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    if hasattr(os, "sched_getaffinity"):
        monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(16)))

    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    meminfo = tmp_path / "meminfo"

    # 1. Cgroup v2 CPU quota (6 cores) vs RAM headroom (5 GiB -> 3 slots at 1.5 GiB/child).
    (cgroup / "cpu.max").write_text("600000 100000\n", encoding="utf-8")
    (cgroup / "memory.max").write_text(str(7 * 1024**3), encoding="utf-8")
    (cgroup / "memory.current").write_text(str(2 * 1024**3), encoding="utf-8")
    meminfo.write_text("MemTotal: 67108864 kB\nMemAvailable: 50331648 kB\n", encoding="utf-8")
    assert ChildRecorder.effective_cpu_count(cgroup_root=cgroup) == 6
    assert ChildRecorder.available_slot_limit(cgroup_root=cgroup, meminfo_path=meminfo) == 3

    # 2. Large box (16 CPUs, 32 GiB available, unlimited cgroup) scales above 4.
    (cgroup / "cpu.max").write_text("max 100000\n", encoding="utf-8")
    (cgroup / "memory.max").write_text("max\n", encoding="utf-8")
    meminfo.write_text("MemTotal: 67108864 kB\nMemAvailable: 33554432 kB\n", encoding="utf-8")
    assert ChildRecorder.available_slot_limit(cgroup_root=cgroup, meminfo_path=meminfo) == 16

    # 3. Missing Linux files (Windows/macOS fallback) uses CPU budget safely.
    missing = tmp_path / "does_not_exist"
    assert ChildRecorder.available_memory_bytes(cgroup_root=missing, meminfo_path=missing) is None
    assert ChildRecorder.available_slot_limit(cgroup_root=missing, meminfo_path=missing) == 16

    # 4. Env var override accepts positive integers and rejects invalid or non-positive values.
    monkeypatch.setenv(ChildRecorder.SLOT_LIMIT_VARIABLE, "5")
    assert ChildRecorder.available_slot_limit(cgroup_root=cgroup, meminfo_path=meminfo) == 5
    for bad_value in ("0", "-3", "four"):
        monkeypatch.setenv(ChildRecorder.SLOT_LIMIT_VARIABLE, bad_value)
        with pytest.raises(ValueError, match=ChildRecorder.SLOT_LIMIT_VARIABLE):
            ChildRecorder.available_slot_limit(cgroup_root=cgroup, meminfo_path=meminfo)
