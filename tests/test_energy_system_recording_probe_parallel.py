"""Tests for recording a probe list in parallel under the machine-wide slot bound.

Probes are independent child interpreters, but running all of them at once would multiply their
working sets beyond what the CI runner can hold. These tests replace the child with a stand-in to
prove that the runner materialises every probe before starting any child, records every probe
exactly once, returns them in probe order whatever order they finish in, reports the first refusal
in probe order, handles the sequential ``workers <= 1`` path, and never runs more complete-system
children at once than the shared slot pool allows across probe runners and fleet twins. They also
pin slot-pool configuration parity, invalid-argument and timeout guards, release-on-exception,
directory validation, and the Windows ``msvcrt`` locking branch.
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

# The tests exercise ProbeRunner's and ChildRecorder's slot helpers directly to pin the
# machine-wide lock, directory validation, and cross-platform locking branches.
# pylint: disable=protected-access

from hisim.energy_system.errors import EnergySystemRecordingError
from hisim.energy_system.recording import probe_session
from hisim.energy_system.recording.child_recorder import ChildRecorder
from hisim.energy_system.recording.probe_session import ProbeRunner
from hisim.energy_system.recording.probes import ModuleConfigMaterialiser, ProbeConfiguration, ProbeList
from scripts.record_all_setups import Recorder


def _probe_list(setup: str, columns: Tuple[str, ...] = ("baseline", "second", "first")) -> ProbeList:
    """Builds a probe list whose first column is the baseline and whose rest carry an overlay."""
    probes = [ProbeConfiguration(column=columns[0])]
    probes.extend(
        ProbeConfiguration(column=column, module_config={"share": index / 10.0})
        for index, column in enumerate(columns[1:], start=1)
    )
    return ProbeList(
        setup=setup,
        defaults=f"{__name__}.Defaults.build",
        probes=tuple(probes),
        origin="energy_systems/dummy.probes.yaml",
    )


def _stub_materialiser(
    monkeypatch: pytest.MonkeyPatch, events: List[Tuple[str, str]]
) -> None:
    """Replaces materialisation with a baseline-aware stand-in that logs every call."""

    def fake_write(
        cls: type[ModuleConfigMaterialiser],
        _probe_list: ProbeList,
        probe: ProbeConfiguration,
        directory: Path,
    ) -> Optional[Path]:
        """Log materialisation and write an empty JSON file for non-baseline probes."""
        del cls
        events.append(("materialise", probe.column))
        if probe.is_baseline:
            return None
        path = directory / f"{probe.column}.module_config.json"
        path.write_text("{}", encoding="utf-8")
        return path

    monkeypatch.setattr(ModuleConfigMaterialiser, "write", classmethod(fake_write))


def _stub_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reads back the stand-in recording text without building a full model."""
    monkeypatch.setattr(probe_session, "parse_energy_system", lambda path: path.read_text(encoding="utf-8"))


@pytest.mark.base
def test_probe_runner_and_fleet_driver_share_child_recorder_slot_constants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches ProbeRunner or Recorder drifting onto a separate slot directory or pool limit."""
    monkeypatch.setenv(ChildRecorder.SLOT_LIMIT_VARIABLE, "3")
    assert ProbeRunner.parallel_probes() == ChildRecorder.available_slot_limit() == 3
    assert ProbeRunner.SLOT_DIRECTORY_PREFIX == ChildRecorder.SLOT_DIRECTORY_PREFIX
    assert Recorder.default_jobs() == ChildRecorder.available_slot_limit() == 3


@pytest.mark.base
def test_probe_runner_materialises_first_collects_in_probe_order_and_passes_baseline_no_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches completion-order collection, late materialisation, or a baseline handed a config."""
    probe_list = _probe_list("system_setups/dummy.py")
    setup = tmp_path / "dummy.py"
    parameters = tmp_path / "dummy.simulation.yaml"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    slots = tmp_path / "slots"
    slots.mkdir()
    monkeypatch.setattr(ProbeRunner, "PARALLEL_PROBES", 2)
    monkeypatch.setattr(ProbeRunner, "_slot_directory", classmethod(lambda cls: slots))
    events: List[Tuple[str, str]] = []
    _stub_materialiser(monkeypatch, events)
    _stub_parse(monkeypatch)

    lock = threading.Lock()
    active = 0
    peak = 0
    first_wave = 0
    two_running = threading.Event()
    second_finished = threading.Event()
    columns_run: List[str] = []
    arguments_by_column: Dict[str, List[str]] = {}

    def fake_run(
        arguments: List[str],
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess[str]:
        """Simulate a probe child whose baseline finishes after the second column."""
        del python, cwd
        column = arguments[arguments.index("--probe") + 1] if "--probe" in arguments else "baseline"
        nonlocal active, peak, first_wave
        with lock:
            columns_run.append(column)
            arguments_by_column[column] = list(arguments)
            events.append(("run", column))
            active += 1
            peak = max(peak, active)
            first_wave += 1
            if first_wave == 2:
                two_running.set()
        assert two_running.wait(5), "the probes did not run concurrently"
        # Baseline waits deterministically until 'second' finishes so completion order != probe order.
        if column == "baseline":
            assert second_finished.wait(5), "second probe never signalled completion"
        with lock:
            active -= 1
        label = "" if column == "baseline" else f".{column}"
        path = work_dir / f"{setup.stem}{label}.energy_system.yaml"
        path.write_text(column, encoding="utf-8")
        if column == "second":
            second_finished.set()
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(probe_session.ChildRecorder, "run", classmethod(lambda cls, *a, **kw: fake_run(*a, **kw)))

    recordings: Dict[str, Any] = ProbeRunner.run(probe_list, setup, parameters, work_dir)

    assert list(recordings) == ["baseline", "second", "first"]
    assert [recordings[column].text for column in recordings] == ["baseline", "second", "first"]
    assert sorted(columns_run) == ["baseline", "first", "second"]
    assert peak == 2
    materialise_events = [event for event in events if event[0] == "materialise"]
    run_events = [event for event in events if event[0] == "run"]
    assert materialise_events == [
        ("materialise", "baseline"),
        ("materialise", "second"),
        ("materialise", "first"),
    ]
    assert events[: len(materialise_events)] == materialise_events
    assert len(run_events) == 3
    baseline_arguments = arguments_by_column["baseline"]
    assert "--module-config" not in baseline_arguments
    assert "--probes" not in baseline_arguments
    second_arguments = arguments_by_column["second"]
    assert second_arguments[second_arguments.index("--module-config") + 1] == str(
        work_dir / "second.module_config.json"
    )
    assert second_arguments[second_arguments.index("--probe") + 1] == "second"
    assert second_arguments[second_arguments.index("--probes") + 1] == probe_list.origin


@pytest.mark.base
def test_probe_runner_sequential_branch_runs_without_thread_pool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches regressions in the workers <= 1 sequential path used on single-core hosts."""
    probe_list = _probe_list("system_setups/dummy.py")
    setup = tmp_path / "dummy.py"
    parameters = tmp_path / "dummy.simulation.yaml"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    slots = tmp_path / "slots"
    slots.mkdir()
    monkeypatch.setattr(ProbeRunner, "PARALLEL_PROBES", 1)
    monkeypatch.setattr(ProbeRunner, "_slot_directory", classmethod(lambda cls: slots))
    events: List[Tuple[str, str]] = []
    _stub_materialiser(monkeypatch, events)
    _stub_parse(monkeypatch)

    def forbidden_pool(*_args: object, **_kwargs: object) -> Any:
        """Fail if a thread pool is constructed on the sequential path."""
        raise AssertionError("ThreadPoolExecutor must not be constructed when workers <= 1")

    monkeypatch.setattr(probe_session, "ThreadPoolExecutor", forbidden_pool)

    slot_acquisitions = 0
    real_slot = ChildRecorder.recording_slot

    def counting_slot(cls: type[ChildRecorder], *args: Any, **kwargs: Any) -> Any:
        """Count slot acquisitions while delegating to the real slot context manager."""
        nonlocal slot_acquisitions
        slot_acquisitions += 1
        return real_slot.__func__(cls, *args, **kwargs)  # type: ignore[attr-defined]

    monkeypatch.setattr(ChildRecorder, "recording_slot", classmethod(counting_slot))

    seen_args: Dict[str, List[str]] = {}

    def fake_run(
        arguments: List[str],
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess[str]:
        """Record arguments and write a stand-in YAML for sequential probe execution."""
        del python, cwd
        column = arguments[arguments.index("--probe") + 1] if "--probe" in arguments else "baseline"
        seen_args[column] = list(arguments)
        label = "" if column == "baseline" else f".{column}"
        (work_dir / f"{setup.stem}{label}.energy_system.yaml").write_text(column, encoding="utf-8")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(probe_session.ChildRecorder, "run", classmethod(lambda cls, *a, **kw: fake_run(*a, **kw)))

    recordings: Dict[str, Any] = ProbeRunner.run(probe_list, setup, parameters, work_dir)

    assert list(recordings) == ["baseline", "second", "first"]
    assert [recordings[col].text for col in recordings] == ["baseline", "second", "first"]
    assert slot_acquisitions == 3
    assert "--module-config" not in seen_args["baseline"]
    assert seen_args["second"][seen_args["second"].index("--probe") + 1] == "second"


@pytest.mark.base
def test_probe_runner_reports_first_refusal_in_probe_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a fast later failure masking an earlier probe's refusal in the probe list."""
    probe_list = _probe_list(
        "system_setups/dummy.py", columns=("baseline", "slow_failure", "fast_failure")
    )
    setup = tmp_path / "dummy.py"
    parameters = tmp_path / "dummy.simulation.yaml"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    slots = tmp_path / "slots"
    slots.mkdir()
    monkeypatch.setattr(ProbeRunner, "PARALLEL_PROBES", 3)
    monkeypatch.setattr(ProbeRunner, "_slot_directory", classmethod(lambda cls: slots))
    events: List[Tuple[str, str]] = []
    _stub_materialiser(monkeypatch, events)
    _stub_parse(monkeypatch)
    fast_failed = threading.Event()

    def fake_run(
        arguments: List[str],
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess[str]:
        """Fail fast_failure before slow_failure to verify probe-order error reporting."""
        del python, cwd
        column = arguments[arguments.index("--probe") + 1] if "--probe" in arguments else "baseline"
        if column == "slow_failure":
            assert fast_failed.wait(5), "fast_failure probe never ran"
            return subprocess.CompletedProcess(arguments, 1, "", "slow boom")
        if column == "fast_failure":
            fast_failed.set()
            return subprocess.CompletedProcess(arguments, 1, "", "fast boom")
        path = work_dir / f"{setup.stem}.energy_system.yaml"
        path.write_text(column, encoding="utf-8")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(probe_session.ChildRecorder, "run", classmethod(lambda cls, *a, **kw: fake_run(*a, **kw)))

    with pytest.raises(EnergySystemRecordingError) as caught:
        ProbeRunner.run(probe_list, setup, parameters, work_dir)

    message = str(caught.value)
    assert "probe 'slow_failure'" in message
    assert "slow boom" in message
    assert "fast_failure" not in message


@pytest.mark.base
def test_probe_runner_shares_the_slot_pool_across_concurrent_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a runner whose thread pool alone caps concurrency and bypasses the flock pool."""
    slots = tmp_path / "slots"
    slots.mkdir()
    monkeypatch.setattr(ProbeRunner, "PARALLEL_PROBES", 2)
    monkeypatch.setattr(ProbeRunner, "_slot_directory", classmethod(lambda cls: slots))
    events: List[Tuple[str, str]] = []
    _stub_materialiser(monkeypatch, events)
    _stub_parse(monkeypatch)

    lock = threading.Lock()
    active = 0
    peak = 0
    entered_count = 0
    wave_one_full = threading.Event()
    release_wave_one = threading.Event()

    def fake_run(
        arguments: List[str],
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess[str]:
        """Track peak concurrent probe children across two overlapping ProbeRunner runs."""
        del python, cwd
        column = arguments[arguments.index("--probe") + 1] if "--probe" in arguments else "baseline"
        nonlocal active, peak, entered_count
        with lock:
            active += 1
            peak = max(peak, active)
            entered_count += 1
            order = entered_count
            if order == 2:
                wave_one_full.set()
        if order <= 2:
            assert wave_one_full.wait(5), "the slot pool did not allow two probes at once"
            # Wait briefly for any leaking 3rd worker before releasing wave 1.
            release_wave_one.wait(0.05)
        with lock:
            active -= 1
        out_dir = Path(arguments[arguments.index("--out") + 1])
        setup = Path(arguments[0])
        label = "" if column == "baseline" else f".{column}"
        path = out_dir / f"{setup.stem}{label}.energy_system.yaml"
        path.write_text(column, encoding="utf-8")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(probe_session.ChildRecorder, "run", classmethod(lambda cls, *a, **kw: fake_run(*a, **kw)))

    def run_one(name: str) -> Dict[str, Any]:
        """Run one two-column ProbeRunner session inside its own subdirectory."""
        work_dir = tmp_path / name
        work_dir.mkdir()
        setup = tmp_path / f"{name}.py"
        parameters = tmp_path / f"{name}.simulation.yaml"
        return ProbeRunner.run(
            _probe_list(f"system_setups/{name}.py", columns=("baseline", "extra")),
            setup,
            parameters,
            work_dir,
        )

    with ThreadPoolExecutor(max_workers=2) as outer_pool:
        first = outer_pool.submit(run_one, "first_run")
        second = outer_pool.submit(run_one, "second_run")
        first_result = first.result()
        second_result = second.result()

    assert list(first_result) == ["baseline", "extra"]
    assert list(second_result) == ["baseline", "extra"]
    assert peak == 2


@pytest.mark.base
def test_probe_slot_blocks_another_process_until_released(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a no-op slot whose bound only exists inside one process."""
    slots = tmp_path / "slots"
    slots.mkdir()
    monkeypatch.setattr(ProbeRunner, "PARALLEL_PROBES", 1)
    monkeypatch.setattr(ProbeRunner, "_slot_directory", classmethod(lambda cls: slots))
    child_code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hisim.energy_system.recording.probe_session import ProbeRunner\n"
        "ProbeRunner.PARALLEL_PROBES = 1\n"
        "slots = Path(sys.argv[1])\n"
        "ProbeRunner._slot_directory = classmethod(lambda cls: slots)\n"
        "print('waiting', flush=True)\n"
        "with ProbeRunner._probe_slot():\n"
        "    print('acquired', flush=True)\n"
    )
    child: Optional[subprocess.Popen[str]] = None
    lines: queue.Queue[str] = queue.Queue()

    def _read_lines(stream: Any) -> None:
        """Forward lines from child stdout into a queue portably across POSIX and Windows."""
        for line in iter(stream.readline, ""):
            lines.put(line.strip())

    try:
        with ProbeRunner._probe_slot():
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
def test_probe_child_and_fleet_twin_child_contend_for_one_shared_slot_pool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches ProbeRunner and Recorder locking separate pools and doubling peak memory."""
    monkeypatch.setenv(ChildRecorder.SLOT_LIMIT_VARIABLE, "1")
    monkeypatch.setattr(ProbeRunner, "PARALLEL_PROBES", 1)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    events: List[Tuple[str, str]] = []
    _stub_materialiser(monkeypatch, events)
    _stub_parse(monkeypatch)

    lock = threading.Lock()
    active = 0
    peak = 0
    first_in_critical_section = threading.Event()
    second_waiting_on_lock = threading.Event()
    release_first = threading.Event()

    real_try_lock = ChildRecorder._try_lock

    def observing_try_lock(handle: Any) -> bool:
        """Signal an event when a second worker observes slot lock contention."""
        acquired = real_try_lock(handle)
        if not acquired:
            second_waiting_on_lock.set()
        return acquired

    monkeypatch.setattr(ChildRecorder, "_try_lock", staticmethod(observing_try_lock))

    def fake_run(
        arguments: List[str],
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess[str]:
        """Hold the first worker inside the slot until the second worker contends on it."""
        del python, cwd
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            is_first = not first_in_critical_section.is_set()
            if is_first:
                first_in_critical_section.set()
        if is_first:
            assert release_first.wait(5), "controller never released first holder"
        with lock:
            active -= 1
        out_dir = Path(arguments[arguments.index("--out") + 1])
        setup = Path(arguments[0])
        if "--probe" in arguments:
            column = arguments[arguments.index("--probe") + 1]
            (out_dir / f"{setup.stem}.{column}.energy_system.yaml").write_text(column, encoding="utf-8")
        else:
            (out_dir / f"{setup.stem}.energy_system.yaml").write_text("baseline", encoding="utf-8")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(ChildRecorder, "run", classmethod(lambda cls, *a, **kw: fake_run(*a, **kw)))

    probe_dir = tmp_path / "probe_work"
    probe_dir.mkdir()
    twin_dir = tmp_path / "twin_out"
    twin_dir.mkdir()
    probe_list = _probe_list("system_setups/probe_setup.py", columns=("baseline",))

    with ThreadPoolExecutor(max_workers=2) as pool:
        probe_future = pool.submit(
            ProbeRunner.run,
            probe_list,
            tmp_path / "probe_setup.py",
            tmp_path / "parameters.simulation.yaml",
            probe_dir,
        )
        assert first_in_critical_section.wait(5), "probe child never entered critical section"
        twin_future = pool.submit(
            Recorder.record,
            setup=tmp_path / "twin_setup.py",
            parameters=tmp_path / "parameters.simulation.yaml",
            out_dir=twin_dir,
            python=sys.executable,
        )
        # Deterministic handshake: prove the twin child actually contended on the held slot lock.
        assert second_waiting_on_lock.wait(5), "fleet twin child bypassed the shared slot lock"
        assert not twin_future.done()
        release_first.set()
        probe_result = probe_future.result(timeout=5)
        twin_outcome = twin_future.result(timeout=5)

    assert list(probe_result) == ["baseline"]
    assert twin_outcome.ok
    assert peak == 1


@pytest.mark.base
def test_grouped_fleet_child_does_not_hold_a_slot_before_its_probes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a grouped parent holding a slot while its probe children wait on the same pool."""
    def forbidden_slot(cls: type[ChildRecorder], *args: object, **kwargs: object) -> Any:
        """Fail if a grouped orchestrator parent tries to acquire a slot."""
        del cls, args, kwargs
        raise AssertionError("a grouped parent must not hold a slot while spawning probe children")

    monkeypatch.setattr(ChildRecorder, "recording_slot", classmethod(forbidden_slot))

    def fake_run(
        arguments: List[str],
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess[str]:
        """Return a successful empty recording for the grouped orchestrator child."""
        del python, cwd
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(ChildRecorder, "run", classmethod(lambda cls, *a, **kw: fake_run(*a, **kw)))
    grouping = tmp_path / "dummy.grouping.yaml"
    outcome = Recorder.record(
        setup=tmp_path / "dummy.py",
        parameters=tmp_path / "dummy.simulation.yaml",
        out_dir=tmp_path,
        python=sys.executable,
        grouping=grouping,
    )

    assert outcome.ok
    assert outcome.stem == "dummy.grouped"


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

    directory = ProbeRunner._slot_directory()

    expected = tmp_path.resolve() / f"{ProbeRunner.SLOT_DIRECTORY_PREFIX}{suffix}"
    assert directory == expected
    assert directory.is_dir()
    assert not directory.is_symlink()
    if hasattr(os, "getuid"):
        assert directory.stat().st_uid == os.getuid()
        assert directory.stat().st_mode & 0o777 == 0o700
    assert ProbeRunner._slot_directory() == directory


@pytest.mark.base
def test_slot_directory_refuses_a_symlink(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches deletion of the fail-loud symlink refusal on the predictable slot path."""
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    target = tmp_path / "target"
    target.mkdir()
    expected = tmp_path.resolve() / f"{ProbeRunner.SLOT_DIRECTORY_PREFIX}{suffix}"
    expected.symlink_to(target)

    with pytest.raises(RuntimeError, match="symlink"):
        ProbeRunner._slot_directory()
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
        ProbeRunner._slot_directory()


@pytest.mark.base
def test_slot_directory_refuses_a_file_or_foreign_owned_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches accepting a non-directory or a directory owned by another user as the slot dir."""
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
    expected = tmp_path.resolve() / f"{ProbeRunner.SLOT_DIRECTORY_PREFIX}{suffix}"
    expected.write_text("not a directory", encoding="utf-8")

    with pytest.raises(RuntimeError, match="could not be created"):
        ProbeRunner._slot_directory()

    expected.unlink()
    if not hasattr(os, "getuid"):
        return
    foreign_uid = 999999
    expected.mkdir(mode=0o700)
    monkeypatch.setattr(os, "getuid", lambda: foreign_uid)

    with pytest.raises(RuntimeError, match="owned by another user"):
        ProbeRunner._slot_directory()


@pytest.mark.base
def test_importing_recording_package_does_not_require_fcntl() -> None:
    """Catches a top-level ``import fcntl`` breaking documented Windows imports."""
    probe = (
        "import sys; "
        "sys.modules['fcntl'] = None; "
        "from hisim.energy_system.recording import ProbeRunner; "
        "from hisim.energy_system.recording.child_recorder import ChildRecorder; "
        "assert ProbeRunner.parallel_probes() >= 1; "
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
